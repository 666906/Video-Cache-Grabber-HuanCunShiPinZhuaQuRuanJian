# -*- coding: utf-8 -*-
"""v5.2.0 专项回归：专业后处理（轨道选择/编码画质/HDR/字幕/命名/质检/预设/章节/截图/封面/响度）。"""
import json
import os
import shutil
import subprocess
import sys

import pytest

import postprocess as pp


def _ffmpeg():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for p in (os.path.join(here, "runtime", "ffmpeg", "ffmpeg.exe"),
              r"C:\Users\19095\Desktop\缓存视频抓取软件_便携版\runtime\ffmpeg\ffmpeg.exe",
              os.path.join(here, "runtime", "ffmpeg", "ffmpeg")):
        if os.path.isfile(p):
            return p
    return ""


FF = _ffmpeg()


def _run(cmd, timeout=180):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    return r.returncode, (r.stderr or b"").decode("utf-8", "replace")


@pytest.fixture(scope="module")
def multitrack(tmp_path_factory):
    if not FF:
        pytest.skip("需要 ffmpeg")
    d = tmp_path_factory.mktemp("pp_multi")
    zh = d / "zh.srt"
    en = d / "en.srt"
    zh.write_text("1\n00:00:00,000 --> 00:00:01,900\n你好世界\n", encoding="utf-8")
    en.write_text("1\n00:00:00,000 --> 00:00:01,900\nHello world\n", encoding="utf-8")
    out = d / "sample.mkv"
    code, err = _run([
        FF, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=2",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
        "-i", str(zh), "-i", str(en),
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:0", "-map", "4:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-c:s", "srt",
        "-metadata:s:a:0", "language=chi", "-metadata:s:a:0", "title=中文音轨",
        "-metadata:s:a:1", "language=eng", "-metadata:s:a:1", "title=English Audio",
        "-metadata:s:s:0", "language=chi", "-metadata:s:s:1", "language=eng",
        "-metadata", "title=多轨测试视频", "-shortest", str(out),
    ])
    if code != 0 or not out.is_file():
        pytest.skip("ffmpeg 无法生成多轨样本: " + err[:200])
    return {"dir": str(d), "src": str(out), "zh": str(zh), "en": str(en)}


@pytest.fixture(scope="module")
def simple_video(tmp_path_factory):
    if not FF:
        pytest.skip("需要 ffmpeg")
    d = tmp_path_factory.mktemp("pp_simple")
    out = d / "simple.mp4"
    code, err = _run([
        FF, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=2",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", str(out),
    ])
    if code != 0 or not out.is_file():
        pytest.skip("ffmpeg 无法生成样本: " + err[:200])
    return {"dir": str(d), "src": str(out)}


# ======================================================================
# 1. 选项规范化 / 严格校验 / 配置映射
# ======================================================================
def test_v520_options_normalize_and_validate():
    o = pp.normalize_options({
        "container": "mkv", "video_codec": "h265", "audio_codec": "aac",
        "audio_track": "all", "keep_all_audio": True, "audio_lang": "zh-CN,en",
        "video_track": 2, "subtitle_tracks": "all", "subtitle_lang": "chs",
        "subtitle_extract": "0,2", "subtitle_convert": "webvtt",
        "resolution": "1080p", "fps": "30000/1001", "bit_depth": "10",
        "quality_mode": "bitrate", "video_bitrate": "4500k", "video_preset": "fast",
        "video_tune": "film", "start_time": "1:02", "end_time": "01:03:04",
        "hdr_mode": "tonemap", "tonemap": "mobius", "audio_channels": "2",
        "audio_sample_rate": "48000", "loudnorm": True, "loudnorm_i": "-18",
        "screenshots": "6", "contact_sheet": True, "extract_cover": True,
        "metadata_override": '{"title":"T"}', "output_template": "{title}_{height}p_{vcodec}",
        "keep_chapters": False, "verify": True,
    })
    assert o["video_codec"] == "h265" and o["audio_codec"] == "aac"
    assert o["audio_track"] == "all" and o["keep_all_audio"] is True
    assert o["audio_lang"] == "chi,eng" and o["video_track"] == "2"
    assert o["subtitle_tracks"] == "all" and o["subtitle_lang"] == "chi"
    assert o["subtitle_extract"] == "0,2" and o["subtitle_convert"] == "vtt"
    assert o["resolution"] == "1080" and o["fps"] == "30000/1001"
    assert o["bit_depth"] == "10" and o["quality_mode"] == "bitrate"
    assert o["video_bitrate"] == "4500k" and o["video_preset"] == "fast"
    assert o["video_tune"] == "film" and o["start_time"] == "00:01:02"
    assert o["end_time"] == "01:03:04" and o["hdr_mode"] == "tonemap_sdr"
    assert o["tonemap"] == "mobius" and o["audio_channels"] == "stereo"
    assert o["audio_sample_rate"] == "48000" and o["loudnorm"] is True
    assert o["loudnorm_i"] == -18.0 and o["screenshots"] == 6
    assert o["contact_sheet"] and o["extract_cover"]
    assert o["metadata_override"] == {"title": "T"}
    assert o["output_template"] == "{title}_{height}p_{vcodec}"
    assert o["keep_chapters"] is False
    # 旧值兼容
    old = pp.normalize_options({"container": "keep", "video_codec": "keep", "audio_codec": "auto"})
    assert old["container"] == "auto" and old["video_codec"] == "copy" and old["audio_codec"] == "copy"
    # 仅设置 CRF 时自动从 copy 升级 h264，避免设置无效
    assert pp.normalize_options({"video_crf": "23"})["video_codec"] == "h264"
    # 严格校验
    errs = pp.validate_options({"resolution": "abc", "fps": "999", "start_time": "00:00:05",
                                "end_time": "00:00:02", "loudnorm": True, "loudnorm_i": "-99",
                                "screenshots": 99, "output_template": "../evil/{bad}",
                                "metadata_override": "not-json", "chapters_file": "Z:/no/such/file.txt"})
    joined = " | ".join(errs)
    assert "分辨率" in joined and "帧率" in joined and "结束时间必须大于开始时间" in joined
    assert "响度目标 I" in joined and "截图数量" in joined and "命名模板" in joined
    assert "元数据覆盖" in joined and "章节文件不存在" in joined
    assert pp.validate_options({}) == []


def test_v520_needs_processing_and_config_roundtrip():
    assert pp.needs_processing(pp.normalize_options({})) is False
    for opt in ({"resolution": "720"}, {"loudnorm": True}, {"video_crf": "25"},
                {"screenshots": 3}, {"subtitle_extract": "all"}, {"output_template": "{title}"},
                {"keep_all_audio": True}, {"hdr_mode": "tonemap_sdr"}, {"chapters_file": "x.json"},
                {"metadata_override": '{"artist":"A"}}', "subtitle_convert": "vtt"},
                {"extract_cover": True}, {"keep_chapters": False}):
        assert pp.needs_processing(pp.normalize_options(opt)) is True, opt
    cfg = {"post_container": "mkv", "post_video_codec": "h265", "embed_subtitles": True,
           "post_resolution": "720", "post_loudnorm": True, "post_screenshots": 4,
           "post_subtitle_extract": "0", "post_output_template": "{title}_{height}p",
           "post_remove_source": True}
    raw = pp.options_from_config(cfg)
    o = pp.normalize_options(raw, env={})
    assert o["container"] == "mkv" and o["video_codec"] == "h265"
    assert o["resolution"] == "720" and o["loudnorm"] and o["screenshots"] == 4
    assert o["subtitle_extract"] == "0" and o["remove_source"] is True
    cfg2 = pp.config_from_options(o)
    assert cfg2["post_video_codec"] == "h265" and cfg2["post_output_template"] == "{title}_{height}p"
    assert cfg2["post_remove_source"] is True
    assert pp.CFG_TO_OPTION["post_verify"] == "verify"
    assert len(pp.DEFAULT_POST_OPTIONS) >= 48


# ======================================================================
# 2. 预设 CRUD / 应用 / 容错
# ======================================================================
def test_v520_presets_crud_and_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("DY_PP_PRESETS_FILE", str(tmp_path / "presets.json"))
    all0 = pp.list_presets()
    for k in ("lossless", "mp4-compatible", "mobile-720p", "audio-mp3", "archive-mkv", "hevc-compact"):
        assert k in all0 and all0[k]["builtin"]
    mp4 = pp.get_preset("mp4-compatible")
    assert mp4["container"] == "mp4" and mp4["video_codec"] == "h264" and mp4["audio_codec"] == "aac"
    cfg = pp.apply_preset_to_config({}, "mobile-720p")
    assert cfg["post_resolution"] == "720" and cfg["post_video_crf"] == "24"
    assert cfg["post_preset"] == "mobile-720p"
    # 用户预设保存/读取/删除
    pp.save_preset("我的归档", {"container": "mkv", "video_codec": "copy", "embed_subtitles": True})
    got = pp.get_preset("我的归档")
    assert got["container"] == "mkv" and got["embed_subtitles"] is True and got["verify"] is True
    assert "我的归档" in pp.list_presets() and not pp.list_presets()["我的归档"]["builtin"]
    with pytest.raises(ValueError):
        pp.save_preset("archive-mkv", {"container": "mp4"})
    with pytest.raises(ValueError):
        pp.delete_preset("archive-mkv")
    assert pp.delete_preset("我的归档") is True
    assert pp.get_preset("我的归档") is None
    assert pp.delete_preset("不存在") is False
    # 损坏/非法名称文件不崩溃
    (tmp_path / "bad.json").write_text("{broken", encoding="utf-8")
    assert pp.load_presets(str(tmp_path / "bad.json")) == {}
    (tmp_path / "names.json").write_text(json.dumps({"presets": {"../evil": {"container": "mp4"}}}),
                                        encoding="utf-8")
    assert pp.load_presets(str(tmp_path / "names.json")) == {}
    assert pp.apply_preset_to_config({}, "nope") is None


# ======================================================================
# 3. 媒体探测（ffmpeg -i）与命令构造
# ======================================================================
@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_probe_multitrack_and_command(multitrack):
    info = pp.probe_media_full(multitrack["src"], ffmpeg=FF)
    assert info["ok"] and info["duration"] > 1.5
    assert len(info["video_streams"]) == 1 and len(info["audio_streams"]) == 2
    assert len(info["subtitle_streams"]) == 2
    v = info["video_streams"][0]
    assert v["width"] == 320 and v["height"] == 240 and v["fps"] == 25.0
    assert info["audio_streams"][0]["language"] == "chi"
    assert info["audio_streams"][1]["language"] == "eng"
    assert info["audio_streams"][0]["title"].startswith("中文")
    assert info["subtitle_streams"][1]["language"] == "eng"
    # 按语言选择音轨/字幕轨 + 保留全部音轨
    o = pp.normalize_options({"container": "mkv", "audio_lang": "eng", "audio_codec": "aac",
                              "subtitle_lang": "eng", "embed_subtitles": True})
    cmd = " ".join(pp.build_ffmpeg_command("ffmpeg", multitrack["src"], "out.mkv", o, probe=info))
    assert "-map 0:a:1?" in cmd and "-map 0:s:1?" in cmd and "-c:s copy" in cmd
    o_all = pp.normalize_options({"container": "mkv", "audio_track": "all", "keep_all_audio": True,
                                  "audio_codec": "copy"})
    cmd_all = " ".join(pp.build_ffmpeg_command("ffmpeg", multitrack["src"], "out.mkv", o_all, probe=info))
    assert "-map 0:a?" in cmd_all
    # 直接指定轨道
    o_idx = pp.normalize_options({"container": "mkv", "audio_track": "1", "audio_codec": "copy"})
    cmd_idx = " ".join(pp.build_ffmpeg_command("ffmpeg", multitrack["src"], "out.mkv", o_idx, probe=info))
    assert "-map 0:a:1?" in cmd_idx
    # 字幕语言过滤
    assert len(pp._selected_embedded_subs(o, info)) == 1
    assert pp._selected_embedded_subs(o, info)[0]["language"] == "eng"
    # 硬件编码命令与 CPU 回退映射
    ohw = pp.normalize_options({"container": "mp4", "video_codec": "h264_nvenc", "video_crf": "22"})
    cmd_hw = " ".join(pp.build_ffmpeg_command("ffmpeg", "a.mp4", "b.mp4", ohw))
    assert "h264_nvenc" in cmd_hw and "-cq 22" in cmd_hw
    assert pp._CPU_FALLBACK["h264_nvenc"] == "h264"
    # 分辨率/fps/裁剪/响度/滤镜链
    of = pp.normalize_options({"container": "mp4", "video_codec": "h264", "resolution": "180",
                               "fps": "30", "start_time": "00:00:01", "end_time": "00:00:03",
                               "loudnorm": True, "audio_codec": "copy", "audio_channels": "mono",
                               "audio_sample_rate": "48000", "video_tune": "film"})
    cmd_f = " ".join(pp.build_ffmpeg_command("ffmpeg", multitrack["src"], "out.mp4", of, probe=info))
    assert "-ss 00:00:01" in cmd_f and "-t 2" in cmd_f
    assert "scale=-2:'min(ih,180)'" in cmd_f and "fps=30" in cmd_f
    assert "loudnorm=I=-16.0:TP=-1.5:LRA=11.0" in cmd_f and "-c:a aac" in cmd_f
    assert "-ac 1" in cmd_f and "-ar 48000" in cmd_f and "-tune film" in cmd_f
    # 采样率 48000 时 h264 应编码而非 copy
    assert "-c:v libx264" in cmd_f
    # HDR tone-map 滤镜
    probe_hdr = dict(info, is_hdr=True)
    ot = pp.normalize_options({"container": "mp4", "video_codec": "h264", "hdr_mode": "tonemap_sdr",
                                "tonemap": "hable"})
    cmd_t = " ".join(pp.build_ffmpeg_command("ffmpeg", multitrack["src"], "out.mp4", ot, probe=probe_hdr))
    assert "zscale=t=linear" in cmd_t and "tonemap=tonemap=hable" in cmd_t
    # 模板渲染清理非法路径字符且不允许路径穿越
    name = pp._render_output_name("{title}_{height}p_{vcodec}", {"title": "A/B:C?*"}, info,
                                  pp.normalize_options({"video_codec": "h265"}), "orig.mp4", "mp4")
    assert "/" not in name and ":" not in name and "?" not in name
    assert name.endswith("_240p_h265.mp4")
    assert pp._norm_output_template("../x/{title}") == "" and pp._norm_output_template("{unknown}") == ""


# ======================================================================
# 4. 真实 FFmpeg：轨道选择 / 字幕过滤 / 提取与转换
# ======================================================================
@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_real_tracks_subtitles_extract_convert(multitrack, tmp_path):
    src_dir = multitrack["dir"]
    src = os.path.join(src_dir, "sample.mkv")
    # 造带语言标记的外挂字幕（同名同目录）
    out_dir = str(tmp_path / "out")
    os.makedirs(out_dir, exist_ok=True)
    for ext_lang, txt in (("chi", "中文字幕"), ("eng", "英文字幕")):
        with open(os.path.join(src_dir, "sample.%s.srt" % ext_lang), "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,900\n%s\n" % txt)
    # 只选英文音轨 + 只嵌英文外挂字幕
    res = pp.postprocess_file(src, {
        "container": "mkv", "audio_codec": "aac", "audio_bitrate": "128k",
        "audio_lang": "eng", "embed_subtitles": True, "subtitle_lang": "eng",
        "subtitle_tracks": "none", "verify": True,
    }, ffmpeg=FF, out_dir=out_dir)
    assert res["ok"], res.get("error")
    out_probe = pp.probe_media(res["output"], ffmpeg=FF)
    assert len(out_probe["audio_streams"]) == 1
    assert out_probe["audio_streams"][0]["language"] == "eng"
    assert len(out_probe["subtitle_streams"]) == 1
    assert out_probe["subtitle_streams"][0]["language"] == "eng"
    # 保留全部音轨 + 嵌入选中的内嵌字幕轨（不额外带外挂）
    res_all = pp.postprocess_file(src, {
        "container": "mkv", "audio_track": "all", "keep_all_audio": True, "audio_codec": "copy",
        "embed_subtitles": True, "subtitle_lang": "chi", "subtitle_tracks": "auto",
        "verify": True,
    }, ffmpeg=FF, out_dir=out_dir)
    assert res_all["ok"], res_all.get("error")
    p_all = pp.probe_media(res_all["output"], ffmpeg=FF)
    assert len(p_all["audio_streams"]) == 2
    # 内嵌字幕 chi + 外挂字幕 chi（同目录同名）至少 1 条，且语言都是 chi
    assert len(p_all["subtitle_streams"]) >= 1
    assert all(s["language"] == "chi" for s in p_all["subtitle_streams"])
    # 仅提取内嵌字幕并转 VTT：主文件不被复制，附加产物生成
    res_ex = pp.postprocess_file(src, {
        "subtitle_extract": "all", "subtitle_convert": "vtt", "verify": False,
    }, ffmpeg=FF, out_dir=str(tmp_path / "extras"))
    assert res_ex["ok"], res_ex.get("error")
    assert res_ex["changed"] is False and res_ex["output"] == src
    vtts = [f for f in res_ex["extras"] if f.lower().endswith(".vtt")]
    assert len(vtts) == 2, res_ex
    for f in vtts:
        assert "WEBVTT" in open(f, "r", encoding="utf-8", errors="replace").read()
    assert all(os.path.isfile(f) for f in res_ex["files"])


# ======================================================================
# 5. 真实 FFmpeg：转码参数 / 裁剪 / 响度 / 10bit / 硬件回退
# ======================================================================
@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_real_transcode_filters_quality(simple_video, tmp_path):
    src = simple_video["src"]
    out_dir = str(tmp_path / "t1")
    os.makedirs(out_dir, exist_ok=True)
    res = pp.postprocess_file(src, {
        "container": "mp4", "video_codec": "h264", "video_preset": "ultrafast",
        "video_crf": "28", "resolution": "180", "fps": "10",
        "start_time": "0.2", "end_time": "1.2",
        "audio_codec": "copy", "loudnorm": True, "audio_channels": "mono",
        "audio_sample_rate": "48000", "verify": True,
    }, ffmpeg=FF, out_dir=out_dir)
    assert res["ok"], res.get("error")
    p = pp.probe_media(res["output"], ffmpeg=FF)
    v = p["video_streams"][0]
    assert v["height"] <= 180 and abs(v["fps"] - 10.0) < 0.2
    assert abs(p["duration"] - 1.0) < 0.35, p["duration"]
    a = p["audio_streams"][0]
    assert a["channels"] == 1 and a["sample_rate"] == 48000
    # 码率模式
    res_br = pp.postprocess_file(src, {
        "container": "mp4", "video_codec": "h264", "quality_mode": "bitrate",
        "video_bitrate": "300k", "video_preset": "ultrafast", "audio_codec": "aac",
        "audio_bitrate": "96k", "verify": True,
    }, ffmpeg=FF, out_dir=out_dir)
    assert res_br["ok"], res_br.get("error")
    # 10bit HEVC 输出
    res_10 = pp.postprocess_file(src, {
        "container": "mp4", "video_codec": "h265", "bit_depth": "10", "video_preset": "ultrafast",
        "video_crf": "30", "start_time": "0", "end_time": "0.8", "audio_codec": "copy",
        "verify": True,
    }, ffmpeg=FF, out_dir=out_dir)
    assert res_10["ok"], res_10.get("error")
    p10 = pp.probe_media(res_10["output"], ffmpeg=FF)
    assert p10["video_streams"][0]["bit_depth"] == 10, p10["video_streams"][0]
    # 硬件编码不可用时自动回退 CPU（允许本机真的支持硬件编码成功）
    res_hw = pp.postprocess_file(src, {
        "container": "mp4", "video_codec": "h264_nvenc", "video_preset": "ultrafast",
        "start_time": "0", "end_time": "0.6", "audio_codec": "copy",
        "hardware_fallback": True, "verify": True,
    }, ffmpeg=FF, out_dir=out_dir)
    assert res_hw["ok"], res_hw.get("error")
    if res_hw["warnings"]:
        assert any("回退 CPU" in w for w in res_hw["warnings"]), res_hw["warnings"]


# ======================================================================
# 6. 真实 FFmpeg：HDR 探测与 tone-mapping
# ======================================================================
@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_real_hdr_detect_and_tonemap(tmp_path):
    src = str(tmp_path / "hdr.mp4")
    code, err = _run([
        FF, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=s=160x120:r=10:d=1",
        "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
        "-x265-params", "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:log-level=error",
        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
        "-tag:v", "hvc1", src,
    ])
    if code != 0 or not os.path.isfile(src):
        pytest.skip("无法生成 HDR 10bit 样本: " + err[:200])
    probe = pp.probe_media(src, ffmpeg=FF)
    assert probe["ok"] and probe["video_streams"][0]["bit_depth"] == 10
    assert probe["is_hdr"] is True, probe["video_streams"][0]
    res = pp.postprocess_file(src, {
        "container": "mp4", "video_codec": "h264", "video_preset": "ultrafast",
        "video_crf": "28", "hdr_mode": "tonemap_sdr", "tonemap": "hable", "verify": True,
    }, ffmpeg=FF, out_dir=str(tmp_path / "sdr"))
    assert res["ok"], res.get("error")
    out = pp.probe_media(res["output"], ffmpeg=FF)
    v = out["video_streams"][0]
    assert v["pix_fmt"] == "yuv420p" or v["bit_depth"] == 8, v


# ======================================================================
# 7. 真实 FFmpeg：命名模板 / 章节 / 元数据 / 截图 / 图集 / 封面提取
# ======================================================================
@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_real_naming_chapters_metadata_shots(simple_video, tmp_path):
    src = simple_video["src"]
    out_dir = str(tmp_path / "n1")
    os.makedirs(out_dir, exist_ok=True)
    chap_json = tmp_path / "chapters.json"
    chap_json.write_text(json.dumps([
        {"start": 0, "end": 1.0, "title": "第一段"},
        {"start": 1.0, "end": 2.0, "title": "第二段"},
    ], ensure_ascii=False), encoding="utf-8")
    info = {"title": "My:Video/Test?*", "uploader": "Tester", "id": "abc123",
            "extractor_key": "Example", "upload_date": "20261223"}
    res = pp.postprocess_file(src, {
        "container": "mp4", "video_codec": "h264", "video_preset": "ultrafast",
        "video_crf": "30", "output_template": "{date}_{title}_{height}p_{vcodec}",
        "metadata_override": {"title": "Override Title", "artist": "Tester"},
        "keep_chapters": True, "chapters_file": str(chap_json),
        "screenshots": 2, "contact_sheet": True, "extract_cover": True, "verify": True,
    }, info=info, ffmpeg=FF, out_dir=out_dir)
    assert res["ok"], res.get("error")
    base = os.path.basename(res["output"])
    assert base.startswith("20261223_My_Video_Test") and base.endswith("_240p_h264.mp4"), base
    assert "/" not in base and "?" not in base and ":" not in base
    p = pp.probe_media(res["output"], ffmpeg=FF)
    assert p["chapters"] >= 2, p["chapters"]
    shots = [f for f in res["extras"] if "_shot_" in os.path.basename(f)]
    sheets = [f for f in res["extras"] if "_contact" in os.path.basename(f)]
    assert len(shots) == 2, res["extras"]
    assert len(sheets) == 1 and os.path.getsize(sheets[0]) > 1000
    assert os.path.getsize(res["output"]) > 5000
    # 封面提取：无封面文件时给出 warning 且不失败
    assert any("封面" in w for w in res["warnings"]), res["warnings"]
    # 删除章节
    res2 = pp.postprocess_file(src, {"container": "mkv", "keep_chapters": False, "verify": True},
                               ffmpeg=FF, out_dir=out_dir)
    assert res2["ok"], res2.get("error")


# ======================================================================
# 8. 真实 FFmpeg：纯音频 + 封面 + 元数据 + 响度
# ======================================================================
@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_real_audio_only_cover_loudnorm(simple_video, tmp_path):
    if not FF:
        pytest.skip("需要 ffmpeg")
    # 生成一张 64x64 封面
    cover = str(tmp_path / "cover.jpg")
    code, err = _run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                      "-i", "color=c=red:s=64x64:d=0.1", "-frames:v", "1", cover])
    if code != 0 or not os.path.isfile(cover):
        pytest.skip("无法生成封面图: " + err[:160])
    # 把封面放到源旁边，供 embed_cover 自动发现
    src = simple_video["src"]
    src_copy = str(tmp_path / "song.mp4")
    shutil.copy2(src, src_copy)
    with open(str(tmp_path / "song.jpg"), "wb") as f:
        f.write(open(cover, "rb").read())
    res = pp.postprocess_file(src_copy, {
        "container": "m4a", "audio_only": True, "audio_codec": "aac", "audio_bitrate": "128k",
        "embed_cover": True, "embed_metadata": True, "loudnorm": True,
        "audio_channels": "stereo", "audio_sample_rate": "44100",
        "metadata_override": {"title": "Song Title", "artist": "Singer"},
        "verify": True,
    }, info={"title": "x", "uploader": "y"}, ffmpeg=FF, out_dir=str(tmp_path / "a1"))
    assert res["ok"], res.get("error")
    p = pp.probe_media_full(res["output"], ffmpeg=FF)
    assert p["audio_streams"] and p["audio_streams"][0]["channels"] == 2
    assert p["audio_streams"][0]["sample_rate"] == 44100
    assert len(p["attached_pics"]) >= 1, p
    # 封面提取附加产物
    res2 = pp.postprocess_file(res["output"], {"extract_cover": True, "verify": False},
                               ffmpeg=FF, out_dir=str(tmp_path / "a2"))
    assert res2["ok"], res2.get("error")
    covs = [f for f in res2["extras"] if ".cover" in os.path.basename(f)]
    assert len(covs) == 1 and os.path.getsize(covs[0]) > 100


# ======================================================================
# 9. 质检失败不破坏源文件 / 取消 / 临时文件清理
# ======================================================================
@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_verify_failure_keeps_source_and_cleanup(simple_video, tmp_path, monkeypatch):
    src = simple_video["src"]
    out_dir = str(tmp_path / "bad")
    os.makedirs(out_dir, exist_ok=True)
    real_verify = pp.verify_media_output
    monkeypatch.setattr(pp, "verify_media_output", lambda *a, **k: (False, "模拟质检失败"))
    before = open(src, "rb").read()
    res = pp.postprocess_file(src, {"container": "mkv", "verify": True}, ffmpeg=FF, out_dir=out_dir)
    assert res["ok"] is False and "质检" in res["error"]
    assert os.path.isfile(src) and open(src, "rb").read() == before
    assert not [f for f in os.listdir(out_dir) if f.startswith(".") or f.endswith(".mkv")]
    monkeypatch.setattr(pp, "verify_media_output", real_verify)
    # 取消
    class C:
        def is_set(self):
            return True
    res_c = pp.postprocess_file(src, {"container": "mp4", "video_codec": "h264"}, ffmpeg=FF, cancel=C(),
                                out_dir=out_dir)
    assert res_c["ok"] is False and "取消" in res_c["error"]
    assert os.path.isfile(src)
    assert not [f for f in os.listdir(out_dir) if f.startswith(".")]


# ======================================================================
# 10. 审计回归：容器硬约束 / 音频升级 / 字幕选轨 / 模板 / 裁剪字幕同步
# ======================================================================
def test_v520_audit_unit_selection_template_and_constraints():
    # WebM 只允许 Opus，不允许 FLAC
    o = pp.normalize_options({"container": "webm", "audio_codec": "flac", "video_codec": "copy"})
    assert o["audio_codec"] == "opus" and o["video_codec"] == "vp9"
    # 视频路径只设采样率/声道时 audio copy 必须升级为可编码，否则 -ar/-ac 被 ffmpeg 忽略
    assert pp.normalize_options({"audio_sample_rate": "44100"})["audio_codec"] == "aac"
    assert pp.normalize_options({"audio_channels": "mono"})["audio_codec"] == "aac"
    assert pp.normalize_options({"container": "webm", "audio_channels": "mono"})["audio_codec"] == "opus"
    # MP4/MOV/WebM 位图字幕必须被过滤；指定语言无匹配时不得偷偷嵌入全部语言
    probe = {"subtitle_streams": [
        {"track": 0, "codec": "subrip", "language": "chi"},
        {"track": 1, "codec": "hdmv_pgs_subtitle", "language": "eng"},
    ]}
    mp4_opts = pp.normalize_options({"container": "mp4", "embed_subtitles": True, "subtitle_lang": "eng"})
    assert pp._selected_embedded_subs(mp4_opts, probe) == []  # eng 只有位图，MP4 装不了 -> 空
    mp4_all = pp.normalize_options({"container": "mp4", "embed_subtitles": True, "subtitle_tracks": "all"})
    sel = pp._selected_embedded_subs(mp4_all, probe)
    assert [s["codec"] for s in sel] == ["subrip"]
    mp4_exp = pp.normalize_options({"container": "mp4", "embed_subtitles": True, "subtitle_tracks": "1"})
    assert pp._selected_embedded_subs(mp4_exp, probe) == []
    mkv_exp = pp.normalize_options({"container": "mkv", "embed_subtitles": True, "subtitle_tracks": "1"})
    assert [s["codec"] for s in pp._selected_embedded_subs(mkv_exp, probe)] == ["hdmv_pgs_subtitle"]
    # probe 缺失 + 显式字幕轨：必须直接映射 0:s:N，而不是什么都不映射
    cmd_probe_none = pp.build_ffmpeg_command(
        "ffmpeg", "in.mp4", "out.mkv",
        {"container": "mkv", "embed_subtitles": True, "subtitle_tracks": "0"},
        probe=None)
    assert "0:s:0?" in cmd_probe_none, cmd_probe_none
    # 模板里的版本号点号不是扩展名；vcodec/acodec 为 copy 时使用源实际编码；容器以真实输出为准
    name = pp._render_output_name("v1.0_{title}", {"title": "演示"}, {"video_streams": [{"codec": "hevc"}],
                                   "audio_streams": [{"codec": "aac"}]},
                                  {"video_codec": "copy", "audio_codec": "copy"}, "src.mp4", "mkv")
    assert name == "v1.0_演示.mkv", name
    name2 = pp._render_output_name("{orig_name}_{vcodec}_{acodec}", {}, {"video_streams": [{"codec": "hevc"}],
                                    "audio_streams": [{"codec": "aac"}]},
                                   {"video_codec": "copy", "audio_codec": "copy"}, "x.mp4", "mp4")
    assert name2 == "x_h265_aac.mp4", name2
    # 仅关闭软字幕时，subtitle_tracks 非默认不应触发多余转码
    assert pp.normalize_options({"subtitle_tracks": "0"})["subtitle_tracks"] == "0"
    # wav/opus 纯音频 + 封面由 postprocess_file 跳过并提示（见真实 FF 测试）


@pytest.mark.skipif(not FF, reason="需要 ffmpeg")
def test_v520_audit_real_cover_audio_template_and_subtitle_trim(tmp_path):
    d = str(tmp_path)
    # 48k 双声道源 + 封面
    src = os.path.join(d, "src48.mp4")
    code, err = _run([
        FF, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=25:d=4",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4:sample_rate=48000",
        "-ac", "2", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", src])
    assert code == 0, err
    cover = os.path.join(d, "src48.jpg")
    code, err = _run([FF, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                      "-i", "color=c=red:s=64x64:d=0.1", "-frames:v", "1", cover])
    assert code == 0, err
    # WAV + 封面：不再失败，跳过封面并给出提示
    r = pp.postprocess_file(src, {"audio_only": True, "container": "wav", "embed_cover": True,
                                  "output_template": "{orig_name}_wav40"}, ffmpeg=FF, out_dir=d)
    assert r["ok"], r.get("error")
    assert any("不支持内嵌封面" in w for w in r["warnings"]), r["warnings"]
    assert r["output"].endswith("src48_wav40.wav")
    # Opus + 封面：同样跳过并提示；WebM + FLAC 自动改 Opus；WebM + 封面跳过并提示
    r = pp.postprocess_file(src, {"audio_only": True, "container": "opus", "embed_cover": True,
                                  "output_template": "{orig_name}_op40"}, ffmpeg=FF, out_dir=d)
    assert r["ok"] and any("不支持内嵌封面" in w for w in r["warnings"]), r
    r = pp.postprocess_file(src, {"container": "webm", "audio_codec": "flac",
                                  "output_template": "{orig_name}_web40"}, ffmpeg=FF, out_dir=d)
    assert r["ok"], r.get("error")
    p = pp.probe_media(r["output"], ffmpeg=FF)
    assert p["audio_streams"] and p["audio_streams"][0]["codec"] == "opus"
    r = pp.postprocess_file(src, {"container": "webm", "embed_cover": True,
                                  "output_template": "{orig_name}_webc40"}, ffmpeg=FF, out_dir=d)
    assert r["ok"] and any("WebM 容器不支持内嵌封面" in w for w in r["warnings"]), r
    # 视频路径只改采样率/声道：copy 自动升级编码，输出真实生效并通过质检
    r = pp.postprocess_file(src, {"audio_sample_rate": "44100", "audio_channels": "mono",
                                  "output_template": "{orig_name}_aud40"}, ffmpeg=FF, out_dir=d)
    assert r["ok"], r.get("error")
    pa = pp.probe_media(r["output"], ffmpeg=FF)
    assert pa["audio_streams"][0]["channels"] == 1 and pa["audio_streams"][0]["sample_rate"] == 44100
    # 模板版本点号 + 输出扩展名
    r = pp.postprocess_file(src, {"output_template": "v1.0_{title}", "embed_metadata": True},
                            info={"title": "演示"}, ffmpeg=FF, out_dir=d)
    assert r["ok"] and os.path.basename(r["output"]) == "v1.0_演示.mp4", r
    # 裁剪 + 字幕烧录：字幕事件在 1s-4s，从 1s 裁剪后成片开头应立即出现字幕
    srt = os.path.join(d, "burn.srt")
    with open(srt, "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:04,000\nHELLO TRIM\n")
    r = pp.postprocess_file(src, {"start_time": "1", "burn_subtitles": srt,
                                  "output_template": "{orig_name}_tb40"}, ffmpeg=FF, out_dir=d)
    assert r["ok"], r.get("error")
    frame = os.path.join(d, "tb40.png")
    code, err = _run([FF, "-y", "-hide_banner", "-loglevel", "error", "-ss", "0.2", "-i", r["output"],
                      "-frames:v", "1", frame])
    assert code == 0, err
    from PIL import Image
    im = Image.open(frame).convert("L")
    assert im.getextrema()[1] > 180, im.getextrema()  # 灰底+白字，字幕必须出现
    # 裁剪 + 内嵌字幕软混流：时间轴随裁剪前移（输出字幕从 0s 开始）
    emb = os.path.join(d, "emb.mkv")
    code, err = _run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-i", srt,
                      "-map", "0", "-map", "1", "-c", "copy", "-c:s", "srt", emb])
    assert code == 0, err
    r = pp.postprocess_file(emb, {"start_time": "1", "embed_subtitles": True,
                                  "output_template": "{orig_name}_trim40"}, ffmpeg=FF, out_dir=d)
    assert r["ok"], r.get("error")
    out_srt = os.path.join(d, "trim40.out.srt")
    code, err = _run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", r["output"],
                      "-map", "0:s:0", "-c:s", "srt", out_srt])
    assert code == 0, err
    text = open(out_srt, encoding="utf-8", errors="replace").read()
    assert "00:00:00," in text and "00:00:03," in text, text