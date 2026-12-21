# -*- coding: utf-8 -*-
"""v4.4.1 真机联网运行阶段发现问题的回归测试（TLS 证书补充、系统代理绕过、图集多条目、OK.ru 页面元数据）。"""
import ssl

import app_core as core
import browser_worker as bw
import overseas_extractors as ox
import site_extractors as se


def test_tls_context_helpers_return_ssl_context():
    for mod in (se, bw):
        ctx = mod._ssl_context()
        assert isinstance(ctx, ssl.SSLContext)


def test_build_ytdlp_args_forces_direct_without_proxy(tmp_path):
    args = core.build_ytdlp_args("https://example.com/v", {"link_format": "h264", "capture_mode": "normal"}, str(tmp_path))
    i = args.index("--proxy")
    assert args[i + 1] == ""  # 显式空值，绕开 Windows 系统代理（Hiddify 等）
    assert args[-1] == "https://example.com/v"


def test_build_ytdlp_args_passes_upstream_proxy_when_overseas(tmp_path):
    args = core.build_ytdlp_args("https://example.com/v", {"link_format": "h264", "capture_mode": "normal"},
                                 str(tmp_path), proxy="http://127.0.0.1:12334")
    i = args.index("--proxy")
    assert args[i + 1] == "http://127.0.0.1:12334"


def test_build_ytdlp_args_unique_names_for_multi_entries(tmp_path):
    cfg = {"link_format": "h264", "capture_mode": "normal", "filename_template": "{title}"}
    args = core.build_ytdlp_args("https://example.com/v", cfg, str(tmp_path), unique_names=True)
    outtmpl = args[args.index("-o") + 1]
    assert "%(id)s" in outtmpl


def test_extract_result_streams_keeps_all_gallery_entries():
    res = {
        "ok": True, "title": "图集", "entries": [
            {"id": "1", "title": "图集", "streams": [{"url": "https://cdn/1.jpg", "height": 0}]},
            {"id": "2", "title": "图集", "streams": [{"url": "https://cdn/2.jpg", "height": 0}]},
            {"id": "3", "title": "图集", "streams": [{"url": "https://cdn/3.jpg", "height": 0}]},
        ]}
    streams = core._extract_result_streams(res)
    assert [s["url"] for s in streams] == ["https://cdn/1.jpg", "https://cdn/2.jpg", "https://cdn/3.jpg"]


def test_save_extracted_result_downloads_every_gallery_entry(monkeypatch, tmp_path):
    calls = []

    def fake_ytdlp(url, **kw):
        calls.append((url, kw.get("out_base") or ""))
        p = tmp_path / ("entry_%d.jpg" % len(calls))
        p.write_bytes(b"\xff\xd8\xff" + b"x" * 2048)
        return str(p), ""

    monkeypatch.setattr(bw, "_run_ytdlp", fake_ytdlp)
    monkeypatch.setattr(bw, "_repair_file", lambda p: True)
    monkeypatch.setattr(bw, "_event", lambda *a, **k: None)
    monkeypatch.setattr(bw, "_log", lambda *a, **k: None)
    res = {
        "ok": True, "title": "图集", "entries": [
            {"id": str(i), "title": "图集", "streams": [{"url": "https://cdn/%d.jpg" % i, "ext": ".jpg"}]}
            for i in (1, 2, 3)
        ]}
    fp, err = bw._save_extracted_result(res, {"key": "k1"}, site="pixivision", site_id="pixivision", title="图集")
    assert fp and not err
    assert len(calls) == 3
    assert len({b for _, b in calls}) == 3
    assert [u for u, _ in calls] == ["https://cdn/1.jpg", "https://cdn/2.jpg", "https://cdn/3.jpg"]


def test_okru_native_fallback_reads_unescaped_page_metadata():
    import html as _html
    meta = ('{"flashvars":{"metadata":{"movie":{"title":"OK 测试"},"videos":['
            '{"name":"720p","url":"https://vd1.okcdn.ru/v.mp4"},'
            '{"name":"1080p","url":"https://vd1.okcdn.ru/v1080.mp4"}]}}}')

    class FakeHttp:
        def get_json(self, url, **kw):
            return 200, url, None  # 模拟匿名 API 返回登录页（非 JSON）

        def get_text(self, url, **kw):
            page = '<html><head><title>OK 测试</title></head><body><div data-options="' + _html.escape(meta) + '"></div></body></html>'
            return 200, url, page

    class FakeCtx:
        cookie = ""
        headers = {}
        proxy = ""

        def http(self, **kw):
            return FakeHttp()

    res = ox._ex_ok("https://ok.ru/video/20079905452", FakeCtx())
    assert res.get("ok") is True
    streams = se.best_stream(res)
    assert streams and streams.get("url") == "https://vd1.okcdn.ru/v1080.mp4"


def test_capture_addon_allows_large_4k_video():
    import capture_addon as ca
    # 旧 500MB 上限会误杀 35 分钟 4K 视频（实测失败原因 file too large）
    assert ca.MAX_CAPTURE_FILE_BYTES >= 4 * 1024 ** 3


def test_capture_addon_moves_to_unique_name_when_dest_locked(monkeypatch, out_dir):
    import capture_addon as ca
    part = out_dir + "/.x.part"
    dest = out_dir + "/same.mp4"
    with open(part, "wb") as f:
        f.write(b"data")
    calls = []

    def fake_replace(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise PermissionError(13, "in use")

    monkeypatch.setattr(ca.os, "replace", fake_replace)
    res = ca._move_into_place(part, dest)
    assert res == out_dir + "/same_2.mp4"
    assert len(calls) == 2