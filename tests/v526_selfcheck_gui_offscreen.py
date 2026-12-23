# -*- coding: utf-8 -*-
"""v5.2.6 自检修复离屏 GUI 回归：
1) 「恢复默认设置」只改设置页字段，不再跨页修改首页客户端/网页视频开关或重启方式；
2) 保存网页选项/保存设置不会把首页未保存的默认值写入或造成显示与配置不一致；
3) 运行中重启失败并回滚旧服务时，磁盘配置与界面配置一起回滚，且重启前无隐式写盘。
"""
import os
import sys
import tempfile

ROOT = tempfile.mkdtemp(prefix="vcg_v526_selfcheck_")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = ROOT
os.environ["DY_CAPTURE_ROOT"] = os.path.join(ROOT, "capture")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(ROOT, "capture", "accounts.json")
os.environ["DY_SMOKE"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import douyin_helper as ui  # noqa: E402
import app_core as core  # noqa: E402

msgs = []
ui.QMessageBox.warning = staticmethod(lambda *a, **k: msgs.append(("warning", a)) or QMessageBox.Ok)
ui.QMessageBox.information = staticmethod(lambda *a, **k: msgs.append(("info", a)) or QMessageBox.Ok)
ui.QMessageBox.critical = staticmethod(lambda *a, **k: msgs.append(("critical", a)) or QMessageBox.Ok)

app = QApplication(sys.argv[:1])
win = ui.MainWindow(smoke=True)
win.resize(1240, 860)
win.show()
app.processEvents()


def make_exe(folder, name):
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, name)
    with open(p, "wb") as f:
        f.write(b"MZ")
    return p


work = os.path.join(ROOT, "work")
os.makedirs(work, exist_ok=True)
d_exe = make_exe(work, "douyin.exe")
b_exe = make_exe(work, "bilibili.exe")
save_dir = os.path.join(work, "save")
link_dir = os.path.join(work, "link")
os.makedirs(save_dir, exist_ok=True)
os.makedirs(link_dir, exist_ok=True)
default_save_dir = core.DEFAULT_CONFIG["save_dir"]

# ----------------------------------------------------------------------
# 1. reset_defaults 不跨栏改首页控件；保存网页选项后首页/配置/磁盘一致
# ----------------------------------------------------------------------
old = dict(win.cfg)
old.update({
    "douyin_exe": d_exe,
    "bili_exe": b_exe,
    "douyin_capture": False,
    "bili_capture": False,
    "browser_capture": True,
    "browser_edge": True,
    "browser_chrome": False,
    "browser_auto_reopen": False,
    "client_auto_reopen": False,
    "save_dir": save_dir,
    "link_dir": link_dir,
})
core.save_config(old)
win.cfg = dict(old)
win._load_browser_options_to_ui()
win._load_client_reopen_to_ui()
app.processEvents()
assert win.chk_douyin_capture.isChecked() is False
assert win.chk_bili_capture.isChecked() is False
assert win.chk_browser_capture.isChecked() is True
assert win.chk_browser_chrome.isChecked() is False
assert bool(win.cmb_client_reopen.currentData()) is False
assert bool(win.cmb_browser_reopen.currentData()) is False
assert not hasattr(win, "_reset_browser_defaults_pending")

win.edt_save_dir.setText("/tmp/not-a-default")
win.reset_defaults()
app.processEvents()
# 首页两张卡片的开关与重启方式全部保持原值，不被 recolor default 篡改
assert win.chk_douyin_capture.isChecked() is False
assert win.chk_bili_capture.isChecked() is False
assert win.chk_browser_capture.isChecked() is True
assert win.chk_browser_chrome.isChecked() is False
assert bool(win.cmb_client_reopen.currentData()) is False
assert bool(win.cmb_browser_reopen.currentData()) is False
# 设置页字段确实恢复默认
assert win.edt_save_dir.text() == default_save_dir
assert win.edt_douyin_exe.text() == ""

win.save_browser_options()
app.processEvents()
disk = core.load_config()
assert disk["douyin_capture"] is False and disk["bili_capture"] is False
assert disk["browser_capture"] is True and disk["browser_edge"] is True and disk["browser_chrome"] is False
assert disk["browser_auto_reopen"] is False and disk["client_auto_reopen"] is False
assert win.cfg["douyin_capture"] is False and win.chk_douyin_capture.isChecked() is False
assert win.cfg["bili_capture"] is False and win.chk_bili_capture.isChecked() is False

# 再点保存设置（仅恢复正常临时目录等设置字段）：不能把首页开关写回默认值，也不能改掉刚才保存的网页选项
win.edt_save_dir.setText(save_dir)
win.edt_link_dir.setText(link_dir)
win.save_settings()
app.processEvents()
disk = core.load_config()
assert disk["douyin_capture"] is False and disk["bili_capture"] is False
assert disk["browser_capture"] is True and disk["browser_edge"] is True and disk["browser_chrome"] is False
assert disk["browser_auto_reopen"] is False and disk["client_auto_reopen"] is False

# ----------------------------------------------------------------------
# 2. 运行中重启失败并回滚旧服务：磁盘与界面一起回到旧配置，不残留新配置
# ----------------------------------------------------------------------
old_cfg = dict(core.load_config())
new_cfg = dict(old_cfg)
new_cfg["port"] = int(old_cfg.get("port", 8080)) + 1
new_cfg["save_dir"] = os.path.join(work, "never-applied")
core.save_config(new_cfg)
win.cfg = dict(new_cfg)
win.edt_save_dir.setText(str(new_cfg["save_dir"]))

orig_restart = core.restart_capture_for_settings


def fake_rollback(old, new, log=None, with_outcome=False):
    assert old["port"] == old_cfg["port"] and new["port"] == new_cfg["port"]
    if with_outcome:
        return False, "新设置启动失败；已自动恢复原设置继续运行", "rolled_back"
    return False, "新设置启动失败；已自动恢复原设置继续运行"


try:
    core.restart_capture_for_settings = fake_rollback
    logs = []
    ok, msg = win._restart_capture_job(old_cfg, new_cfg, logs.append)
    assert ok is False
    assert core.load_config()["port"] == old_cfg["port"], "disk config must be rolled back with the old service"
    assert win._pending_cfg_rollback is not None and win._pending_cfg_rollback["port"] == old_cfg["port"]
finally:
    core.restart_capture_for_settings = orig_restart

# 模拟 busy_done 回到主线程：应重建界面并恢复旧配置字段/开关
win.busy = True
win.busy_text = "正在应用新设置…"
msgs.clear()
win.on_ui_event("busy_done", (False, "新设置启动失败；已自动恢复原设置继续运行"))
app.processEvents()
assert win.cfg["port"] == old_cfg["port"]
assert win.cfg["save_dir"] == old_cfg["save_dir"]
assert win.edt_save_dir.text() == old_cfg["save_dir"]
assert win._pending_cfg_rollback is None
assert win.chk_douyin_capture.isChecked() is False
assert win.chk_bili_capture.isChecked() is False
assert win.chk_browser_capture.isChecked() is True
assert win.chk_browser_chrome.isChecked() is False
assert "✖" in win.lbl_msg.text()
assert any(k == "critical" for k, _a in msgs)

# 最后清理定时器和窗口
for t in ("timer_status", "timer_clip", "timer_auto"):
    try:
        getattr(win, t).stop()
    except Exception:
        pass
win.hide()
win.deleteLater()
app.processEvents()
print("GUI_V526_SELFCHECK_OK reset_non_cross=ok save_web_consistent=ok rollback_disk_ui=ok")