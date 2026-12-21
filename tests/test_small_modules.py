# -*- coding: utf-8 -*-
import os
import sys

import worker_guard as wg
import worker_download as wd


def test_worker_guard_detect_browser_path_prefers_existing_env(tmp_path, monkeypatch):
    fake = tmp_path / "msedge.exe"
    fake.write_bytes(b"MZ")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    if os.name == "nt":
        assert wg._detect_browser_path(str(fake), "edge") == str(fake)
    else:
        assert os.path.isfile(str(fake))
    # Nonexistent explicit exe falls back to installed-location probing (returns "" here)
    assert wg._detect_browser_path(str(tmp_path / "nope.exe"), "chrome") in ("", str(tmp_path / "nope.exe"))


def test_worker_guard_detect_browser_path_common_location(tmp_path, monkeypatch):
    pf = tmp_path / "Program Files"
    edge = pf / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.write_bytes(b"MZ")
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert wg._detect_browser_path("", "edge") == str(edge)
    assert wg._detect_browser_path("", "chrome") == ""


def test_worker_download_protocol_success(monkeypatch, capsys, tmp_path):
    calls = []
    def fake_dl(url, out_dir, on_line=None, on_progress=None, cancel_event=None):
        calls.append((url, out_dir))
        on_line("line1\nline2")
        on_progress(50.0)
        on_progress(100.0)
        return True, True, "下载完成", str(tmp_path / "out.mp4")
    monkeypatch.setattr(wd.ds, "download_douyin_share", fake_dl)
    monkeypatch.setattr(sys, "argv", ["worker_download.py", "--url", "https://v.douyin.com/x/",
                                      "--out-dir", str(tmp_path)])
    rc = wd.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "LOG:line1 line2\n" in out
    assert "PROGRESS:50.00\n" in out
    assert "PROGRESS:100.00\n" in out
    assert ("FILE:" + str(tmp_path / "out.mp4") + "\n") in out
    assert calls == [("https://v.douyin.com/x/", str(tmp_path))]


def test_worker_download_protocol_not_handled_and_error(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(wd.ds, "download_douyin_share",
                        lambda *a, **k: (False, False, "no", ""))
    monkeypatch.setattr(sys, "argv", ["worker_download.py", "--url", "https://x/", "--out-dir", str(tmp_path)])
    assert wd.main() == 3
    assert "NOT_HANDLED:" in capsys.readouterr().out

    monkeypatch.setattr(wd.ds, "download_douyin_share",
                        lambda *a, **k: (True, False, "下载失败", ""))
    assert wd.main() == 1
    assert "ERROR:下载失败" in capsys.readouterr().out

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(wd.ds, "download_douyin_share", boom)
    assert wd.main() == 2
    assert "ERROR:RuntimeError: boom" in capsys.readouterr().out