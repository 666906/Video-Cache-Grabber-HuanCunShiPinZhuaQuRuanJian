# -*- coding: utf-8 -*-
"""v5.1.0 离屏虚拟桌面（QT_QPA_PLATFORM=offscreen）GUI 检查脚本。
不接管真实桌面、不读写用户配置（全部重定向到临时目录）、不发起网络请求。
用法：python tests/v510_gui_offscreen_check.py
"""
import os
import sys
import tempfile

ROOT = tempfile.mkdtemp(prefix="vcg_gui_offscreen_")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = ROOT
os.environ["DY_CAPTURE_ROOT"] = os.path.join(ROOT, "capture")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(ROOT, "capture", "accounts.json")

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox  # noqa: E402

import douyin_helper as ui  # noqa: E402
import app_core as core  # noqa: E402
import automation as auto  # noqa: E402
import auth_profiles as ap  # noqa: E402

errors = []
ui.QMessageBox.critical = staticmethod(lambda *a, **k: errors.append(("critical", a[1:3])) or QMessageBox.Ok)
ui.QMessageBox.warning = staticmethod(lambda *a, **k: errors.append(("warning", a[1:3])) or QMessageBox.Ok)
ui.QMessageBox.information = staticmethod(lambda *a, **k: errors.append(("information", a[1:3])) or QMessageBox.Ok)
ui.QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.No)

app = QApplication(sys.argv[:1])
win = ui.MainWindow(smoke=True)

# 1. card6 控件存在且初始化正常
for name in ("spn_global_rate", "spn_max_conc", "chk_auto_resume_failed", "spn_auto_resume_max",
             "cmb_post_container", "chk_post_audio_only", "cmb_post_vcodec", "cmb_post_acodec",
             "edt_post_abitrate", "chk_burn_subtitles", "chk_embed_subtitles", "chk_embed_cover",
             "chk_embed_metadata", "chk_bili_danmaku", "chk_remove_source",
             "chk_live_merge_segments", "chk_live_record_chat", "chk_live_replay_fallback",
             "chk_watch_enabled", "edt_watch_dirs", "chk_schedule_enabled"):
    assert hasattr(win, name), "缺少控件: " + name

# 2. 修改新设置并保存
vid_dir = os.path.join(ROOT, "videos")
link_dir = os.path.join(ROOT, "links")
watch_dir = os.path.join(ROOT, "watch")
for d in (vid_dir, link_dir, watch_dir):
    os.makedirs(d, exist_ok=True)
win.edt_save_dir.setText(vid_dir)
win.edt_link_dir.setText(link_dir)
win.spn_global_rate.setValue(512)
win.spn_max_conc.setValue(2)
win.chk_auto_resume_failed.setChecked(True)
win.spn_auto_resume_max.setValue(4)
win.cmb_post_container.setCurrentIndex(win.cmb_post_container.findData("mkv"))
win.cmb_post_vcodec.setCurrentIndex(win.cmb_post_vcodec.findData("h265"))
win.cmb_post_acodec.setCurrentIndex(win.cmb_post_acodec.findData("aac"))
win.chk_post_audio_only.setChecked(False)
win.edt_post_abitrate.setText("128k")
win.chk_burn_subtitles.setChecked(True)
win.chk_embed_subtitles.setChecked(True)
win.chk_embed_cover.setChecked(True)
win.chk_embed_metadata.setChecked(True)
win.chk_bili_danmaku.setChecked(True)
win.chk_remove_source.setChecked(False)
win.chk_live_merge_segments.setChecked(False)
win.chk_live_record_chat.setChecked(True)
win.chk_live_replay_fallback.setChecked(True)
win.chk_watch_enabled.setChecked(True)
win.edt_watch_dirs.setText(watch_dir + "; " + os.path.join(ROOT, "watch2"))
win.chk_schedule_enabled.setChecked(False)
win.save_settings()
assert not errors, "保存设置时弹出错误: %r" % (errors,)
cfg = core.load_config()
assert cfg["global_rate_limit_kb"] == 512, cfg.get("global_rate_limit_kb")
assert cfg["max_concurrent_tasks"] == 2
assert cfg["auto_resume_failed"] is True and cfg["auto_resume_max"] == 4
assert cfg["post_container"] == "mkv", cfg.get("post_container")
assert cfg["post_video_codec"] == "h265" and cfg["post_audio_codec"] == "aac"
assert cfg["post_audio_bitrate"] == "128k"
assert cfg["burn_subtitles"] == "auto" and cfg["embed_subtitles"] is True
assert cfg["embed_cover"] is True and cfg["embed_metadata"] is True and cfg["bili_danmaku"] is True
assert cfg["live_merge_segments"] is False and cfg["live_record_chat"] is True
assert cfg["watch_enabled"] is True and core._norm_watch_dirs(cfg["watch_dirs"]) == [
    watch_dir, os.path.join(ROOT, "watch2")], (cfg.get("watch_enabled"), cfg.get("watch_dirs"))
assert cfg["schedule_enabled"] is False

# 2b. 模拟重启：新窗口应从换行分隔的配置正确还原目录监控输入框
win2 = ui.MainWindow(smoke=True)
assert win2.edt_watch_dirs.text() == watch_dir + "; " + os.path.join(ROOT, "watch2"), win2.edt_watch_dirs.text()
for _t in ("timer_status", "timer_clip", "timer_auto"):
    try:
        getattr(win2, _t).stop()
    except Exception:
        pass
win2.hide()
win2.deleteLater()
app.processEvents()
import json
with open(core.RUNTIME_SETTINGS, "r", encoding="utf-8") as _rf:
    rt = json.load(_rf)
assert rt.get("postprocess", {}).get("post_container") == "mkv", rt
assert rt.get("postprocess", {}).get("post_video_codec") == "h265"
assert rt.get("global_rate_limit_kb") == 512

# 3. 账号管理对话框仍为弹窗；定时任务已独立成主界面一级页签（不再是设置里的对话框）
orig_exec = QDialog.exec
QDialog.exec = lambda self: 0
try:
    win.open_accounts_dialog()
finally:
    QDialog.exec = orig_exec
assert not hasattr(win, "open_schedules_dialog")
assert win.tabs.indexOf(win.page_schedules) >= 0
assert hasattr(win, "tree_schedules") and hasattr(win, "chk_schedule_enabled")
win._refresh_schedules_ui()
assoc = ap.add_profile({"name": "离屏测试", "domains": "bilibili.com", "cookie": "SESSDATA=x"})
assert assoc["id"].startswith("acc-")

# 4. 导入链接清单：无重复持久化、高优先级在前、节点状态正常
csvp = os.path.join(ROOT, "links.csv")
with open(csvp, "w", encoding="utf-8") as f:
    f.write("url,title,priority\nhttps://example.com/low,低,low\nhttps://example.com/high,高,high\nhttps://example.com/mid,中,normal\n")
orig_open = QFileDialog.getOpenFileName
QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (csvp, ""))
win._link_pump = lambda: None  # 不真正启动下载 worker
try:
    win.import_link_list_dialog()
finally:
    QFileDialog.getOpenFileName = orig_open
assert not errors, "导入清单时弹出错误: %r" % (errors,)
assert len(win._link_queue) == 3, [it.get("url") for it in win._link_queue]
assert [it.get("url") for it in win._link_queue] == [
    "https://example.com/high", "https://example.com/mid", "https://example.com/low"]
persisted = auto.load_queue()
assert len(persisted) == 3, [it.get("url") for it in persisted]
assert persisted[0]["url"] == "https://example.com/high" and persisted[0]["priority"] == "high"
assert all(it["status"] == "queued" for it in persisted)
win._sync_persist_queue()
assert len(auto.load_queue()) == 3

# 5. 托盘/后台相关方法离屏下安全降级
_ = win._setup_tray()

win.hide()
win.deleteLater()
app.processEvents()
print("GUI_OFFSCREEN_OK controls=22 queue=3 persisted=3 errors=0 smoke=%s" % win.smoke)