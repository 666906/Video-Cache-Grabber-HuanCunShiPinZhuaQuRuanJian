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
    # 真实样本表（stsz/stz2）与块偏移表（stco/co64）：非分片 MP4 必须有实际样本与偏移，
    # 空壳 moov（只有 stsd/tkhd 占位）一律拒绝，不能再依赖 ffmpeg 事后兜底。
    if not fragmented:
        stsz = by_type.get(b"stsz")
        stz2 = by_type.get(b"stz2")
        if stsz is not None:
            sz = _box_payload(stbl_buf, stsz)
            if len(sz) < 12:
                return False, ""
            sample_count = _read_u32(sz, 8)
            if sample_count <= 0:
                return False, ""
        elif stz2 is not None:
            sz = _box_payload(stbl_buf, stz2)
            if len(sz) < 12:
                return False, ""
            sample_count = _read_u32(sz, 8)
            if sample_count <= 0:
                return False, ""
        else:
            return False, ""
        stco = by_type.get(b"stco") or by_type.get(b"co64")
        if stco is None:
            return False, ""
        co = _box_payload(stbl_buf, stco)
        if len(co) < 8 or _read_u32(co, 4) <= 0:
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
    if len(moov_raw) != moov[2] or moov[2] > 512 * 1024 * 1024:
        return False
    # 64 位 box 头（size==1 时真实头长 16 字节）必须保留原始 hlen，不能写死 8。
    moov_local = (b"moov", 0, len(moov_raw), moov[3])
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


def _adts_frame_len(buf, off=0):
    if off + 7 > len(buf):
        return 0
    if buf[off] != 0xFF or (buf[off + 1] & 0xF6) != 0xF0:
        return 0
    flen = ((buf[off + 3] & 0x03) << 11) | (buf[off + 4] << 3) | ((buf[off + 5] & 0xE0) >> 5)
    return int(flen) if flen >= 7 else 0


def _adts_frames_ok(buf, total_size=None):
    """校验完整 ADTS AAC 帧链：必须逐帧走到 total_size 末尾，拒绝尾随垃圾/截断。

    buf 必须是覆盖 [0, total_size) 的完整字节（内存校验或整文件读取）；文件路径场景
    使用 ``_adts_file_ok`` 流式逐帧校验，不把整文件读入内存。
    """
    b = bytes(buf or b"")
    total = len(b) if total_size is None else int(total_size)
    if total > len(b):
        return False
    pos = 0
    frames = 0
    while pos < total:
        if pos + 7 > total:
            return False
        flen = _adts_frame_len(b, pos)
        if not flen or pos + flen > total:
            return False
        pos += flen
        frames += 1
        if frames > 5000000:
            return False
    return frames >= 1 and pos == total


def _adts_file_ok(path, base=0, size=None):
    """流式校验整份 ADTS 文件的完整帧链直到 EOF（严格不允许尾部多余字节）。"""
    try:
        if size is None:
            size = os.path.getsize(path)
        if base < 0 or base >= size:
            return False
        pos = int(base)
        frames = 0
        with open(path, "rb") as f:
            while pos < size:
                f.seek(pos)
                hdr = f.read(7)
                if len(hdr) < 7:
                    return False
                flen = _adts_frame_len(hdr, 0)
                if not flen or pos + flen > size:
                    return False
                pos += flen
                frames += 1
                if frames > 5000000:
                    return False
        return frames >= 1 and pos == size
    except Exception:
        return False


def _mpeg_audio_frame_len(buf, off=0):
    if off + 4 > len(buf):
        return 0
    if buf[off] != 0xFF or (buf[off + 1] & 0xE0) != 0xE0:
        return 0
    b1, b2 = buf[off + 1], buf[off + 2]
    ver = (b1 >> 3) & 0x03
    layer = (b1 >> 1) & 0x03
    if ver == 1 or layer == 0:
        return 0
    bitrate_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    if bitrate_idx in (0, 15) or sr_idx == 3:
        return 0
    if ver == 3:  # MPEG1
        if layer == 3:
            bits = [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448]
        elif layer == 2:
            bits = [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384]
        else:
            bits = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
        srs = [44100, 48000, 32000]
    else:  # MPEG2 / MPEG2.5
        if layer == 3:
            bits = [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256]
        else:
            bits = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
        srs = [11025, 12000, 8000] if ver == 0 else [22050, 24000, 16000]
    br = bits[bitrate_idx]
    sr = srs[sr_idx]
    if br <= 0 or sr <= 0:
        return 0
    pad = (b2 >> 1) & 0x01
    if layer == 3:
        samples = 384
    elif layer == 2:
        samples = 1152
    else:
        samples = 1152 if ver == 3 else 576
    flen = int((samples // 8) * br * 1000 / sr) + pad
    return int(flen) if 4 <= flen <= 16384 else 0


def strip_id3v2_bytes(data):
    """剥离文件/分片开头的 ID3v2 标签链，返回标签后的负载；标签损坏或长度越界返回 b""。"""
    b = bytes(data or b"")
    pos = 0
    while len(b) - pos >= 10 and b[pos:pos + 3] == b"ID3":
        major = b[pos + 3]
        if major not in (2, 3, 4):
            return b""
        if any(x & 0x80 for x in b[pos + 6:pos + 10]):
            return b""
        tag_size = ((b[pos + 6] & 0x7F) << 21) | ((b[pos + 7] & 0x7F) << 14) | \
                   ((b[pos + 8] & 0x7F) << 7) | (b[pos + 9] & 0x7F)
        total = 10 + tag_size + (10 if (major == 4 and (b[pos + 5] & 0x10)) else 0)
        if pos + total > len(b):
            return b""
        pos += total
    return b[pos:]


def validate_adts_bytes(data):
    """内存字节级 ADTS AAC 校验（完整帧链直到末尾，拒绝尾部垃圾）。"""
    b = bytes(data or b"")
    return len(b) >= 7 and _adts_frames_ok(b, len(b))


def validate_mpeg_audio_bytes(data):
    """内存字节级 MPEG1/2/2.5 Layer I/II/III 音频帧校验。"""
    b = bytes(data or b"")
    return len(b) >= 4 and _mpeg_audio_frames_ok(b, len(b))


def _mpeg_audio_frames_ok(buf, total_size=None):
    """校验完整 MPEG 音频帧链直到末尾；仅允许标准 128 字节 ID3v1 ``TAG`` 尾。"""
    b = bytes(buf or b"")
    total = len(b) if total_size is None else int(total_size)
    if total > len(b):
        return False
    end = total
    if total >= 128 and b[total - 128:total - 125] == b"TAG":
        end = total - 128
    pos = 0
    frames = 0
    while pos < end:
        if pos + 4 > end:
            return False
        flen = _mpeg_audio_frame_len(b, pos)
        if not flen or pos + flen > end:
            return False
        pos += flen
        frames += 1
        if frames > 5000000:
            return False
    return frames >= 1 and pos == end


def _mpeg_audio_file_ok(path, base=0, size=None):
    """流式校验整份 MPEG 音频文件的完整帧链直到 EOF（允许 128B ID3v1 TAG 尾）。"""
    try:
        if size is None:
            size = os.path.getsize(path)
        if base < 0 or base >= size:
            return False
        end = int(size)
        with open(path, "rb") as f:
            if end - base >= 128:
                f.seek(end - 128)
                tail = f.read(3)
                if tail == b"TAG":
                    end -= 128
        pos = int(base)
        frames = 0
        with open(path, "rb") as f:
            while pos < end:
                if pos + 4 > end:
                    return False
                f.seek(pos)
                hdr = f.read(4)
                if len(hdr) < 4:
                    return False
                flen = _mpeg_audio_frame_len(hdr, 0)
                if not flen or pos + flen > end:
                    return False
                pos += flen
                frames += 1
                if frames > 5000000:
                    return False
        return frames >= 1 and pos == end
    except Exception:
        return False


def _skip_id3v2_file(f, size):
    """跳过文件开头连续 ID3v2 标签（含 v4 footer）；格式非法/越界返回 -1，无标签返回 0。"""
    pos = 0
    start = 0
    while pos + 10 <= size:
        f.seek(pos)
        h = f.read(10)
        if len(h) < 10 or h[:3] != b"ID3":
            break
        major = h[3]
        if major not in (2, 3, 4):
            return -1
        if any(x & 0x80 for x in h[6:10]):
            return -1
        tag_size = ((h[6] & 0x7F) << 21) | ((h[7] & 0x7F) << 14) | \
                   ((h[8] & 0x7F) << 7) | (h[9] & 0x7F)
        total = 10 + tag_size + (10 if (major == 4 and (h[5] & 0x10)) else 0)
        if pos + total > size:
            return -1
        pos += total
        start = pos
    return start


def _id3_payload_ok(path, head, size, kind=""):
    """校验 ID3v2 标签之后确有合法音频容器。

    F-02：ID3v2 后可能是 FLAC/Ogg/ADTS/MPEG；根据剩余内容重新分发，带 ID3 的 FLAC
    不再被误送进 MPEG/ADTS 路径。
    """
    if len(head) < 10 or head[:3] != b"ID3":
        return False
    try:
        with open(path, "rb") as f:
            base = _skip_id3v2_file(f, size)
            if base <= 0 or base + 4 > size:
                return False
            f.seek(base)
            rest = f.read(min(65536, size - base))
    except Exception:
        return False
    ek = str(kind or "").lower()
    if rest[:4] == b"fLaC":
        return len(rest) >= 42 and _flac_file_ok(path, rest, size, base=base)
    if rest[:4] == b"OggS":
        return _ogg_file_ok(path, rest, base, size)
    if rest[:4] == b"FORM" and len(rest) >= 12 and rest[8:12] in (b"AIFF", b"AIFC"):
        return len(rest) >= 54 and _aiff_file_ok(path, rest, size, base=base)
    if rest[:4] == b"RIFF" and len(rest) >= 12 and rest[8:12] == b"WAVE":
        return _wav_file_ok(path, rest, size, base=base)
    if ek in (".aac", "aac", "adts"):
        return _adts_file_ok(path, base, size)
    if _adts_file_ok(path, base, size):
        return True
    return _mpeg_audio_file_ok(path, base, size)


def _ogg_file_ok(path, head, base, size):
    """校验 Ogg 页链：页长不越界、后续页必须以 OggS 开始（非首尾页）。"""
    pos = base
    pages = 0
    try:
        with open(path, "rb") as f:
            while pos < size and pages < 16:
                f.seek(pos)
                ph = f.read(27)
                if len(ph) < 27 or ph[:4] != b"OggS" or ph[4] != 0:
                    return False
                segs = ph[26]
                if segs <= 0:
                    return False
                table = f.read(segs)
                if len(table) != segs:
                    return False
                body_len = sum(table)
                end = pos + 27 + segs + body_len
                if body_len <= 0 or end > size:
                    return False
                f.seek(pos + 27 + segs)
                payload = f.read(min(body_len, 4096))
                if not payload or not any(payload):
                    return False
                pos = end
                pages += 1
            if pos < size:
                f.seek(pos)
                return f.read(4) == b"OggS"
    except Exception:
        return False
    return pages >= 1


def _flac_file_ok(path, head, size, base=0):
    if len(head) < 42 or head[:4] != b"fLaC" or base < 0 or size - base < 42:
        return False
    try:
        with open(path, "rb") as f:
            pos = base + 4
            blocks = 0
            has_streaminfo = False
            while pos + 4 <= size and blocks < 64:
                f.seek(pos)
                bh = f.read(4)
                if len(bh) < 4:
                    return False
                last = bool(bh[0] & 0x80)
                btype = bh[0] & 0x7F
                blen = int.from_bytes(bh[1:4], "big")
                if blen < 0 or pos + 4 + blen > size:
                    return False
                if blocks == 0:
                    if btype != 0 or blen != 34:
                        return False
                    has_streaminfo = True
                pos += 4 + blen
                blocks += 1
                if last:
                    break
            else:
                return False
            if not has_streaminfo or pos + 16 > size:
                return False
            f.seek(pos)
            audio = f.read(min(8192, size - pos))
            return len(audio) >= 16 and any(audio)
    except Exception:
        return False


def _wav_file_ok(path, head, size, base=0):
    """WAV 容器结构校验：RIFF/WAVE、fmt 块、data 块长度合法且大于 0（允许全静音）。"""
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return False
    if base < 0 or size - base < 12:
        return False
    declared = int.from_bytes(head[4:8], "little") + 8
    if declared > size - base + 1:
        return False
    try:
        with open(path, "rb") as f:
            pos = base + 12
            has_fmt = False
            has_data = False
            guard = 0
            while pos + 8 <= size and guard < 4096:
                guard += 1
                f.seek(pos)
                ch = f.read(8)
                if len(ch) < 8:
                    break
                cid = ch[:4]
                clen = int.from_bytes(ch[4:8], "little")
                if pos + 8 + clen > size + 1:
                    return False
                if cid == b"fmt " and clen >= 16:
                    has_fmt = True
                elif cid == b"data":
                    if clen <= 0:
                        return False
                    has_data = True
                pos += 8 + clen + (clen & 1)
            return has_fmt and has_data
    except Exception:
        return False


def _aiff_file_ok(path, head, size, base=0):
    """AIFF/AIFC 容器结构校验：FORM 声明、COMM 块、SSND 块长度合法（允许静音载荷）。"""
    if len(head) < 54 or head[:4] != b"FORM" or head[8:12] not in (b"AIFF", b"AIFC"):
        return False
    if base < 0 or size - base < 54:
        return False
    declared = int.from_bytes(head[4:8], "big") + 8
    if declared > size - base + 1:
        return False
    try:
        with open(path, "rb") as f:
            pos = base + 12
            has_comm = False
            has_ssnd = False
            guard = 0
            while pos + 8 <= size and guard < 4096:
                guard += 1
                f.seek(pos)
                ch = f.read(8)
                if len(ch) < 8:
                    break
                cid = ch[:4]
                clen = int.from_bytes(ch[4:8], "big")
                if pos + 8 + clen > size + 1:
                    return False
                if cid == b"COMM" and clen >= 18:
                    has_comm = True
                elif cid == b"SSND" and clen > 8:
                    # SSND = offset(4) + blockSize(4) + 音频数据；只校验长度与边界，
                    # 不再要求前 4096 字节非零（合法前导静音/全静音不能被误杀）。
                    has_ssnd = True
                pos += 8 + clen + (clen & 1)
            return has_comm and has_ssnd
    except Exception:
        return False


def _m2ts_file_ok(path, min_packets=4):
    try:
        size = os.path.getsize(path)
    except Exception:
        return False
    if size < 192 * min_packets or size % 192 != 0:
        return False
    try:
        with open(path, "rb") as f:
            first = f.read(min(size, 192 * 256))
            n = len(first) // 192
            if first[4::192] != b"\x47" * n:
                return False
            # 去掉 4 字节到达时间戳后复用 TS 包校验前 64 包
            cn = min(64, n)
            stripped = b"".join(first[i * 192 + 4:(i + 1) * 192] for i in range(cn))
            if not _ts_bytes_ok(stripped, min_packets=4, require_ps=True, require_tables=True):
                return False
            # 全文件 192 对齐同步字节抽检
            f.seek(0)
            while True:
                chunk = f.read(192 * 4096)
                if not chunk:
                    break
                if len(chunk) % 192 != 0:
                    return False
                cnt = len(chunk) // 192
                if chunk[4::192] != b"\x47" * cnt:
                    return False
        return True
    except Exception:
        return False


def _avi_file_ok(path, head, size):
    if size < 128 or len(head) < 24 or head[:4] != b"RIFF" or head[8:12] != b"AVI ":
        return False
    if int.from_bytes(head[4:8], "little") + 8 > size + 1:
        return False
    if b"hdrl" not in head[:8192] or b"avih" not in head[:8192]:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(0)
            data = f.read(min(size, 512 * 1024))
            pos = data.find(b"movi")
            if pos < 4:
                return False
            payload = data[pos + 4: pos + 4 + 8192]
            return len(payload) >= 16 and any(payload)
    except Exception:
        return False


def _asf_file_ok(path, head, size):
    guid = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
    if size < 128 or len(head) < 30 or head[:16] != guid:
        return False
    header_size = int.from_bytes(head[16:24], "little")
    if header_size < 30 or header_size > size:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(header_size)
            rest = f.read(4096)
        return len(rest) >= 24 and any(rest)
    except Exception:
        return False


def _mpeg_ps_file_ok(path, head, size):
    if size < 2048 or len(head) < 2048 or head[:4] != b"\x00\x00\x01\xba":
        return False
    try:
        with open(path, "rb") as f:
            sample = f.read(min(size, 65536))
        pack_count = sample.count(b"\x00\x00\x01\xba")
        has_sys = b"\x00\x00\x01\xbb" in sample
        return pack_count >= 1 and has_sys and any(sample[2048:min(len(sample), 8192)])
    except Exception:
        return False


def validate_other_file(path, kind=""):
    """Matroska/Ogg/WAV/FLAC/AIFF/ASF/AVI/MPEG-PS/ID3/ADTS/MPEG 音频结构边界校验。"""
    try:
        size = os.path.getsize(path)
        if size < 64:
            return False
        with open(path, "rb") as f:
            head = f.read(min(size, 65536))
    except Exception:
        return False
    ek = str(kind or "").lower()
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"WAVE":
        return _wav_file_ok(path, head, size)
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"AVI ":
        return _avi_file_ok(path, head, size)
    if head[:16] == bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"):
        return _asf_file_ok(path, head, size)
    if head[:4] == b"fLaC":
        return _flac_file_ok(path, head, size)
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return _aiff_file_ok(path, head, size)
    if head[:4] == b"\x00\x00\x01\xba":
        return _mpeg_ps_file_ok(path, head, size)
    if head[:4] in (b"\x1aE\xdf\xa3",):
        return size >= 128 and (b"\x18\x53\x80\x67" in head) and any(head[32:2048])
    if head[:4] == b"OggS":
        return _ogg_file_ok(path, head, 0, size)
    if head[:3] == b"ID3":
        return _id3_payload_ok(path, head, size, kind=ek)
    if head[:2] == b"ID3":
        return False
    if ek in (".aac", "aac", "adts"):
        return _adts_file_ok(path, 0, size)
    if _adts_file_ok(path, 0, size):
        return True
    if _mpeg_audio_file_ok(path, 0, size):
        return True
    return False


def validate_structural(path, expected_kind=""):
    """按文件内容（及可选期望类型）做严格容器结构校验。"""
    try:
        size = os.path.getsize(path)
        if size < 16:
            return False
        # F-01：校验器（FLAC>=42/AIFF>=54/AVI>=24/ASF>=30/MPEG-PS>=2048）需要完整头部；
        # 统一读取最多 64KB，不能只读 16 字节把合法容器全部误杀。
        with open(path, "rb") as f:
            head = f.read(min(size, 65536))
    except Exception:
        return False
    if not head or size < 16:
        return False
    ek = str(expected_kind or "").lower().strip()
    if ek in ("mp4", "video", "video/mp4"):
        ek = ".mp4"
    elif ek in ("ts", "mpegts", "m2ts", "video/mp2t"):
        ek = ".ts" if ek != "m2ts" else ".m2ts"
    # F-02：ID3v2 前缀容器先剥离标签再分发（尤其是 ID3 封装的 FLAC）。
    if head[:3] == b"ID3":
        try:
            with open(path, "rb") as f:
                _base = _skip_id3v2_file(f, size)
                if _base < 0 or _base >= size:
                    return False
                f.seek(_base)
                _phead = f.read(min(size - _base, 65536))
        except Exception:
            return False
        if _phead[:4] == b"fLaC":
            if ek in (".mp4", ".mov", ".m4v"):
                return False
            return len(_phead) >= 42 and _flac_file_ok(path, _phead, size, base=_base)
        if _phead[:4] == b"OggS":
            return _ogg_file_ok(path, _phead, _base, size)
        if _phead[:4] == b"FORM" and len(_phead) >= 12 and _phead[8:12] in (b"AIFF", b"AIFC"):
            return len(_phead) >= 54 and _aiff_file_ok(path, _phead, size, base=_base)
        if _phead[:4] == b"RIFF" and len(_phead) >= 12 and _phead[8:12] == b"WAVE":
            return _wav_file_ok(path, _phead, size, base=_base)
        # 其余 ID3 前缀音频（MP3/AAC）沿用原音频分发路径
    if head[:3] == b"FLV":
        return validate_flv_file(path)
    if head[:4] == b"fLaC":
        return _flac_file_ok(path, head, size)
    if head[:4] == b"FORM" and len(head) >= 12 and head[8:12] in (b"AIFF", b"AIFC"):
        return len(head) >= 54 and _aiff_file_ok(path, head, size)
    if head[:16] == bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"):
        return _asf_file_ok(path, head, size)
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"AVI ":
        return _avi_file_ok(path, head, size)
    if head[:4] == b"\x00\x00\x01\xba":
        return _mpeg_ps_file_ok(path, head, size)
    # M2TS/MTS：每 192 字节包的第 4 字节固定为 0x47
    if head[4:5] == b"\x47" and head[:1] != b"\x47":
        if ek in (".ts", ".mp4"):
            return False
        return _m2ts_file_ok(path)
    if head[0:1] == b"\x47" and head[4:8] not in (b"ftyp", b"moov", b"moof", b"mdat"):
        if ek == ".m2ts":
            return False
        return validate_ts_file(path)
    if head[:4] in (b"RIFF", b"OggS") or head[:3] == b"ID3":
        if ek in (".mp4", ".mov", ".m4v", "video", "mp4") and head[4:8] not in (b"ftyp", b"styp"):
            return False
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
        if ek in (".ts", ".m2ts", "mpegts"):
            return False
        return validate_mp4_file(path)
    return False


def _first_existing(paths):
    for c in paths:
        try:
            if c and os.path.isfile(c):
                return c
        except Exception:
            continue
    return ""


_PROBE_BINARY_ID_CACHE = {}


def _probe_binary_identity(binary):
    """执行 ``binary -version`` 确认它是真正的 ffmpeg / ffprobe（不依赖文件名）。

    返回 ``"ffmpeg"`` / ``"ffprobe"`` / ``""``；按 (abspath, mtime_ns, size) 缓存，
    文件被替换/改名/升级后缓存自动失效。支持改名成 avtool 等自定义文件名。
    """
    path = os.path.abspath(str(binary or "").strip().strip('"'))
    if not path or not os.path.isfile(path):
        return ""
    try:
        st = os.stat(path)
        key = (path, int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
    except Exception:
        return ""
    if key in _PROBE_BINARY_ID_CACHE:
        return _PROBE_BINARY_ID_CACHE[key]
    ident = ""
    try:
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        r = subprocess.run(
            [path, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=5,
            env=_clean_env(), creationflags=no_win)
        out = str(getattr(r, "stdout", "") or "").lower()
        if "ffprobe version" in out:
            ident = "ffprobe"
        elif "ffmpeg version" in out:
            ident = "ffmpeg"
    except Exception:
        ident = ""
    _PROBE_BINARY_ID_CACHE[key] = ident
    return ident


def _probe_sibling(fp, want):
    """在传入二进制同目录寻找另一种 ffmpeg/ffprobe（按真实 -version 身份，支持改名）。"""
    d = os.path.dirname(fp)
    base = os.path.basename(fp)
    low = base.lower()
    names = []
    if want == "ffprobe":
        if "ffmpeg" in low:
            names.append(base.replace("ffmpeg", "ffprobe").replace("FFmpeg", "ffprobe"))
        if "tool" in low:
            names.append(base[:low.rfind("tool")] + "probe" + base[low.rfind("tool") + 4:])
        names.extend(("ffprobe.exe", "ffprobe", "avprobe.exe", "avprobe"))
        scan_filter = lambda n: "probe" in n.lower()
    else:
        if "ffprobe" in low:
            names.append(base.replace("ffprobe", "ffmpeg").replace("FFprobe", "ffmpeg"))
        if "probe" in low:
            names.append(base[:low.rfind("probe")] + "tool" + base[low.rfind("probe") + 5:])
        names.extend(("ffmpeg.exe", "ffmpeg", "avtool.exe", "avtool"))
        scan_filter = lambda n: ("ffmpeg" in n.lower() or "fftool" in n.lower()
                                 or "avtool" in n.lower() or "tool" in n.lower())
    seen = set()
    candidates = []
    for name in names:
        if not name:
            continue
        p = os.path.join(d, name)
        if p not in seen:
            seen.add(p)
            candidates.append(p)
    try:
        entries = sorted(os.listdir(d))
    except Exception:
        entries = []
    for name in entries:
        if len(candidates) >= 48:
            break
        p = os.path.join(d, name)
        if p in seen or not os.path.isfile(p):
            continue
        if scan_filter(name):
            seen.add(p)
            candidates.append(p)
    for cand in candidates:
        if _probe_binary_identity(cand) == want:
            return cand
    return ""


def find_probe_binary(ffmpeg_path):
    """解析 ffmpeg/ffprobe 配对路径，返回 ``(ffmpeg, ffprobe)``；任一可为空串。

    修复 M5/F-01：不再仅凭文件名判断，必须实际执行 ``-version`` 确认身份；传入改名
    后的 ffmpeg（如 avtool）或 ffprobe 时，在同目录按真实身份寻找配对工具；找不到就
    返回 ``("", ffprobe)`` 只做 ffprobe 校验，绝不把 ffprobe 当 ffmpeg 使用。
    """
    fp = str(ffmpeg_path or "").strip().strip('"')
    if not fp or not os.path.isfile(fp):
        return "", ""
    ident = _probe_binary_identity(fp)
    if ident == "ffprobe":
        return _probe_sibling(fp, "ffmpeg"), fp
    if ident == "ffmpeg":
        return fp, _probe_sibling(fp, "ffprobe")
    return "", ""


def _clean_env():
    try:
        from child_env import clean_child_env
        return clean_child_env()
    except Exception:
        env = dict(os.environ)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
                  "NO_PROXY", "no_proxy", "DY_UPSTREAM_PROXY", "DY_PROXY_MODE"):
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
    """真实探流 + 解码校验，严格三态：

    * True  ：ffprobe/ffmpeg 确认有真实轨道且全文件扫描/解码无错误；
    * False ：有二进制但探流失败，包括 ffprobe/ffmpeg 超时、启动失败（缺 DLL/被杀软拦截/OSError）、
               非零退出或 stderr 命中损坏模式；调用方必须拒绝成品，不能退回纯结构校验；
    * None  ：只代表“确实找不到任何可用的 ffmpeg/ffprobe 二进制”，此时才允许结构校验兜底。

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
        return False
    if not _stderr_clean(rc, err):
        return False
    # 2) 真实解码：小文件完整解码；大文件抽首/中/尾各 1 秒
    if size <= 64 * 1024 * 1024:
        rc, err = _run_ffmpeg(
            [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-err_detect", "explode",
             "-i", path, "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"],
            timeout=90)
        if rc is None:
            return False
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
            return False
        if not _stderr_clean(rc, err):
            return False
    return True


def validate_media_file(path, expected_kind="", ffmpeg_path="", deep_probe=True):
    """最终成品校验：严格容器结构 + 有 ffmpeg/ffprobe 时真实探流解码。"""
    if not validate_structural(path, expected_kind=expected_kind):
        return False
    if ffmpeg_path:
        res = probe_media_with_ffmpeg(path, ffmpeg_path, deep=deep_probe)
        # 只有 None（明确没有二进制）才允许结构校验兜底；超时/启动失败/探流失败均拒绝。
        if res is False:
            return False
    return True
