# -*- coding: utf-8 -*-
"""v4.4.2：取消固定 4GB 上限，超过 1GB 下载前询问用户确认 + 磁盘空间保护。"""
import inspect
import json
import os
import threading
import time

import pytest


def test_default_threshold_is_strictly_over_1gb(monkeypatch):
    import download_confirm as dc
    monkeypatch.delenv("DY_LARGE_CONFIRM_BYTES", raising=False)
    assert dc.threshold_bytes() == 1024 ** 3
    assert dc.needs_confirm(1024 ** 3) is False
    assert dc.needs_confirm(1024 ** 3 + 1) is True
    assert dc.needs_confirm(5 * 1024 ** 3) is True


def test_threshold_env_can_disable_or_override(monkeypatch):
    import download_confirm as dc
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "0")
    assert dc.threshold_bytes() == 0
    assert dc.needs_confirm(99 * 1024 ** 3) is False
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "2048")
    assert dc.needs_confirm(2049) is True
    assert dc.needs_confirm(2048) is False


def test_auto_confirm_env(monkeypatch):
    import download_confirm as dc
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "1")
    assert dc.request_confirmation(5000) == (True, "auto-allow")
    monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "0")
    assert dc.request_confirmation(5000) == (False, "auto-deny")


@pytest.mark.parametrize("allow", [True, False])
def test_request_confirmation_cross_process_handshake(tmp_path, monkeypatch, allow):
    import download_confirm as dc
    monkeypatch.setenv("DY_CONFIRM_DIR", str(tmp_path / "confirm"))
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.delenv("DY_AUTO_CONFIRM_LARGE", raising=False)
    result = {}

    def worker():
        result["r"] = dc.request_confirmation(5000, title="测试视频", site="抖音", kind="direct", timeout=5)

    t = threading.Thread(target=worker)
    t.start()
    reqs = []
    deadline = time.time() + 3
    while time.time() < deadline:
        reqs = dc.pending_requests()
        if reqs:
            break
        time.sleep(0.05)
    assert reqs, "请求文件未生成"
    path, data = reqs[0]
    assert data["bytes"] == 5000
    assert data["title"] == "测试视频"
    assert data["site"] == "抖音"
    assert data["pid"] == os.getpid()
    assert dc.write_answer(os.path.dirname(path), path, allow) is True
    t.join(3)
    assert not t.is_alive()
    assert result["r"] == (allow, "allowed" if allow else "denied")
    assert not os.path.exists(path)
    # 应答文件由 worker 清理
    left = [n for n in os.listdir(os.path.dirname(path)) if n.startswith(("req-", "ans-"))]
    assert left == []


def test_request_confirmation_timeout_cleans_request(tmp_path, monkeypatch):
    import download_confirm as dc
    monkeypatch.setenv("DY_CONFIRM_DIR", str(tmp_path / "confirm"))
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.delenv("DY_AUTO_CONFIRM_LARGE", raising=False)
    t0 = time.time()
    res = dc.request_confirmation(5000, timeout=0.25)
    assert res == (False, "timeout")
    assert time.time() - t0 < 2
    assert [n for n in os.listdir(tmp_path / "confirm") if n.startswith("req-")] == []


def test_request_confirmation_cancel_event(tmp_path, monkeypatch):
    import download_confirm as dc
    monkeypatch.setenv("DY_CONFIRM_DIR", str(tmp_path / "confirm"))
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.delenv("DY_AUTO_CONFIRM_LARGE", raising=False)
    ev = threading.Event()
    ev.set()
    assert dc.request_confirmation(5000, timeout=5, cancel_event=ev) == (False, "cancelled")


def test_pending_requests_drops_dead_pid(tmp_path, monkeypatch):
    import download_confirm as dc
    d = tmp_path / "confirm"
    d.mkdir()
    monkeypatch.setenv("DY_CONFIRM_DIR", str(d))
    p = d / "req-dead.json"
    p.write_text(json.dumps({"id": "dead", "pid": 999999, "bytes": 5000, "ts": time.time()}), encoding="utf-8")
    assert dc.pending_requests() == []
    assert not p.exists()


def test_declined_message_and_translations():
    import app_core as core
    import download_confirm as dc
    m = dc.declined_message(2 * 1024 ** 3, "denied")
    assert "用户取消下载" in m and "1 GB" in m
    en = core._event_text_en(m)
    assert "cancelled by user" in en.lower()
    m2 = dc.declined_message(2 * 1024 ** 3, "timeout")
    assert "等待用户确认超时" in m2
    assert "Timed out" in core._event_text_en(m2)
    m3 = "磁盘空间不足：还需要约 2.00 GB，可用 1.00 GB"
    assert "Not enough disk space" in core._event_text_en(m3)


def test_parse_ytdlp_total_marker_and_progress():
    import download_confirm as dc
    assert dc.parse_ytdlp_total("__DY_SIZE__:2147483648") == 2 * 1024 ** 3
    assert dc.parse_ytdlp_total("__DY_SIZE__:NA") == 0
    assert dc.parse_ytdlp_total("[download]  42.0% of  1.50GiB at  2.00MiB/s ETA 00:10") == int(1.5 * 1024 ** 3)
    assert dc.parse_ytdlp_total("[download]  10.0% of ~ 2.00GiB at 1.00MiB/s") == 2 * 1024 ** 3
    assert dc.parse_ytdlp_total("[download] Destination: foo.mp4") == 0


def test_info_total_bytes_sums_requested_formats():
    import browser_worker as bw
    info = {"requested_formats": [{"filesize": 700 * 1024 ** 2}, {"filesize_approx": 400 * 1024 ** 2}]}
    assert bw._info_total_bytes(info) == 1100 * 1024 ** 2
    assert bw._info_total_bytes({"filesize": 12345}) == 12345
    assert bw._info_total_bytes({"requested_formats": [{"filesize": 0}]}) == 0


def test_download_direct_has_no_fixed_4gb_cap():
    import browser_worker as bw
    sig = inspect.signature(bw._download_direct)
    assert sig.parameters["max_bytes"].default is None
    assert not hasattr(__import__("capture_addon"), "MAX_CAPTURE_FILE_BYTES")


class _FakeHeaders(dict):
    pass


class _FakeResp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = _FakeHeaders(headers or {})
        self._body = body
        self._pos = 0

    def read(self, n=-1):
        if n is None or n < 0:
            data = self._body[self._pos:]
        else:
            data = self._body[self._pos:self._pos + n]
        self._pos += len(data)
        return data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeOpener:
    def __init__(self, resp):
        self.resp = resp
        self.calls = 0

    def open(self, req, timeout=None):
        self.calls += 1
        return self.resp


def test_download_direct_prompts_and_denies_over_1gb(tmp_path, monkeypatch, out_dir):
    import browser_worker as bw
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "0")
    big = 5 * 1024 ** 3
    resp = _FakeResp(headers={"Content-Length": str(big), "Accept-Ranges": "none"})
    opener = _FakeOpener(resp)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: opener)
    dest = os.path.join(out_dir, "big.mp4")
    with pytest.raises(bw._DownloadFatal) as ei:
        bw._download_direct("https://cdn.example.com/big.mp4", dest, headers={"referer": "https://s.example/"})
    assert "用户取消下载" in str(ei.value)
    assert opener.calls == 1
    assert not os.path.exists(dest)
    assert not os.path.exists(dest + ".part")


def test_download_direct_disk_space_error_is_fatal(tmp_path, monkeypatch, out_dir):
    import browser_worker as bw
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "1")
    monkeypatch.setattr(bw._download_confirm, "disk_space_problem",
                        lambda p, remaining=0: "磁盘空间不足：还需要约 5.00 GB，可用 1.00 GB")
    resp = _FakeResp(headers={"Content-Length": str(5 * 1024 ** 3), "Accept-Ranges": "none"})
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: _FakeOpener(resp))
    dest = os.path.join(out_dir, "big_disk.mp4")
    with pytest.raises(bw._DownloadFatal) as ei:
        bw._download_direct("https://cdn.example.com/big.mp4", dest)
    assert "磁盘空间不足" in str(ei.value)
    assert not os.path.exists(dest + ".part")


def test_download_direct_allows_small_file_without_prompt(tmp_path, monkeypatch, out_dir):
    import browser_worker as bw
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000000")
    called = {"n": 0}
    monkeypatch.setattr(bw._download_confirm, "request_confirmation",
                        lambda *a, **k: called.__setitem__("n", called["n"] + 1) or (True, "allowed"))
    body = b"\x00" * 40000
    resp = _FakeResp(headers={"Content-Length": str(len(body)), "Accept-Ranges": "none"}, body=body)
    monkeypatch.setattr(bw.urllib.request, "build_opener", lambda *a, **k: _FakeOpener(resp))
    dest = os.path.join(out_dir, "small.bin")
    size = bw._download_direct("https://cdn.example.com/small.bin", dest)
    assert size == len(body)
    assert os.path.isfile(dest)
    assert called["n"] == 0


def test_douyin_stream_download_denies_over_1gb(tmp_path, monkeypatch):
    import douyin_share as ds
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "0")
    resp = _FakeResp(headers={"Content-Length": str(5 * 1024 ** 3)})
    monkeypatch.setattr(ds.urllib.request, "build_opener", lambda *a, **k: _FakeOpener(resp))
    part = str(tmp_path / "x.mp4.part")
    ok, err, total = ds._stream_download_url("https://v.example/x.mp4", part, 0, title="t", site="抖音")
    assert ok is False
    assert "用户取消下载" in err
    assert total == 5 * 1024 ** 3
    assert not os.path.exists(part)


def test_douyin_stream_download_allows_over_1gb_when_confirmed(tmp_path, monkeypatch):
    import douyin_share as ds
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "1")
    body = b"\x01" * 5000
    resp = _FakeResp(headers={"Content-Length": str(len(body))}, body=body)
    monkeypatch.setattr(ds.urllib.request, "build_opener", lambda *a, **k: _FakeOpener(resp))
    part = str(tmp_path / "x2.mp4.part")
    ok, err, total = ds._stream_download_url("https://v.example/x.mp4", part, 5000, title="t", site="抖音")
    assert ok is True and err == ""
    assert total == 5000
    with open(part, "rb") as f:
        assert f.read() == body


def test_capture_addon_declines_large_video_without_retry(tmp_path, monkeypatch):
    import capture_addon as ca
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    monkeypatch.setenv("DY_AUTO_CONFIRM_LARGE", "0")
    opened = {"n": 0}

    class _CM:
        @property
        def headers(self):
            return {"Content-Length": str(5 * 1024 ** 3)}

        def read(self, n):
            raise AssertionError("用户拒绝后不应读取视频流")

        def __enter__(self):
            opened["n"] += 1
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(ca, "_open", lambda *a, **k: _CM())
    aid = "7758521000011223344"
    aweme = {"aweme_id": aid, "desc": "超长4K测试", "h264": ["https://v.example/1.mp4", "https://v.example/2.mp4"]}
    ca._download_h264(aweme, 1000, "fid-test", "unit")
    assert opened["n"] == 1  # 只尝试一次，拒绝后不换地址重复弹窗/下载
    assert not os.path.exists(os.path.join(ca.OUT, ".%s.part" % aid))
    assert aid not in ca._saved
    log_path = getattr(ca, "AUTOLOG", "")
    text = ""
    if log_path and os.path.isfile(log_path):
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    assert "skip-large" in text


def test_link_text_en_translates_large_confirm_messages():
    import app_core as core
    m = "抖音原片下载失败：用户取消下载（文件约 2.00 GB，超过 1 GB）"
    en = core._link_text_en(m)
    assert "Douyin original download failed" in en
    assert "cancelled by user" in en.lower()
    w = core._link_text_en("检测到文件约 2.00 GB（超过 1 GB），等待确认是否继续下载…")
    assert "waiting for confirmation" in w
    assert "磁盘空间不足" not in core._link_text_en("磁盘空间不足：写入失败（磁盘已满）")


def test_humanize_error_disk_full():
    import browser_worker as bw
    assert "磁盘空间不足" in bw._humanize_error("ERROR: [Errno 28] No space left on device")


def test_maybe_confirm_ytdlp_marker_resets_for_each_item(monkeypatch):
    import browser_worker as bw
    monkeypatch.setenv("DY_LARGE_CONFIRM_BYTES", "1000")
    calls = []

    def fake_confirm(proc, size, **kw):
        calls.append(size)
        return True, "allowed"

    monkeypatch.setattr(bw._download_confirm, "maybe_pause_and_confirm", fake_confirm)
    state = {"checked": False}
    line = "__DY_SIZE__:5000"
    assert bw._maybe_confirm_ytdlp_line(object(), line, state) == (True, "")
    assert calls == [5000]
    assert bw._maybe_confirm_ytdlp_line(object(), line, state) == (True, "")
    assert calls == [5000, 5000]  # 新条目的 before_dl 标记会重新询问
    # 普通进度行同一任务只问一次
    assert bw._maybe_confirm_ytdlp_line(object(), "[download]  10.0% of 2.00GiB", state) == (True, "")
    assert len(calls) == 2


def test_app_core_ytdlp_args_include_size_marker(out_dir):
    import app_core as core
    args = core.build_ytdlp_args("https://example.com/v", {}, out_dir)
    assert "before_dl:__DY_SIZE__:%(filesize,filesize_approx)s" in args