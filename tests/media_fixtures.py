# -*- coding: utf-8 -*-
"""真实 ffmpeg 生成的媒体测试固定资产加载/构造工具。

所有固定资产均由 ffmpeg 4.4.2 真实编码生成，禁止再用空壳 moov、零负载 TS 冒充有效媒体。
"""
import os
import struct

FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "media")


def read_fixture(name):
    with open(os.path.join(FIXTURE_DIR, name), "rb") as f:
        return f.read()


VALID_MP4 = read_fixture("valid.mp4")
VALID_MP4_LONG = read_fixture("valid_long.mp4")
ZERO_MDAT_MP4 = read_fixture("zero_mdat.mp4")
CORRUPT_MDAT_MP4 = read_fixture("corrupt_mdat.mp4")
FMP4_INIT = read_fixture("fmp4_init.mp4")
FMP4_SEG = read_fixture("fmp4_seg.m4s")
FMP4_SEG2 = read_fixture("fmp4_seg2.m4s")
FMP4_CONCAT = read_fixture("fmp4_concat.mp4")
VALID_TS = read_fixture("valid.ts")
VALID_TS_LONG = read_fixture("valid_long.ts")
VALID_M4A = read_fixture("valid.m4a")
VALID_MP3 = read_fixture("valid.mp3")
VALID_WAV = read_fixture("valid.wav")
VALID_WEBM = read_fixture("valid.webm")
VALID_MKV = read_fixture("valid.mkv")
VALID_FLV = read_fixture("valid.flv")


def _mp4_mdat_offset(data):
    off = 0
    n = len(data)
    while off + 8 <= n:
        size = struct.unpack(">I", data[off:off + 4])[0]
        typ = data[off + 4:off + 8]
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", data[off + 8:off + 16])[0]
            hdr = 16
        elif size == 0:
            size = n - off
        if typ == b"mdat":
            return off, hdr, size
        if size < 8:
            break
        off += size
    raise ValueError("no mdat in fixture")


def build_valid_mp4(size=40000):
    """基于真实 ffmpeg MP4 的 ftyp+moov，构造指定总大小的结构有效 MP4。

    mdat 负载为真实 H.264 码流循环填充，含真实非零采样与完整 moov 轨道表。
    """
    size = int(size)
    mdat_off, hdr, mdat_size = _mp4_mdat_offset(VALID_MP4)
    prefix = VALID_MP4[:mdat_off]
    payload = VALID_MP4[mdat_off + hdr:mdat_off + mdat_size]
    target = size - len(prefix) - 8
    if target < 8:
        raise ValueError("size too small for valid mp4: %d" % size)
    reps = (target + len(payload) - 1) // len(payload)
    body = (payload * reps)[:target]
    if not body or body.count(0) == len(body):
        raise ValueError("empty mdat payload")
    return prefix + struct.pack(">I", target + 8) + b"mdat" + body
