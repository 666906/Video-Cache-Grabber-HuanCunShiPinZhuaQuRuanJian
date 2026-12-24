# -*- coding: utf-8 -*-
"""独立卸载程序回归测试：证书精确清理、路径安全、数据保留/删除、进程与恢复联网。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import sys

import pytest

import uninstall_core as uc
import uninstaller


def _thumb(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest().upper()


def _make_app_dir(tmp_path, marker="exe", name="app"):
    app = tmp_path / name
    app.mkdir()
    if marker == "exe":
        (app / "缓存视频抓取软件.exe").write_bytes(b"MZ-fake")
    elif marker == "engine":
        e = app / "runtime" / "engine"
        e.mkdir(parents=True)
        (e / "app_core.py").write_text("# fake", encoding="utf-8")
    return app


def _make_data_dir(tmp_path, raw=b"test-cert-der-1", name="DouyinVideoHelper"):
    data = tmp_path / name
    mitm = data / "mitmproxy"
    mitm.mkdir(parents=True)
    (mitm / "mitmproxy-ca-cert.cer").write_bytes(raw)
    (data / "config.json").write_text('{"language":"zh"}', encoding="utf-8")
    return data


class _FakeCertStore:
    def __init__(self, mapping=None):
        self.installed = {"user": set(), "machine": set()}
        for store, thumbs in (mapping or {}).items():
            for t in thumbs:
                self.installed[store].add(t.upper())
        self.deleted = []
        self.fail_delete = None

    def is_installed(self, store, thumb):
        return uc._valid_thumb(thumb) in self.installed.get(store, set())

    def delete(self, store, thumb):
        t = uc._valid_thumb(thumb)
        if self.fail_delete:
            return False, self.fail_delete
        if t in self.installed.get(store, set()):
            self.installed[store].discard(t)
            self.deleted.append((store, t))
            return True, "crypt32"
        return False, "absent"

    def any_installed(self, thumb):
        t = uc._valid_thumb(thumb)
        return any(t in s for s in self.installed.values())


def _patch_store(monkeypatch, store):
    monkeypatch.setattr(uc, "_cert_reg_installed", store.is_installed)
    monkeypatch.setattr(uc, "_delete_cert_in_store", store.delete)
    monkeypatch.setattr(uc, "is_cert_installed_anywhere", store.any_installed)


# ======================================================================
# 路径校验
# ======================================================================
def test_is_app_dir_accepts_portable_layout_markers(tmp_path):
    assert uc.is_app_dir(str(_make_app_dir(tmp_path, marker="exe", name="a")))
    assert uc.is_app_dir(str(_make_app_dir(tmp_path, marker="engine", name="b")))
    other = tmp_path / "other"
    other.mkdir()
    (other / "README.txt").write_text("x", encoding="utf-8")
    assert not uc.is_app_dir(str(other))
    assert not uc.is_app_dir(str(tmp_path))  # 只有子目录有标记，不把父目录当软件目录
    assert not uc.is_app_dir("")


def test_is_safe_data_dir_only_default_or_explicit_custom(tmp_path, monkeypatch):
    monkeypatch.delenv("DY_DATA_DIR", raising=False)
    monkeypatch.setattr(uc, "local_appdata", lambda env=None: str(tmp_path))
    # H1：仅同名/空目录不再放行，默认根同样必须存在强数据标记
    empty_default = tmp_path / "DouyinVideoHelper"
    empty_default.mkdir()
    assert not uc.is_safe_data_dir(str(empty_default))
    default = _make_data_dir(tmp_path)
    assert uc.is_safe_data_dir(str(default))
    assert uc.is_safe_data_dir(str(default), allow_custom=False)  # 默认根且有强标记始终允许
    custom = tmp_path / "custom-data"
    custom.mkdir()
    assert not uc.is_safe_data_dir(str(custom))
    assert not uc.is_safe_data_dir(str(custom), allow_custom=True)  # 无标记，显式确认也不允许
    (custom / "config.json").write_text('{"save_dir":"/tmp/v"}', encoding="utf-8")
    assert uc.is_safe_data_dir(str(custom), allow_custom=True)
    assert not uc.is_safe_data_dir(str(custom), allow_custom=False)
    monkeypatch.setenv("DY_DATA_DIR", str(custom))
    assert uc.is_safe_data_dir(str(custom))  # DY_DATA_DIR 精确指向 + 强标记
    # 仅 basename 相同但不在默认根、也非显式确认的自定义根：拒绝
    other_root = tmp_path / "elsewhere" / "DouyinVideoHelper"
    other_root.mkdir(parents=True)
    (other_root / "mitmproxy").mkdir()
    (other_root / "mitmproxy" / "mitmproxy-ca-cert.cer").write_bytes(b"der")
    monkeypatch.delenv("DY_DATA_DIR", raising=False)
    assert not uc.is_safe_data_dir(str(other_root))
    assert not uc.is_safe_data_dir(str(tmp_path))
    assert not uc.is_safe_data_dir("/")


def test_is_path_under_and_remove_directory_handles_readonly(tmp_path):
    root = tmp_path / "app"
    nested = root / "sub"
    nested.mkdir(parents=True)
    f = nested / "a.txt"
    f.write_text("x", encoding="utf-8")
    assert uc.is_path_under(str(f), str(root))
    assert not uc.is_path_under(str(tmp_path / "app2"), str(root))
    if os.name != "nt":
        os.chmod(f, stat.S_IRUSR)
    ok, err = uc.remove_directory(str(root), retries=2, delay=0.01)
    assert ok, err
    assert not root.exists()
    assert uc.remove_directory(str(root))[0]


def test_remove_directory_refuses_root_and_short_paths():
    assert not uc.remove_directory("/")[0]
    assert not uc.remove_directory("")[0]
    assert not uc.remove_directory(str(__import__("pathlib").Path.home().anchor))[0]


# ======================================================================
# 证书指纹与历史证书筛选
# ======================================================================
def test_cert_thumbprint_supports_der_and_pem(tmp_path):
    der = b"\x30\x82fake-cert-der-bytes"
    cer = tmp_path / "a.cer"
    pem = tmp_path / "a.pem"
    cer.write_bytes(der)
    pem.write_text(
        "-----BEGIN CERTIFICATE-----\n" + base64.b64encode(der).decode("ascii") + "\n-----END CERTIFICATE-----\n",
        encoding="ascii",
    )
    assert uc.cert_thumbprint(str(cer)) == _thumb(der)
    assert uc.cert_thumbprint(str(pem)) == _thumb(der)


def test_cert_thumbprint_rejects_bad_pem(tmp_path):
    bad = tmp_path / "bad.pem"
    bad.write_text("-----BEGIN CERTIFICATE-----\n\n-----END CERTIFICATE-----\n", encoding="ascii")
    with pytest.raises(Exception):
        uc.cert_thumbprint(str(bad))


def test_read_current_thumbprint_skips_broken_cer_and_reads_pem(tmp_path):
    data = tmp_path / "DouyinVideoHelper"
    mitm = data / "mitmproxy"
    mitm.mkdir(parents=True)
    (mitm / "mitmproxy-ca-cert.cer").write_bytes(b"")
    der = b"pem-fallback-der"
    (mitm / "mitmproxy-ca-cert.pem").write_text(
        "-----BEGIN CERTIFICATE-----\n" + base64.b64encode(der).decode("ascii") + "\n-----END CERTIFICATE-----\n",
        encoding="ascii",
    )
    assert uc.read_current_thumbprint(str(data)) == _thumb(der)
    assert uc.read_current_thumbprint(str(tmp_path / "missing")) == ""


def test_find_legacy_mitmproxy_certs_excludes_current_and_other_cas():
    t_cur = "A" * 40
    t_old1 = "B" * 40
    t_old2 = "C" * 40
    t_other = "D" * 40

    def enumerator(store):
        if store == "user":
            return [
                {"thumbprint": t_cur, "subject": "mitmproxy", "issuer": "mitmproxy"},
                {"thumbprint": t_old1, "subject": "mitmproxy", "issuer": "mitmproxy"},
                {"thumbprint": t_other, "subject": "My Other CA", "issuer": "My Other CA"},
            ]
        return [{"thumbprint": t_old2, "subject": "O=mitmproxy, CN=mitmproxy",
                 "issuer": "O=mitmproxy, CN=mitmproxy"}]

    out = uc.find_legacy_mitmproxy_certs(exclude=[t_cur], enumerator=enumerator)
    thumbs = {x["thumbprint"] for x in out}
    assert thumbs == {t_old1, t_old2}
    assert {x["store"] for x in out} == {"user", "machine"}
    # 不传 enumerator 时在非 Windows 也应安全返回列表
    assert isinstance(uc.find_legacy_mitmproxy_certs(), list)


def test_detect_legacy_certificates_uses_current_thumbprint_exclusion(tmp_path):
    data = _make_data_dir(tmp_path)
    cur = uc.read_current_thumbprint(str(data))
    old = "E" * 40

    def enumerator(store):
        if store != "user":
            return []
        return [
            {"thumbprint": cur, "subject": "mitmproxy", "issuer": "mitmproxy"},
            {"thumbprint": old, "subject": "mitmproxy", "issuer": "mitmproxy"},
        ]

    got_cur, legacy = uc.detect_legacy_certificates(str(data), enumerator=enumerator)
    assert got_cur == cur
    assert [x["thumbprint"] for x in legacy] == [old]


def test_remove_certificates_removes_user_and_machine_exact_only(monkeypatch):
    t1, t2 = "1" * 40, "2" * 40
    store = _FakeCertStore({"user": [t1], "machine": [t1, t2]})
    _patch_store(monkeypatch, store)
    rm = uc.remove_certificates([t1.lower(), t1, t2, "bad", "", t2])
    assert {x["thumbprint"] for x in rm["removed"]} == {t1, t2}
    assert any(x["store"] == "machine" and x["thumbprint"] == t1 for x in rm["removed"])
    assert rm["failed"] == []
    assert uc.remove_certificates([t1, t2], dry_run=True)["removed"] == []


def test_remove_certificates_reports_failures(monkeypatch):
    t1 = "3" * 40
    store = _FakeCertStore({"user": [t1]})
    store.fail_delete = "access denied"
    _patch_store(monkeypatch, store)
    rm = uc.remove_certificates([t1])
    assert rm["removed"] == []
    assert rm["failed"] and rm["failed"][0]["error"] == "access denied"
    assert store.is_installed("user", t1)


def test_remove_certificates_absent_when_not_installed(monkeypatch):
    store = _FakeCertStore()
    _patch_store(monkeypatch, store)
    rm = uc.remove_certificates(["4" * 40])
    assert rm["removed"] == [] and rm["failed"] == []
    assert rm["absent"]


# ======================================================================
# 恢复联网辅助脚本
# ======================================================================
def test_parse_restore_output_takes_last_json_line():
    out = "warn line\n{\"ok\": true, \"msg\": \"stopped\"}\nnot json\n{\"ok\": false, \"msg\": \"oops\"}\n"
    ok, msg = uc.parse_restore_output(out)
    assert ok is False and msg == "oops"
    assert uc.parse_restore_output("{\"ok\": true, \"msg\": \"fine\"}") == (True, "fine")
    assert uc.parse_restore_output("nothing")[0] is False


def test_restore_network_via_engine_invokes_fake_engine(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    engine = tmp_path / "engine"
    engine.mkdir()
    marker = tmp_path / "restore_marker.txt"
    (engine / "app_core.py").write_text(
        "import json, os, pathlib\n"
        "def begin_shutdown(): pass\n"
        "def load_config(): return {'port': 8080}\n"
        "def stop_capture(cfg):\n"
        "    pathlib.Path(os.environ['VCG_TEST_MARK']).write_text('stopped', encoding='utf-8')\n"
        "    return True, 'restore ok'\n"
        "def cleanup_tracked_processes(kinds=None): pass\n"
        "def cleanup_background_processes(cfg): pass\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("VCG_TEST_MARK", str(marker))
    monkeypatch.setattr(uc, "_find_engine", lambda app_dir: (sys.executable, str(engine)))
    res = uc.restore_network_via_engine(str(app), str(tmp_path / "data"), timeout=10)
    assert res["ok"] is True
    assert res["skipped"] is False
    assert "restore ok" in res["message"]
    assert marker.read_text(encoding="utf-8") == "stopped"


def test_restore_network_skips_when_runtime_missing(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    monkeypatch.setattr(uc, "_find_engine", lambda app_dir: ("", ""))
    res = uc.restore_network_via_engine(str(app), str(tmp_path / "data"))
    assert res["ok"] is None and res["skipped"] is True


# ======================================================================
# perform_uninstall 主流程
# ======================================================================
def _patch_uninstall_env(monkeypatch, store=None, legacy=None):
    store = store or _FakeCertStore()
    _patch_store(monkeypatch, store)
    monkeypatch.setattr(uc, "find_processes_under", lambda root: [])
    monkeypatch.setattr(uc, "terminate_app_processes", lambda root, **k: ([], []))
    monkeypatch.setattr(uc, "restore_network_via_engine",
                        lambda *a, **k: {"ok": None, "skipped": True, "message": "skip"})
    monkeypatch.setattr(uc, "find_legacy_mitmproxy_certs",
                        lambda exclude=(), enumerator=None: list(legacy or []))
    monkeypatch.setattr(uc, "wait_pid_exit", lambda pid, timeout=8.0: True)
    return store


def test_perform_uninstall_removes_cert_and_app_keeps_data_and_videos(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"current-cert")
    cur = _thumb(b"current-cert")
    store = _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    videos = tmp_path / "saved_videos"
    videos.mkdir()
    video = videos / "keep.mp4"
    video.write_bytes(b"video-data")

    result = uc.perform_uninstall(str(app), str(data), delete_data=False, cleanup_legacy=False)
    assert result["ok"] is True, result["errors"]
    assert result["current_thumbprint"] == cur
    assert [x["thumbprint"] for x in result["removed_thumbprints"]] == [cur]
    assert not app.exists()
    assert data.exists() and (data / "mitmproxy" / "mitmproxy-ca-cert.cer").exists()
    assert not store.is_installed("user", cur)
    assert video.read_bytes() == b"video-data"


def test_perform_uninstall_delete_data_true_removes_data_dir(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"current-cert-2")
    cur = _thumb(b"current-cert-2")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    monkeypatch.setenv("DY_DATA_DIR", str(data))
    result = uc.perform_uninstall(str(app), str(data), delete_data=True)
    assert result["ok"] is True, result["errors"]
    assert result["data_dir_removed"] is True
    assert not app.exists() and not data.exists()


def test_perform_uninstall_refuses_unrelated_target(tmp_path, monkeypatch):
    target = tmp_path / "random"
    target.mkdir()
    (target / "notes.txt").write_text("do not delete", encoding="utf-8")
    _patch_uninstall_env(monkeypatch)
    result = uc.perform_uninstall(str(target), str(tmp_path / "DouyinVideoHelper"))
    assert result["ok"] is False
    assert any("不像本软件目录" in e for e in result["errors"])
    assert target.exists() and (target / "notes.txt").exists()


def test_perform_uninstall_cleans_legacy_only_when_requested(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-cert")
    cur = _thumb(b"cur-cert")
    old1, old2 = "A1" * 20, "B2" * 20
    legacy = [
        {"thumbprint": old1, "store": "user", "subject": "mitmproxy", "issuer": "mitmproxy"},
        {"thumbprint": old2, "store": "user", "subject": "mitmproxy", "issuer": "mitmproxy"},
    ]
    store = _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur, old1, old2]}), legacy=legacy)
    result = uc.perform_uninstall(str(app), str(data), delete_data=False, cleanup_legacy=True)
    assert result["ok"] is True, result["errors"]
    assert {x["thumbprint"] for x in result["legacy_detected"]} == {old1, old2}
    assert {x["thumbprint"] for x in result["removed_thumbprints"]} == {cur, old1, old2}
    assert not any(store.is_installed("user", t) for t in (cur, old1, old2))


def test_perform_uninstall_keeps_legacy_when_not_requested(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-cert-3")
    cur = _thumb(b"cur-cert-3")
    old = "C3" * 20
    store = _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur, old]}),
                                 legacy=[{"thumbprint": old, "store": "user", "subject": "mitmproxy",
                                          "issuer": "mitmproxy"}])
    result = uc.perform_uninstall(str(app), str(data), delete_data=False, cleanup_legacy=False)
    assert result["ok"] is True, result["errors"]
    assert [x["thumbprint"] for x in result["removed_thumbprints"]] == [cur]
    assert store.is_installed("user", old)


def test_perform_uninstall_cert_delete_failure_aborts_and_keeps_app_and_data(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-fail")
    cur = _thumb(b"cur-fail")
    store = _FakeCertStore({"user": [cur]})
    store.fail_delete = "access denied"
    _patch_uninstall_env(monkeypatch, store)
    monkeypatch.setenv("DY_DATA_DIR", str(data))
    result = uc.perform_uninstall(str(app), str(data), delete_data=True)
    assert result["ok"] is False
    assert result["aborted_for_cert"] is True
    assert result["cert_failures"] and result["cert_failures"][0]["thumbprint"] == cur
    assert any("证书移除失败" in e for e in result["errors"])
    assert any("已中止删除软件目录与数据目录" in e and "以管理员身份运行" in e for e in result["errors"])
    # H2：证书仍有残留时不得删除软件目录、数据目录或证书文件
    assert app.exists() and (app / "缓存视频抓取软件.exe").exists()
    assert data.exists() and (data / "mitmproxy" / "mitmproxy-ca-cert.cer").exists()
    assert result["app_dir_removed"] is False and result["data_dir_removed"] is False
    assert store.is_installed("user", cur)


def test_perform_uninstall_cert_not_generated_is_ok_with_warning(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = tmp_path / "DouyinVideoHelper"
    data.mkdir()
    _patch_uninstall_env(monkeypatch)
    result = uc.perform_uninstall(str(app), str(data))
    assert result["ok"] is True, result["errors"]
    assert result["current_thumbprint"] == ""
    assert any("未找到本软件证书文件" in w for w in result["warnings"])
    assert not app.exists()


def test_perform_uninstall_corrupt_cert_file_warns(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"")
    _patch_uninstall_env(monkeypatch)
    result = uc.perform_uninstall(str(app), str(data))
    assert result["ok"] is True, result["errors"]
    assert any("无法解析" in w for w in result["warnings"])


def test_perform_uninstall_unsafe_custom_data_dir_not_deleted(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    custom = tmp_path / "my_other_data"
    (custom / "mitmproxy").mkdir(parents=True)
    (custom / "mitmproxy" / "mitmproxy-ca-cert.cer").write_bytes(b"cur-custom")
    (custom / "keep.txt").write_text("keep", encoding="utf-8")
    cur = _thumb(b"cur-custom")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    monkeypatch.delenv("DY_DATA_DIR", raising=False)
    result = uc.perform_uninstall(str(app), str(custom), delete_data=True)
    assert result["ok"] is False
    assert any("数据目录不在允许清理的范围" in e for e in result["errors"])
    assert custom.exists() and (custom / "keep.txt").exists()
    # 不安全请求在动手前整体中止：证书/软件/数据均原样保留，便于用户修正参数后重试
    assert app.exists()


def test_perform_uninstall_remaining_process_is_error(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path)
    _patch_uninstall_env(monkeypatch)
    monkeypatch.setattr(uc, "terminate_app_processes", lambda root, **k: ([1234], [1234]))
    # 无证书文件避免证书无关错误干扰
    (data / "mitmproxy" / "mitmproxy-ca-cert.cer").unlink()
    result = uc.perform_uninstall(str(app), str(data))
    assert result["ok"] is False
    assert result["processes_remaining"] == [1234]
    assert any("未退出" in e for e in result["errors"])


def test_perform_uninstall_keeps_data_dir_when_saved_videos_inside(tmp_path, monkeypatch):
    """P1-01：保存目录与数据目录存在包含关系时，任何删除前就中止卸载并保留全部文件。"""
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-videos-inside")
    cur = _thumb(b"cur-videos-inside")
    store = _FakeCertStore({"user": [cur]})
    _patch_uninstall_env(monkeypatch, store)
    videos = data / "videos"
    videos.mkdir()
    keep = videos / "keep.mp4"
    keep.write_bytes(b"precious")
    (data / "config.json").write_text(
        json.dumps({"language": "zh", "save_dir": str(videos)}, ensure_ascii=False), encoding="utf-8")
    result = uc.perform_uninstall(str(app), str(data), delete_data=True)
    assert result["ok"] is False
    assert any("包含关系" in e for e in result["errors"])
    assert result["app_dir_removed"] is False
    assert result["data_dir_removed"] is False
    assert app.exists() and data.exists() and keep.read_bytes() == b"precious"
    assert (data / "mitmproxy" / "mitmproxy-ca-cert.cer").exists()
    assert store.deleted == []


def test_perform_uninstall_process_stop_and_network_restore_reported(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-proc")
    cur = _thumb(b"cur-proc")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    monkeypatch.setattr(uc, "find_processes_under", lambda root: [(4321, os.path.join(str(root), "缓存视频抓取软件.exe"))])
    monkeypatch.setattr(uc, "restore_network_via_engine",
                        lambda *a, **k: {"ok": True, "skipped": False, "message": "restored"})
    monkeypatch.setattr(uc, "terminate_app_processes", lambda root, **k: ([4321], []))
    result = uc.perform_uninstall(str(app), str(data))
    assert result["ok"] is True, result["errors"]
    assert result["processes_stopped"] == [4321]
    assert result["network_restore"]["ok"] is True


def test_perform_uninstall_parent_pid_waited(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-pid")
    cur = _thumb(b"cur-pid")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    called = []
    monkeypatch.setattr(uc, "wait_pid_exit", lambda pid, timeout=8.0: called.append((pid, timeout)) or True)
    result = uc.perform_uninstall(str(app), str(data), parent_pid=99999)
    assert result["ok"] is True
    assert called and called[0][0] == 99999


# ======================================================================
# uninstaller 入口与文案
# ======================================================================
def test_parse_args_and_detect_language(tmp_path):
    opts = uninstaller._parse_args([
        "--apply", "--silent", "--delete-data", "--cleanup-legacy-certs",
        "--target", "C:\\app", "--data-dir", "D:\\data", "--temp-dir", "T",
        "--wait-pid", "123", "--result-file", "r.json",
    ])
    assert opts["apply"] and opts["silent"] and opts["delete_data"] and opts["cleanup_legacy_certs"]
    assert opts["target"] == "C:\\app" and opts["data_dir"] == "D:\\data"
    assert opts["wait_pid"] == 123 and opts["result_file"] == "r.json"
    bad = uninstaller._parse_args(["--wait-pid", "notint", "--target"])
    assert bad["wait_pid"] == 0

    en = tmp_path / "en"
    en.mkdir()
    (en / "config.json").write_text('{"language": "en"}', encoding="utf-8")
    zh = tmp_path / "zh"
    zh.mkdir()
    (zh / "config.json").write_text('{"language": "zh"}', encoding="utf-8")
    assert uninstaller._detect_lang(str(en)) == "en"
    assert uninstaller._detect_lang(str(zh)) == "zh"


def test_build_result_text_chinese_and_english():
    result = {
        "ok": True,
        "current_thumbprint": "A" * 40,
        "removed_thumbprints": [{"thumbprint": "A" * 40, "store": "user"}, {"thumbprint": "B" * 40, "store": "user"}],
        "processes_before": [{"pid": 1, "path": "x"}],
        "processes_stopped": [1],
        "network_restore": {"ok": True, "skipped": False},
        "app_dir_removed": True,
        "delete_data": False,
        "errors": [],
        "cert_failures": [],
    }
    zh = uninstaller._build_result_text(result, "zh")
    assert "卸载完成" in zh and "2 个" in zh and "历史遗留 1 个" in zh
    assert "保留配置" in zh and "未被删除" in zh and "恢复普通联网" in zh
    en = uninstaller._build_result_text(result, "en")
    assert "Uninstall complete" in en and "2 trusted root" in en and "1 legacy" in en
    assert "Restored normal networking" in en and "NOT deleted" in en

    no_cert = dict(result, removed_thumbprints=[], processes_before=[], processes_stopped=[])
    assert "未发现需要移除的证书" in uninstaller._build_result_text(no_cert, "zh")
    assert "No certificate needed removal" in uninstaller._build_result_text(no_cert, "en")

    fail = dict(result, ok=False, errors=["e1", "e2", "e3", "e4"], delete_data=True, data_dir_removed=False)
    zhf = uninstaller._build_result_text(fail, "zh")
    assert "存在以下问题" in zhf and "其余 1 项" in zhf

    warn = dict(result, warnings=["w1", "w2"])
    assert "提示：" in uninstaller._build_result_text(warn, "zh")
    assert "Notes:" in uninstaller._build_result_text(warn, "en")


def test_launcher_invalid_target_silent_returns_1(tmp_path):
    res_file = tmp_path / "invalid.json"
    rc = uninstaller.main(["--silent", "--target", str(tmp_path), "--data-dir", str(tmp_path),
                           "--result-file", str(res_file)])
    assert rc == 1
    obj = json.loads(res_file.read_text(encoding="utf-8"))
    assert obj["ok"] is False and obj["errors"]


def test_apply_mode_custom_data_dir_requires_env_confirmation(tmp_path, monkeypatch):
    # H1：仅 --data-dir 不自动授予任意自定义目录删除权；无 DY_DATA_DIR 确认必须在动手前中止
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-custom-cli", name="custom_data")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [_thumb(b"cur-custom-cli")]}))
    monkeypatch.delenv("DY_DATA_DIR", raising=False)
    res_file = tmp_path / "result.json"
    rc = uninstaller.main([
        "--apply", "--silent", "--target", str(app), "--data-dir", str(data),
        "--delete-data", "--result-file", str(res_file),
    ])
    assert rc == 1
    obj = json.loads(res_file.read_text(encoding="utf-8"))
    assert obj["ok"] is False and obj["aborted_for_cert"] is False
    assert any("不在允许清理的范围" in e for e in obj["errors"])
    assert app.exists() and data.exists()


def test_apply_mode_env_confirmed_custom_data_dir_can_delete(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-custom-cli", name="custom_data")
    cur = _thumb(b"cur-custom-cli")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    monkeypatch.setenv("DY_DATA_DIR", str(data))
    rc = uninstaller.main([
        "--apply", "--silent", "--target", str(app), "--data-dir", str(data), "--delete-data",
    ])
    assert rc == 0
    assert not app.exists() and not data.exists()


def test_apply_mode_silent_writes_result_file_and_cleans_temp(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-result")
    cur = _thumb(b"cur-result")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    monkeypatch.setattr(uc, "local_appdata", lambda env=None: str(tmp_path))
    res_file = tmp_path / "result.json"
    rc = uninstaller.main([
        "--apply", "--silent", "--target", str(app), "--data-dir", str(data),
        "--result-file", str(res_file),
    ])
    assert rc == 0
    obj = json.loads(res_file.read_text(encoding="utf-8"))
    assert obj["ok"] is True and obj["current_thumbprint"] == cur
    assert not app.exists() and data.exists()


def test_launcher_silent_direct_apply_removes_fake_app(tmp_path, monkeypatch):
    app = _make_app_dir(tmp_path)
    data = _make_data_dir(tmp_path, raw=b"cur-launch")
    cur = _thumb(b"cur-launch")
    _patch_uninstall_env(monkeypatch, _FakeCertStore({"user": [cur]}))
    monkeypatch.setattr(uc, "local_appdata", lambda env=None: str(tmp_path))
    # 未打包脚本且目标在外部：直接走 _apply_mode
    rc = uninstaller.main(["--silent", "--target", str(app), "--data-dir", str(data)])
    assert rc == 0
    assert not app.exists() and data.exists()


def test_schedule_self_cleanup_only_for_safe_temp_dirs(tmp_path):
    assert uc.schedule_self_cleanup("") is False
    assert uc.schedule_self_cleanup(str(tmp_path)) is False  # 非 vcg_uninstall_ 前缀
    if os.name != "nt":
        assert uc.schedule_self_cleanup(str(tmp_path / "vcg_uninstall_x")) is False


@pytest.mark.skipif(os.name != "nt", reason="Windows 证书存储 API")
def test_windows_enum_root_certificates_readonly():
    certs = uc.enum_root_certificates("user")
    assert isinstance(certs, list)
    for c in certs[:20]:
        assert set(c) == {"thumbprint", "subject", "issuer"}
        assert len(c["thumbprint"]) == 40
        assert c["thumbprint"] == c["thumbprint"].upper()
        int(c["thumbprint"], 16)


@pytest.mark.skipif(os.name != "nt", reason="Windows 工具函数")
def test_windows_path_safety_and_temp_cleanup(tmp_path):
    app = _make_app_dir(tmp_path)
    assert uc.is_app_dir(str(app))
    temp_dir = tmp_path / "vcg_uninstall_dummy"
    temp_dir.mkdir()
    (temp_dir / "x.txt").write_text("x", encoding="utf-8")
    assert uc.schedule_self_cleanup("") is False
    ok, err = uc.cleanup_temp_dir(str(temp_dir))
    assert ok, err
    assert not temp_dir.exists()