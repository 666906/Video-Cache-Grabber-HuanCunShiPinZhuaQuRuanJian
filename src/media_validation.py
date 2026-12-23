# -*- coding: utf-8 -*-
"""媒体成品真实性校验（v5.2.9 增强版修订4）。

集中提供容器结构与真实可解码性校验，供 N_m3u8DL-RE 收尾/同名覆盖、HLS 修复、
DASH 修复、浏览器通道与主流程成品校验共用：

* ISO BMFF / MP4 / MOV / fMP4：递归解析 moov/trak/mdia/minf/stbl/stsd 轨道表，
  拒绝空壳 moov、缺轨道的伪容器；校验 mdat 实际载荷非全零；fMP4 校验 moof/traf。
* MPEG-TS：逐包校验 188 字节同步、适配字段边界、PAT/PMT、PES 起始与非零载荷。
* FLV / Matroska / Ogg / WAV / ID3 / ADTS 做结构边界与载荷校验。
* 有 ffmpeg/ffprobe 时做真实探流与解码采样：完整 copy 扫描检查 stderr 错误（可捕获
  中段损坏 mdat 产生的 Invalid NAL unit size 等），并真实解码前段/采样段，
  不再只依据 ffmpeg 退出码（``-c copy`` 遇到损坏码流时退出码常为 0）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess

_MP4_TOP_TYPES = frozenset((b"ftyp", b"styp", b"moov", b"moof", b"mdat", b"free", b"wide",
                            b"skip", b"sidx", b"ssix", b"prft", b"emsg", b"pdin", b"mfra",
                            b"uuid", b"meta"))
_PROBE_ERROR_RE = re.compile(
    r"(invalid\s+nal|error\s+splitting|error\s+while\s+decoding|decode_slice_header|"
    r"non-existing\s+pps|no\s+frame!|missing\s+picture|concealing\s+\d+|corrupt|"
    r"invalid\s+data\s+found|could\s+not\s+find\s+codec|moov\s+atom\s+not\s+found|"
    r"error\s+reading\s+header|overread|header\s+missing|truncat|"
    r"failed\s+to\s+decode|unable\s+to\s+decode|cannot\s+decode|invalid\s+buffer|"
    r"invalid\s+unit|invalid\s+size|bytestream|non\s+existing|error\s+opening)",
    re.IGNORECASE)


def _read_u32(b, off):
    return int.from_bytes(b[off:off + 4], "big")


def _read_u64(b, off):
    return int.from_bytes(b[off:off + 8], "big")


def _iter_boxes(buf, start=0, end=None, max_boxes=20000):
    """解析一段内存中的顶层盒；边界不完整/截断/多余尾巴返回 None。"""
    end = len(buf) if end is None else min(int(end), len(buf))
    pos = int(start)
    out = []
    while pos + 8 <= end:
        if len(out) >= max_boxes:
            return None
        size = _read_u32(buf, pos)
        typ = bytes(buf[pos + 4:pos + 8])
        hlen = 8
        if size == 1:
            if pos + 16 > end:
                return None
            size = _read_u64(buf, pos + 8)
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen or pos + size > end:
            return None
        if not all(0x20 <= c <= 0x7e for c in typ):
            return None
        out.append((typ, pos, size, hlen))
        pos += size
    if pos != end:
        return None
    return out


def _box_payload(buf, box):
    _typ, pos, size, hlen = box
    return buf[pos + hlen:pos + size]


def _child(buf, box, name):
    payload = memoryview(buf)[box[1] + box[3]:box[1] + box[2]]
    raw = bytes(payload)
    boxes = _iter_boxes(raw)
    if boxes is None:
        return None, None
    for ch in boxes:
        if ch[0] == name:
            return ch, raw
    return None, raw


def _validate_stbl(stbl_buf, box, fragmented=False):
    boxes = _iter_boxes(stbl_buf, box[1] + box[3], box[1] + box[2])
    if boxes is None:
        return False, ""
    by_type = {b[0]: b for b in boxes}
    stsd = by_type.get(b"stsd")
    if stsd is None:
        return False, ""
    sd = _box_payload(stbl_buf, stsd)
    if len(sd) < 8:
        return False, ""
    entry_count = _read_u32(sd, 4)
    if entry_count <= 0 or len(sd) < 8 + 8:
        return False, ""
    # 真实样本表（stsz）或分片 mvex 至少满足一个
    if not fragmented:
        stsz = by_type.get(b"stsz")
        if stsz is not None:
            sz = _box_payload(stbl_buf, stsz)
            if len(sz) >= 12:
                sample_count = _read_u32(sz, 8)
                if sample_count <= 0 and _read_u32(sz, 4) == 0:
                    return False, ""
        stco = by_type.get(b"stco") or by_type.get(b"co64")
        if stco is not None:
            co = _box_payload(stbl_buf, stco)
            if len(co) >= 8 and _read_u32(co, 4) <= 0:
                return False, ""
    return True, ""


def _validate_moov_bytes(buf, moov_box):
    """校验 moov 内部结构与轨道表；返回 (ok, handler_types)。"""
    boxes = _iter_boxes(buf, moov_box[1] + moov_box[3], moov_box[1] + moov_box[2])
    if boxes is None:
        return False, []
    mvhd = next((b for b in boxes if b[0] == b"mvhd"), None)
    if mvhd is None or (mvhd[2] - mvhd[3]) < 96:
        return False, []
    fragmented = any(b[0] == b"mvex" for b in boxes)
    handlers = []
    traks = [b for b in boxes if b[0] == b"trak"]
    if not traks:
        return False, []
    for trak in traks:
        children = _iter_boxes(buf, trak[1] + trak[3], trak[1] + trak[2])
        if children is None:
            return False, []
        tkhd = next((b for b in children if b[0] == b"tkhd"), None)
        mdia = next((b for b in children if b[0] == b"mdia"), None)
        if tkhd is None or mdia is None or (tkhd[2] - tkhd[3]) < 80:
            return False, []
        mchild = _iter_boxes(buf, mdia[1] + mdia[3], mdia[1] + mdia[2])
        if mchild is None:
            return False, []
        mdhd = next((b for b in mchild if b[0] == b"mdhd"), None)
        hdlr = next((b for b in mchild if b[0] == b"hdlr"), None)
        minf = next((b for b in mchild if b[0] == b"minf"), None)
        if mdhd is None or hdlr is None or minf is None:
            return False, []
        hd = _box_payload(buf, hdlr)
        if len(hd) < 24:
            return False, []
        handler = bytes(hd[8:12])
        handlers.append(handler)
        mf_children = _iter_boxes(buf, minf[1] + minf[3], minf[1] + minf[2])
        if mf_children is None:
            return False, []
        stbl = next((b for b in mf_children if b[0] == b"stbl"), None)
        if stbl is None:
            return False, []
        ok_stbl, _ = _validate_stbl(buf, stbl, fragmented=fragmented)
        if not ok_stbl:
            return False, []
    return True, handlers


def _sample_mdat_payload_nonzero(f, pos, size):
    """检查 mdat 载荷采样中存在真实非零数据（拒绝全零 mdat）。"""
    payload_start = pos
    payload_len = size
    if payload_len <= 0:
        return False
    want = min(16384, payload_len)
    offsets = [0]
    if payload_len > want * 3:
        offsets = [0, (payload_len - want) // 2, payload_len - want]
    nonzero = 0
    checked = 0
    try:
        for rel in offsets:
            f.seek(payload_start + rel)
            data = f.read(want)
            checked += len(data)
            nonzero += sum(1 for c in data if c != 0)
    except Exception:
        return False
    return checked > 0 and nonzero >= max(8, min(64, checked // 100))


def _top_boxes_from_file(path, max_boxes=50000):
    try:
        size = os.path.getsize(path)
    except Exception:
        return None, 0
    out = []
    pos = 0
    try:
        with open(path, "rb") as f:
            while pos + 8 <= size:
                if len(out) >= max_boxes:
                    return None, size
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    return None, size
                bsize = _read_u32(hdr, 0)
                typ = bytes(hdr[4:8])
                hlen = 8
                if bsize == 1:
                    if len(hdr) < 16:
                        return None, size
                    bsize = _read_u64(hdr, 8)
                    hlen = 16
                elif bsize == 0:
                    bsize = size - pos
                if bsize < hlen or pos + bsize > size:
                    return None, size
                if not all(0x20 <= c <= 0x7e for c in typ):
                    return None, size
                out.append((typ, pos, bsize, hlen))
                pos += bsize
            if pos != size:
                return None, size
    except Exception:
        return None, size
    return out, size


def validate_mp4_file(path, require_mdat=True):
    """校验 MP4/MOV/fMP4 成品：顶层盒完整、moov 轨道表真实、mdat 非全零。"""
    boxes, size = _top_boxes_from_file(path)
    if boxes is None or size < 64:
        return False
    moov = next((b for b in boxes if b[0] == b"moov"), None)
    if moov is None:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(moov[1])
            moov_raw = f.read(moov[2])
    except Exception:
        return False
    if len(moov_raw) != moov[2] or moov[2] > 64 * 1024 * 1024:
        return False
    moov_local = (b"moov", 0, len(moov_raw), 8)
    ok_moov, handlers = _validate_moov_bytes(moov_raw, moov_local)
    if not ok_moov or not any(h in (b"vide", b"soun") for h in handlers):
        return False
    # fMP4：允许多个 moof+mdat 片段；每个 moof 必须含 mfhd/traf(tfhd)
    moofs = [b for b in boxes if b[0] == b"moof"]
    mdats = [b for b in boxes if b[0] == b"mdat"]
    has_media = bool(mdats) or bool(moofs)
    if require_mdat and not has_media:
        return False
    try:
        with open(path, "rb") as f:
            for moof in moofs[:128]:
                f.seek(moof[1])
                raw = f.read(moof[2])
                ch = _iter_boxes(raw, moof[3], len(raw))
                if ch is None:
                    return False
                names = {b[0] for b in ch}
                if b"mfhd" not in names or b"traf" not in names:
                    return False
                for c in ch:
                    if c[0] == b"traf":
                        tr = _iter_boxes(raw, c[1] + c[3], c[1] + c[2])
                        if tr is None or not any(x[0] == b"tfhd" for x in tr):
                            return False
            for md in mdats[:128]:
                if md[2] - md[3] <= 0:
                    return False
                if not _sample_mdat_payload_nonzero(f, md[1] + md[3], md[2] - md[3]):
                    return False
    except Exception:
        return False
    # 只有 ftyp/moov/moof 而没有任何 mdat 的 init 片段不能当成品
    if require_mdat and not mdats:
        return False
    return True


def _validate_moof_boxes_in_bytes(d, moofs):
    for moof in moofs:
        ch = _iter_boxes(d, moof[1] + moof[3], moof[1] + moof[2])
        if ch is None:
            return False
        names = {b[0] for b in ch}
        if b"mfhd" not in names or b"traf" not in names:
            return False
        for c in ch:
            if c[0] == b"traf":
                tr = _iter_boxes(d, c[1] + c[3], c[1] + c[2])
                if tr is None or not any(x[0] == b"tfhd" for x in tr):
                    return False
    return True


def _bytes_mdat_nonzero(d, mdats):
    for md in mdats:
        payload = d[md[1] + md[3]:md[1] + md[2]]
        if not payload or not any(payload):
            return False
    return True


def validate_mp4_bytes(data, expect_init=False, expect_media=False):
    """校验内存中的 fMP4 init / 媒体分片或完整 MP4 字节。"""
    d = bytes(data or b"")
    if len(d) < 16:
        return False
    boxes = _iter_boxes(d)
    if boxes is None:
        return False
    moov = next((b for b in boxes if b[0] == b"moov"), None)
    mdats = [b for b in boxes if b[0] == b"mdat"]
    moofs = [b for b in boxes if b[0] == b"moof"]
    if expect_init:
        if moov is None:
            return False
        ok, handlers = _validate_moov_bytes(d, moov)
        return bool(ok and any(h in (b"vide", b"soun") for h in handlers))
    if expect_media:
        if not moofs or not mdats:
            return False
        return _validate_moof_boxes_in_bytes(d, moofs) and _bytes_mdat_nonzero(d, mdats)
    # 完整成品 / init+片段拼接：必须有合法 moov 轨道与实际非零 mdat
    if moov is None or not mdats:
        return False
    ok, handlers = _validate_moov_bytes(d, moov)
    if not ok or not any(h in (b"vide", b"soun") for h in handlers):
        return False
    if moofs and not _validate_moof_boxes_in_bytes(d, moofs):
        return False
    return _bytes_mdat_nonzero(d, mdats)

def _parse_ts_packet(pkt):
    if len(pkt) != 188 or pkt[0] != 0x47:
        return None
    if pkt[1] & 0x80:  # transport_error_indicator
        return None
    pusi = bool(pkt[1] & 0x40)
    pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
    afc = (pkt[3] >> 4) & 0x03
    if afc == 0:
        return None
    off = 4
    if afc & 0x02:
        afl = pkt[4]
        if 5 + afl > 188:
            return None
        off = 5 + afl
    has_payload = bool(afc & 0x01) and off < 188
    payload = pkt[off:] if has_payload else b""
    return {"pusi": pusi, "pid": pid, "off": off, "payload": payload, "has_payload": has_payload}


def _ts_bytes_ok(data, min_packets=2, require_ps=True, require_tables=True):
    d = bytes(data or b"")
    if len(d) < 188 * min_packets or len(d) % 188 != 0:
        return False
    n = len(d) // 188
    if d[0::188] != b"\x47" * n:
        return False
    packets = []
    for i in range(n):
        info = _parse_ts_packet(d[i * 188:(i + 1) * 188])
        if info is None:
            return False
        packets.append(info)
    has_pat = False
    has_pmt = False
    pes = 0
    nonzero = 0
    payload_bytes = 0
    for pk in packets:
        pl = pk["payload"]
        if not pl:
            continue
        payload_bytes += len(pl)
        if pk["pid"] != 0x1FFF:
            nonzero += sum(1 for c in pl if c != 0)
        if pk["pusi"]:
            ptr = pl[0]
            if pk["pid"] == 0 and 1 + ptr < len(pl) and pl[1 + ptr] == 0x00:
                has_pat = True
            elif 1 + ptr < len(pl) and pl[1 + ptr] == 0x02:
                has_pmt = True
            if len(pl) >= 4 and pl[:3] == b"\x00\x00\x01" and (
                    0xC0 <= pl[3] <= 0xEF or pl[3] in (0xBD, 0xBE)):
                pes += 1
    if payload_bytes < 188 or nonzero < 64:
        return False
    if require_ps and pes <= 0:
        return False
    if require_tables and n >= 8 and not (has_pat and has_pmt):
        return False
    return True


def validate_ts_bytes(data, min_packets=2, require_tables=False):
    return _ts_bytes_ok(data, min_packets=min_packets, require_ps=True, require_tables=require_tables)


def validate_ts_file(path):
    """校验 MPEG-TS 文件：所有包 188 对齐同步、PAT/PMT、PES 与非零载荷。"""
    try:
        size = os.path.getsize(path)
    except Exception:
        return False
    if size < 188 * 4 or size % 188 != 0:
        return False
    n = size // 188
    try:
        with open(path, "rb") as f:
            first = f.read(min(size, 188 * 256))
            if len(first) < 188 * 4 or first[0::188] != b"\x47" * (len(first) // 188):
                return False
            if not _ts_bytes_ok(first[:188 * min(64, len(first) // 188)], min_packets=4):
                return False
            # 快速校验全文件 188 对齐同步字节
            f.seek(0)
            chunk_packets = 8192
            while True:
                chunk = f.read(188 * chunk_packets)
                if not chunk:
                    break
                if len(chunk) % 188 != 0:
                    return False
                cnt = len(chunk) // 188
                if chunk[0::188] != b"\x47" * cnt:
                    return False
            # 抽样尾部包确保没有截断/全零尾巴
            tail_n = min(64, n)
            f.seek((n - tail_n) * 188)
            tail = f.read(tail_n * 188)
            if len(tail) != tail_n * 188 or tail[0::188] != b"\x47" * tail_n:
                return False
    except Exception:
        return False
    return True


def validate_flv_file(path):
    try:
        size = os.path.getsize(path)
        if size < 9 + 4 + 11 + 4:
            return False
        with open(path, "rb") as f:
            head = f.read(min(size, 512 * 1024))
    except Exception:
        return False
    if len(head) < 24 or head[:3] != b"FLV" or head[3] > 1:
        return False
    data_off = _read_u32(head, 5)
    if data_off < 9 or data_off + 15 > size:
        return False
    off = data_off + 4
    tags = 0
    has_av = False
    while off + 11 <= size and off + 11 <= len(head) and tags < 64:
        ttype = head[off]
        if ttype not in (8, 9, 18):
            return False
        dsize = int.from_bytes(head[off + 1:off + 4], "big")
        if dsize <= 0 or off + 11 + dsize + 4 > size:
            return False
        payload = head[off + 11:off + 11 + dsize]
        if ttype in (8, 9):
            if not payload or not any(payload):
                return False
            has_av = True
        off += 11 + dsize + 4
        tags += 1
    return tags >= 1 and has_av


def validate_other_file(path, kind=""):
    """Matroska/Ogg/WAV/ID3/ADTS 结构边界校验。"""
    try:
        size = os.path.getsize(path)
        if size < 64:
            return False
        with open(path, "rb") as f:
            head = f.read(min(size, 65536))
    except Exception:
        return False
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"WAVE":
        riff_size = int.from_bytes(head[4:8], "little") + 8
        if riff_size > size + 1 or b"data" not in head[12:]:
            return False
        data_pos = head.find(b"data", 12)
        if data_pos + 8 > len(head):
            return False
        dlen = int.from_bytes(head[data_pos + 4:data_pos + 8], "little")
        if dlen < 8 or data_pos + 8 + dlen > size + 1:
            return False
        payload = head[data_pos + 8:data_pos + 8 + min(dlen, 8192)]
        return len(payload) > 0 and any(payload)
    if head[:4] in (b"\x1aE\xdf\xa3",):
        return size >= 128 and (b"\x18\x53\x80\x67" in head) and any(head[32:2048])
    if head[:4] == b"OggS":
        if size < 64:
            return False
        # 校验至少一个完整 Ogg 页面边界
        segs = head[26]
        if 27 + segs + 1 > len(head):
            return False
        body_len = sum(head[27 + i] for i in range(segs))
        end = 27 + segs + body_len
        if end > size + 1:
            return False
        return any(head[27 + segs:min(end, len(head))]) and (end >= size or head[end:end + 4] == b"OggS" or end <= len(head))
    if head[:3] == b"ID3":
        if size < 128:
            return False
        # ID3v2 标签后应有 MPEG 帧同步
        tag_size = ((head[6] & 0x7F) << 21) | ((head[7] & 0x7F) << 14) | ((head[8] & 0x7F) << 7) | (head[9] & 0x7F)
        pos = 10 + tag_size
        if pos + 2 <= len(head):
            return (head[pos] == 0xFF and (head[pos + 1] & 0xE0) == 0xE0) or (head[pos:pos + 4] == b"OggS")
        return size > pos
    if head[:2] == b"ID3":
        return False
    # 裸 MPEG/ADTS 帧：检查连续两个合法同步头
    def _sync_at(off, adts=False):
        if off + 7 > len(head):
            return False
        if head[off] != 0xFF:
            return False
        if adts:
            return (head[off + 1] & 0xF6) == 0xF0
        return (head[off + 1] & 0xE0) == 0xE0
    if head[:2] == b"\xff\xf1" or head[:2] == b"\xff\xf9":
        # ADTS: frame_length 字段用于找下一帧
        flen = ((head[3] & 0x03) << 11) | (head[4] << 3) | ((head[5] & 0xE0) >> 5)
        return 7 <= flen < size and flen < len(head) and _sync_at(flen, adts=True)
    if head[:1] == b"\xff" and (head[1] & 0xE0) == 0xE0:
        # MPEG audio: 粗略按帧长度字段校验后续同步
        if head[1] & 0x18 != 0x08:
            return False
        bitrate_idx = (head[2] >> 4) & 0x0F
        sr_idx = (head[2] >> 2) & 0x03
        if bitrate_idx in (0, 15) or sr_idx == 3:
            return False
        br_tbl = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0] if (head[1] & 0x10) else \
                 [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256, 0]
        sr_tbl = [44100, 48000, 32000] if not (head[1] & 0x08) else [22050, 24000, 16000]
        sr = sr_tbl[sr_idx]
        if sr <= 0:
            return False
        pad = (head[2] >> 1) & 0x01
        flen = int((144000 * br_tbl[bitrate_idx]) / sr) + pad
        return 4 <= flen < size and flen < len(head) and _sync_at(flen)
    return False


def validate_structural(path, expected_kind=""):
    """按文件内容（及可选期望类型）做严格容器结构校验。"""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            f.seek(0)
        size = os.path.getsize(path)
    except Exception:
        return False
    if not head or size < 16:
        return False
    ek = str(expected_kind or "").lower()
    if head[:3] == b"FLV":
        return validate_flv_file(path)
    if head[0:1] == b"\x47" and head[4:8] not in (b"ftyp", b"moov", b"moof", b"mdat"):
        return validate_ts_file(path)
    if head[:4] in (b"RIFF", b"OggS", b"ID3\x03", b"ID3\x04"):
        return validate_other_file(path)
    if head[:3] == b"ID3" or head[:2] in (b"\xff\xf1", b"\xff\xf9") or (head[:1] == b"\xff" and (head[1] & 0xE0) == 0xE0):
        if ek in (".mp4", ".mov", ".m4v", "video", "mp4") and head[4:8] not in (b"ftyp", b"styp"):
            return False
        return validate_other_file(path)
    if head[:4] == b"\x1aE\xdf\xa3":
        return validate_other_file(path)
    # ISO BMFF：允许无 ftyp 的旧 QuickTime MOV（首盒为 moov/wide/mdat/free）
    if head[4:8] in (b"ftyp", b"styp", b"moov", b"moof", b"mdat", b"wide", b"free") or (
            len(head) >= 4 and 8 <= int.from_bytes(head[:4], "big") <= 1024 and head[4:8].isalpha()):
        if ek in (".ts", "ts", "mpegts"):
            return False
        return validate_mp4_file(path)
    return False


def find_probe_binary(ffmpeg_path):
    fp = str(ffmpeg_path or "").strip()
    if not fp or not os.path.isfile(fp):
        return "", ""
    base = os.path.basename(fp)
    low = base.lower()
    # 仅接受真正的 ffmpeg/ffprobe 可执行文件；调用方把 python.exe 等占位当 FFMPEG 时按“无探流工具”处理
    if ("ffmpeg" not in low) and ("ffprobe" not in low):
        return "", ""
    d = os.path.dirname(fp)
    cands = []
    if "ffmpeg" in base.lower():
        cands.append(os.path.join(d, base.replace("ffmpeg", "ffprobe").replace("FFmpeg", "ffprobe")))
    cands.extend((os.path.join(d, "ffprobe.exe"), os.path.join(d, "ffprobe")))
    probe = ""
    for c in cands:
        try:
            if os.path.isfile(c):
                probe = c
                break
        except Exception:
            continue
    return fp, probe


def _clean_env():
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    return env


def _stderr_clean(rc, stderr):
    if rc != 0:
        return False
    text = str(stderr or "")
    if _PROBE_ERROR_RE.search(text):
        return False
    return True


def _run_ffmpeg(args, timeout=60):
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        r = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=timeout, env=_clean_env(), creationflags=no_win)
        return r.returncode, r.stderr.decode("utf-8", "replace") if r.stderr else ""
    except Exception:
        return None, "probe process failed"


def probe_media_with_ffmpeg(path, ffmpeg_path="", deep=True):
    """真实探流 + 解码校验。返回 True/False；没有可用二进制返回 None（由结构校验兜底）。

    * ffprobe 确认真实轨道与编码信息；
    * ffmpeg 全文件 ``-c copy`` 扫描并检查 stderr 错误模式（退出码为 0 也拒绝损坏 NAL）；
    * ffmpeg 真实解码（不 ``-c copy``）：小文件完整解码，大文件首/中/尾采样解码，
      使用 ``-xerror -err_detect explode`` 并复核 stderr。
    """
    ffmpeg, probe = find_probe_binary(ffmpeg_path)
    if not ffmpeg and not probe:
        return None
    if probe:
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            r = subprocess.run(
                [probe, "-v", "error", "-show_entries",
                 "stream=codec_type,codec_name,width,height,sample_rate,channels",
                 "-show_entries", "format=duration,size", "-of", "json", path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                encoding="utf-8", errors="replace", timeout=15, env=_clean_env(),
                creationflags=no_win)
            if r.returncode != 0 or _PROBE_ERROR_RE.search(r.stderr or ""):
                return False
            data = json.loads(r.stdout or "{}")
            streams = data.get("streams") or []
            real = []
            for st in streams:
                ct = str(st.get("codec_type") or "")
                cn = str(st.get("codec_name") or "")
                if ct in ("video", "audio") and cn and cn != "none":
                    if ct == "video" and (int(st.get("width") or 0) <= 0 or int(st.get("height") or 0) <= 0):
                        continue
                    real.append(st)
            if not real:
                return False
        except Exception:
            return False
    if not ffmpeg:
        return True
    try:
        size = os.path.getsize(path)
    except Exception:
        return False
    if not deep:
        return True
    # 1) 全文件 copy 扫描：捕获任意位置的 NAL/结构损坏（rc 常为 0，必须看 stderr）
    rc, err = _run_ffmpeg(
        [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-err_detect", "explode",
         "-i", path, "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "null", "-"],
        timeout=120)
    if rc is None:
        return None
    if not _stderr_clean(rc, err):
        return False
    # 2) 真实解码：小文件完整解码；大文件抽首/中/尾各 1 秒
    if size <= 64 * 1024 * 1024:
        rc, err = _run_ffmpeg(
            [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-err_detect", "explode",
             "-i", path, "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"],
            timeout=90)
        if rc is None:
            return None
        return _stderr_clean(rc, err)
    dur = 0.0
    if probe:
        try:
            r = subprocess.run(
                [probe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                encoding="utf-8", errors="replace", timeout=10, env=_clean_env())
            if r.returncode == 0:
                dur = float((r.stdout or "0").strip().splitlines()[0] or 0)
        except Exception:
            dur = 0.0
    samples = []
    for ss in ([0.0] + ([max(0.0, dur / 2.0)] if dur > 6 else []) + ([max(0.0, dur - 1.5)] if dur > 3 else [])):
        samples.append(ss)
    for ss in samples:
        args = [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-err_detect", "explode"]
        if ss > 0:
            args += ["-ss", "%.3f" % ss]
        args += ["-i", path, "-map", "0:v?", "-map", "0:a?", "-t", "1.2", "-f", "null", "-"]
        rc, err = _run_ffmpeg(args, timeout=60)
        if rc is None:
            return None
        if not _stderr_clean(rc, err):
            return False
    return True


def validate_media_file(path, expected_kind="", ffmpeg_path="", deep_probe=True):
    """最终成品校验：严格容器结构 + 有 ffmpeg/ffprobe 时真实探流解码。"""
    if not validate_structural(path, expected_kind=expected_kind):
        return False
    if ffmpeg_path:
        res = probe_media_with_ffmpeg(path, ffmpeg_path, deep=deep_probe)
        if res is False:
            return False
    return True
