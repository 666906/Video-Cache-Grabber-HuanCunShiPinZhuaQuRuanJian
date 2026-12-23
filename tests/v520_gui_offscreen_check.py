# -*- coding: utf-8 -*-
"""v5.2.0 离屏虚拟桌面 GUI 检查（不接管真实桌面、不联网）。
覆盖：高级后处理对话框、预设套用、参数校验拦截、基础/高级状态同步保存与恢复。
"""
import json
import os
import sys
import tempfile

ROOT = tempfile.mkdtemp(prefix="vcg_v520_gui_")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = ROOT
os.environ["DY_CAPTURE_ROOT"] = os.path.join(ROOT, "capture")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(ROOT, "capture", "accounts.json")

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QDialog, QMessageBox, QComboBox, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox,
)

import douyin_helper as ui  # noqa: E402
import app_core as core  # noqa: E402
import postprocess as pp  # noqa: E402

errors = []
warnings = []
ui.QMessageBox.critical = staticmethod(lambda *a, **k: errors.append(("critical", a[1:3])) or QMessageBox.Ok)
ui.QMessageBox.warning = staticmethod(lambda *a, **k: warnings.append(("warning", a[1:3])) or QMessageBox.Ok)
ui.QMessageBox.information = staticmethod(lambda *a, **k: errors.append(("information", a[1:3])) or QMessageBox.Ok)
ui.QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.No)

app = QApplication(sys.argv[:1])
win = ui.MainWindow(smoke=True)
assert hasattr(win, "btn_pp_advanced") and hasattr(win, "_pp_adv_values")
# 基础下拉框已扩展
for data in ("webm", "mp3", "flac", "opus"):
    assert win.cmb_post_container.findData(data) >= 0, data
for data in ("h264_nvenc", "hevc_qsv", "av1_amf"):
    assert win.cmb_post_vcodec.findData(data) >= 0, data
for data in ("flac", "pcm"):
    assert win.cmb_post_acodec.findData(data) >= 0, data

# 高级对话框：套用预设 → 校验拦截 → 修正保存
state = {"step": 0}
orig_exec = QDialog.exec


def fake_exec(dlg):
    cmb = dlg.findChild(QComboBox, "pp_preset_combo")
    btn_apply = dlg.findChild(QPushButton, "pp_btn_apply")
    ed_res = dlg.findChild(QLineEdit, "pp_post_resolution")
    ed_meta = dlg.findChild(QPlainTextEdit, "pp_post_metadata_override")
    spn_shots = dlg.findChild(QSpinBox, "pp_post_screenshots")
    btn_ok = dlg.findChild(QPushButton, "pp_btn_ok")
    assert cmb and btn_apply and ed_res and ed_meta and spn_shots and btn_ok, "对话框控件缺失"
    # 选择内置 mobile-720p 并应用
    idx = cmb.findData("mobile-720p")
    assert idx >= 0, [cmb.itemData(i) for i in range(cmb.count())]
    cmb.setCurrentIndex(idx)
    btn_apply.click()
    assert ed_res.text() == "720", ed_res.text()
    assert win.cmb_post_container.currentData() == "mp4"
    assert win.cmb_post_vcodec.currentData() == "h264"
    assert win.chk_embed_metadata.isChecked() is True
    # 修改部分字段
    ed_res.setText("1080")
    spn_shots.setValue(2)
    # 非法 JSON 被拦截，对话框保持打开
    ed_meta.setPlainText("{bad json")
    btn_ok.click()
    assert warnings and "JSON" in str(warnings[-1][1]), warnings
    assert dlg.result() != QDialog.Accepted
    # 修正后通过
    ed_meta.setPlainText('{"title":"GUI 标题"}')
    state["step"] = 1
    btn_ok.click()
    assert dlg.result() == QDialog.Accepted, dlg.result()
    return dlg.result()


QDialog.exec = fake_exec
try:
    win.open_pp_advanced_dialog()
finally:
    QDialog.exec = orig_exec
assert state["step"] == 1
assert win._pp_adv_values["post_resolution"] == "1080", win._pp_adv_values.get("post_resolution")
assert win._pp_adv_values["post_screenshots"] == 2
assert win._pp_adv_values["post_metadata_override"] == {"title": "GUI 标题"}
assert win._pp_adv_values["post_loudnorm"] is False

# 保存设置到配置与 runtime
vid_dir = os.path.join(ROOT, "videos")
link_dir = os.path.join(ROOT, "links")
for d in (vid_dir, link_dir):
    os.makedirs(d, exist_ok=True)
win.edt_save_dir.setText(vid_dir)
win.edt_link_dir.setText(link_dir)
win.save_settings()
assert not errors, errors
cfg = core.load_config()
assert cfg["post_container"] == "mp4", cfg.get("post_container")
assert cfg["post_video_codec"] == "h264", cfg.get("post_video_codec")
assert cfg["post_resolution"] == "1080", cfg.get("post_resolution")
assert int(cfg["post_screenshots"]) == 2
assert cfg["post_metadata_override"] == {"title": "GUI 标题"}, cfg.get("post_metadata_override")
with open(core.RUNTIME_SETTINGS, "r", encoding="utf-8") as f:
    rt = json.load(f)
assert rt["postprocess"]["post_resolution"] == "1080"
assert rt["postprocess"]["post_metadata_override"] == {"title": "GUI 标题"}

# 重新打开窗口应从配置恢复高级状态
win2 = ui.MainWindow(smoke=True)
assert win2._pp_adv_values["post_resolution"] == "1080", win2._pp_adv_values.get("post_resolution")
assert win2._pp_adv_values["post_screenshots"] == 2
for w in (win, win2):
    for t in ("timer_status", "timer_clip", "timer_auto"):
        try:
            getattr(w, t).stop()
        except Exception:
            pass
    w.hide()
    w.deleteLater()
app.processEvents()
print("GUI_V520_OFFSCREEN_OK controls=advanced preset=mobile-720p resolution=1080 shots=2 validation_block=1")