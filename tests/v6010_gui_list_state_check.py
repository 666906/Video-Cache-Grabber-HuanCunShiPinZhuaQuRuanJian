# -*- coding: utf-8 -*-
"""v6.0.11 离屏 GUI 检查：启动勾选框可见、媒体列表状态列（默认未开始）、清空记录停止活动任务。"""
import json
import os
import sys
import tempfile
import time

ROOT = tempfile.mkdtemp(prefix="vcg_v6010_gui_")
CAP = os.path.join(ROOT, "capture")
SAVE = os.path.join(ROOT, "save")
LINK = os.path.join(ROOT, "link")
for d in (CAP, SAVE, LINK, os.path.join(ROOT, "out"), os.path.join(ROOT, "data")):
    os.makedirs(d, exist_ok=True)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = os.path.join(ROOT, "data")
os.environ["DY_CAPTURE_ROOT"] = CAP
os.environ["DY_OUT_DIR"] = os.path.join(ROOT, "out")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(CAP, "accounts.json")
os.environ["DY_CAPTURE_MODE"] = "normal"
os.environ["DY_LIVE_MAX_SECONDS"] = "-1"
os.environ["DY_BILI_CAPTURE"] = "0"
os.environ["DY_DOUYIN_CAPTURE"] = "0"
os.environ["DY_SMOKE"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import app_core as core  # noqa: E402
import automation as auto  # noqa: E402
import task_store  # noqa: E402
import douyin_helper as ui  # noqa: E402

QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

cfg = core.load_config()
cfg["save_dir"] = SAVE
cfg["link_dir"] = LINK
cfg["language"] = "zh"
cfg["task_center"] = True
cfg["capture_history"] = True
core.save_config(cfg)

app = QApplication(sys.argv[:1])
ui.set_language("zh")
win = ui.MainWindow(smoke=True)
win.resize(1280, 900)
win.show()
win.tabs.setCurrentWidget(win.page_link)
app.processEvents()


def pump_until(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    return pred()


ST_KEY = ui._LINK_ROW_STATUS_KEY_ROLE
ST_TXT = ui._LINK_ROW_STATUS_ROLE
ST_PROG = ui._LINK_ROW_PROGRESS_ROLE

fake_lists = {
    "ok": True, "platform": "抖音", "title": "状态列表测试", "error": "",
    "cover_url": "https://v.example/cover.jpg",
    "video": [
        {"url": "https://v.example/v1.mp4", "kind": "video", "role": "video",
         "extract_audio": False, "list_key": "video", "index": 0, "label": "视频一",
         "title": "视频一", "cover_url": "https://v.example/c1.jpg"},
        {"url": "https://v.example/v2.mp4", "kind": "video", "role": "video",
         "extract_audio": False, "list_key": "video", "index": 1, "label": "视频二",
         "title": "视频二", "cover_url": "https://v.example/c2.jpg"},
    ],
    "audio": [], "bgm": [], "image": [],
}
core.preview_link_media_lists = lambda url, cfg_arg=None: json.loads(json.dumps(fake_lists, ensure_ascii=False))
core.fetch_link_cover = lambda *a, **k: ""
try:
    # 1) 解析媒体列表：每行默认「未开始」，勾选框存在且未勾选，委托负责绘制状态/进度列
    win.edt_link.setPlainText("https://v.douyin.com/statecheck")
    win.parse_link_lists()
    assert pump_until(lambda: not win._link_lists_busy)
    lst = win.lst_link_media["video"]
    assert lst.count() == 2
    assert lst.itemDelegate() is not None and lst.itemDelegate().__class__.__name__ == "_LinkMediaDelegate"
    for i in range(2):
        it = lst.item(i)
        assert it.flags() & Qt.ItemIsUserCheckable
        assert it.checkState() == Qt.Unchecked
        assert it.data(ST_KEY) == "not_started", it.data(ST_KEY)
        assert it.data(ST_TXT) == "未开始", it.data(ST_TXT)
        assert it.data(ST_PROG) == "-"
    assert win._link_queue == [] and win._link_active is None

    # 2) 入队 -> 排队中；活动 -> 下载中 + 实时进度；暂挂 -> 已暂挂 + 进度
    page = win._link_lists_page_url
    mi0 = dict(fake_lists["video"][0])
    mi1 = dict(fake_lists["video"][1])
    qit = {"url": page, "task_id": "t-gui-q", "media_item": mi0, "cancel": None}
    win._link_queue = [qit]
    win._refresh_link_media_statuses()
    assert lst.item(0).data(ST_KEY) == "queued" and lst.item(0).data(ST_TXT) == "排队中"
    assert lst.item(1).data(ST_KEY) == "not_started"
    act = {"url": page, "task_id": "t-gui-a", "media_item": mi0, "cancel": None}
    win._link_queue = []
    win._link_active = act
    win.dl_pct = 42.4
    win._refresh_link_media_statuses()
    assert lst.item(0).data(ST_KEY) == "downloading" and lst.item(0).data(ST_TXT) == "下载中"
    assert lst.item(0).data(ST_PROG) == "42%"
    win._link_active = None
    win._link_paused = {"t-gui-p": {"url": page, "task_id": "t-gui-p", "media_item": mi1, "progress": 66}}
    win._refresh_link_media_statuses()
    assert lst.item(1).data(ST_KEY) == "paused" and lst.item(1).data(ST_TXT) == "已暂挂"
    assert lst.item(1).data(ST_PROG) == "66%"
    win.grab().save(os.path.join(ROOT, "link_state.png"))

    # 3) 下载记录启动勾选框：新任务行必须有显式 CheckStateRole（未勾选也绘制复选框）
    task_store.update_task("t-gui-h1", source="link", kind="link", status="failed",
                           title="记录一", url=page, err="x", ts=time.time())
    task_store.update_task("t-gui-h2", source="auto", kind="page", status="cancelled",
                           title="记录二", url="https://x.example/v", err="y", ts=time.time())
    win.tabs.setCurrentWidget(win.page_downloads)
    win.refresh_downloads(force=True)
    app.processEvents()
    tree = win.tree_hub
    assert tree.topLevelItemCount() >= 2, tree.topLevelItemCount()
    for i in range(tree.topLevelItemCount()):
        it = tree.topLevelItem(i)
        assert it.data(0, Qt.CheckStateRole) is not None, "启动行 CheckStateRole 为空，Qt 不会画复选框"
        assert it.checkState(0) == Qt.Unchecked
    win.grab().save(os.path.join(ROOT, "hub_checkbox.png"))

    # 4) 清空记录：活动/排队/暂挂链接任务停止并移除，任务库清空且不留幽灵
    win._link_active = {"url": page, "task_id": "t-gui-a2", "media_item": mi0,
                        "cancel": ui.threading.Event(), "proc_holder": {}}
    win._link_queue = [{"url": page, "task_id": "t-gui-q2", "media_item": mi1}]
    win._link_paused = {"t-gui-p2": {"url": page, "task_id": "t-gui-p2", "media_item": mi0}}
    for tid, st in (("t-gui-a2", "downloading"), ("t-gui-q2", "queued"), ("t-gui-p2", "paused")):
        task_store.update_task(tid, source="link", kind="link", status=st, title=tid, url=page,
                               media_sel=json.dumps(mi0 if tid != "t-gui-q2" else mi1, ensure_ascii=False),
                               ts=time.time())
    win.refresh_downloads(force=True)
    app.processEvents()
    win.clear_hub_records()
    app.processEvents()
    assert win._link_active is None or win._link_active.get("_remove_intent") is True
    assert win._link_queue == [] and win._link_paused == {}
    assert task_store.load_tasks(limit=0) == [], task_store.load_tasks(limit=0)
    assert auto.load_queue() == []
    assert task_store.update_task("t-gui-a2", source="link", status="downloading",
                                  allow_resurrect=False, ts=time.time() + 10) is False
    print("v6010_gui_ok", ROOT)
finally:
    try:
        win.close()
    except Exception:
        pass
