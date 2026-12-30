# -*- coding: utf-8 -*-
"""v5.2.9 离屏 GUI 检查：视频 / 音频 / 背景音乐 三列表、分别下载、队列持久化与重启恢复。"""
import json
import os
import shutil
import sys
import tempfile
import time

ROOT = tempfile.mkdtemp(prefix="vcg_v529_gui_")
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
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import app_core as core  # noqa: E402
import automation as auto  # noqa: E402
import task_store  # noqa: E402
import douyin_helper as ui  # noqa: E402

info_calls, warn_calls = [], []
QMessageBox.information = staticmethod(lambda *a, **k: (info_calls.append(a), QMessageBox.Ok)[1])
QMessageBox.warning = staticmethod(lambda *a, **k: (warn_calls.append(a), QMessageBox.Ok)[1])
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

# ---- 1. 页面控件存在且默认提示清楚 ----
assert win.page_link.isAncestorOf(win.btn_link_parse)
for lk in ("video", "audio", "bgm", "image"):
    assert lk in win.lst_link_media and lk in win.lbl_link_media_head
    assert win.lst_link_media[lk].model().rowCount() == 0
    assert not win.btn_link_media_all[lk].isEnabled()
initial_hint = win.lbl_link_lists_hint.text()
assert "解析媒体列表" in initial_hint and "视频" in initial_hint and "背景音乐" in initial_hint and "图片" in initial_hint, initial_hint
titles = [win.lbl_link_media_head[k].text() for k in ("video", "audio", "bgm", "image")]
assert titles == ["视频 (0)", "音频 (0)", "背景音乐 (0)", "图片 (0)"], titles

# ---- 2. 后台解析三列表 ----
fake_lists = {
    "ok": True, "platform": "抖音", "title": "三列表测试视频", "error": "",
    "cover_url": "https://v.example/cover.jpg",
    "video": [{"url": "https://v.example/v.mp4", "kind": "video", "role": "video",
               "extract_audio": False, "list_key": "video", "index": 0, "label": "三列表测试视频",
               "title": "三列表测试视频", "cover_url": "https://v.example/cover.jpg"}],
    "audio": [{"url": "https://v.example/v.mp4", "kind": "video", "role": "audio",
               "extract_audio": True, "list_key": "audio", "index": 0, "label": "视频原声（提取音频）"}],
    "bgm": [{"url": "https://v.example/bgm.mp3", "kind": "audio", "role": "bgm",
             "extract_audio": False, "list_key": "bgm", "index": 0, "label": "背景音乐"}],
    "image": [{"url": "https://v.example/i1.jpg", "kind": "image", "role": "image",
               "extract_audio": False, "list_key": "image", "index": 0, "label": "图片 1"}],
}
parse_calls = []
_orig_preview = core.preview_link_media_lists
_orig_fetch_cover = core.fetch_link_cover
_cover_calls = []
def fake_fetch_cover(url, cfg=None, **kw):
    _cover_calls.append((url, dict(cfg or {}), dict(kw)))
    cp = os.path.join(ROOT, "cover_preview.png")
    pm = QPixmap(96, 48)
    pm.fill(Qt.red)
    pm.save(cp, "PNG")
    return cp
core.fetch_link_cover = fake_fetch_cover
def fake_preview(url, cfg_arg=None):
    parse_calls.append((url, dict(cfg_arg or {})))
    return json.loads(json.dumps(fake_lists, ensure_ascii=False))
core.preview_link_media_lists = fake_preview
try:
    win.edt_link.setPlainText("https://v.douyin.com/abc123")
    win.parse_link_lists()
    assert win._link_lists_busy is True
    assert pump_until(lambda: not win._link_lists_busy)
    assert parse_calls and parse_calls[0][0] == "https://v.douyin.com/abc123"
    assert win.lbl_link_media_head["video"].text() == "视频 (1)"
    assert win.lbl_link_media_head["audio"].text() == "音频 (1)"
    assert win.lbl_link_media_head["bgm"].text() == "背景音乐 (1)"
    assert win.lbl_link_media_head["image"].text() == "图片 (1)"
    assert [win.lst_link_media[k].item(0).text() for k in ("video", "audio", "bgm", "image")] == [
        "三列表测试视频", "视频原声（提取音频）", "背景音乐", "图片 1"]
    hint = win.lbl_link_lists_hint.text()
    assert "抖音" in hint and "三列表测试视频" in hint and "视频 1 / 音频 1 / 背景音乐 1 / 图片 1" in hint, hint
    # v6.0.9：媒体列表为复选框模式，默认全部未勾选、不自动下载；未勾选时「下载所选」禁用，
    # 「全选」按钮只负责勾选整列（此时文案为“全选”），不会自动入队
    assert win._link_queue == [] and win._link_active is None
    assert win.lst_link_media["video"].selectionMode() == ui.QAbstractItemView.NoSelection
    for lk in ("video", "audio", "bgm", "image"):
        row0 = win.lst_link_media[lk].item(0)
        assert row0.flags() & Qt.ItemIsUserCheckable
        assert row0.checkState() == Qt.Unchecked
        assert win.btn_link_media_all[lk].isEnabled() and not win.btn_link_media_sel[lk].isEnabled()
        assert win.btn_link_media_all[lk].text() == "全选"
    assert pump_until(lambda: win.lbl_link_cover.pixmap() is not None
                      and not win.lbl_link_cover.pixmap().isNull(), timeout=3.0)
    assert _cover_calls and _cover_calls[0][0] == "https://v.example/cover.jpg"
    assert "视频封面（已缓存）" in win.lbl_link_cover_info.text()

    # ---- 3. 单独下载背景音乐（选中后点“下载所选”）----
    win._link_pump = lambda: None  # 入队阶段不启动真实下载
    win._link_queue.clear()
    win._link_paused.clear()
    win._link_active = None
    auto.save_queue([])
    win.lst_link_media["bgm"].item(0).setCheckState(Qt.Checked)
    app.processEvents()
    assert win.btn_link_media_sel["bgm"].isEnabled()
    assert len(win._link_queue) == 0 and auto.load_queue() == [], "勾选复选框不应自动开始下载"
    win._download_link_list("bgm", False)
    assert len(win._link_queue) == 1, win._link_queue
    q0 = win._link_queue[0]
    assert q0["url"] == "https://v.douyin.com/abc123"
    assert q0["media_item"]["list_key"] == "bgm" and q0["media_item"]["url"] == "https://v.example/bgm.mp3"
    assert q0["media_item"]["role"] == "bgm" and q0["media_item"]["extract_audio"] is False
    assert "背景音乐" in win.lst_link_queue.item(0).text()
    # 任务库和持久化队列都带 media_sel/media_item
    t_bgm = task_store.get_task(q0["task_id"])
    assert t_bgm["status"] == "queued" and "背景音乐" in t_bgm["title"]
    assert json.loads(t_bgm["media_sel"])["list_key"] == "bgm"
    persisted = auto.load_queue()
    assert len(persisted) == 1 and persisted[0]["media_item"]["list_key"] == "bgm"
    # 重复点同一条目不会重复入队（复选框仍为勾选状态）
    win._download_link_list("bgm", False)
    assert len(win._link_queue) == 1
    # 同一页面的音频原声可以另加入队，不被背景音乐条目阻塞
    win.lst_link_media["audio"].item(0).setCheckState(Qt.Checked)
    app.processEvents()
    win._download_link_list("audio", False)
    assert len(win._link_queue) == 2, win._link_queue
    q1 = [x for x in win._link_queue if x["media_item"]["list_key"] == "audio"][0]
    assert q1["media_item"]["extract_audio"] is True
    persisted = auto.load_queue()
    assert len(persisted) == 2 and {x["media_item"]["list_key"] for x in persisted} == {"bgm", "audio"}
    # “全选”只勾选整列，绝不自动下载；仍需手动点“下载所选”
    win._toggle_link_list_checks("video")
    app.processEvents()
    assert win.lst_link_media["video"].item(0).checkState() == Qt.Checked
    assert win.btn_link_media_all["video"].text() == "取消全选"
    assert win.btn_link_media_sel["video"].isEnabled()
    assert len(win._link_queue) == 2, "全选按钮不能自动入队"
    win._download_link_list("video", False)
    assert len(win._link_queue) == 3
    q2 = [x for x in win._link_queue if x["media_item"]["list_key"] == "video"][0]
    assert q2["media_item"]["kind"] == "video" and q2["media_item"]["url"] == "https://v.example/v.mp4"
    # 再点一次“取消全选”只清除勾选框，不动已入队任务
    win._toggle_link_list_checks("video")
    app.processEvents()
    assert win.lst_link_media["video"].item(0).checkState() == Qt.Unchecked
    assert win.btn_link_media_all["video"].text() == "全选"
    assert not win.btn_link_media_sel["video"].isEnabled()
    assert len(win._link_queue) == 3
    # 图片列同样先勾选再手动下载，不混入视频/音频
    win._toggle_link_list_checks("image")
    app.processEvents()
    assert len(win._link_queue) == 3, "全选图片也不能自动下载"
    win._download_link_list("image", False)
    assert len(win._link_queue) == 4
    q_img = [x for x in win._link_queue if x["media_item"]["list_key"] == "image"][0]
    assert q_img["media_item"]["kind"] == "image" and q_img["media_item"]["url"] == "https://v.example/i1.jpg"
    assert win._cancel_link_task(q_img["task_id"]) is True
    assert len(win._link_queue) == 3

    # ---- 4. 暂停/恢复/取消只影响所选条目，同页其它条目仍留在持久化队列 ----
    assert win._pause_link_task(q0["task_id"]) is True
    assert q0["task_id"] in win._link_paused and win._link_paused[q0["task_id"]]["media_item"]["list_key"] == "bgm"
    left_keys = {x["media_item"]["list_key"] for x in auto.load_queue()}
    assert left_keys == {"audio", "video"}, left_keys
    assert win._resume_link_task(q0["task_id"]) is True
    assert q0["task_id"] not in win._link_paused
    assert {x["media_item"]["list_key"] for x in auto.load_queue()} == {"bgm", "audio", "video"}
    assert win._cancel_link_task(q0["task_id"]) is True
    assert {x["media_item"]["list_key"] for x in auto.load_queue()} == {"audio", "video"}

    # ---- 5. 单条任务真实调度到 run_media_list_item（不会走整页 run_link_download）----
    win._link_queue.clear(); win._link_paused.clear(); win._link_active = None
    auto.save_queue([])
    win.dl_running = False
    # 清掉前面测试留下的 queued 任务状态，避免 refresh 干扰（不影响后续断言）
    for row in task_store.load_tasks(limit=0, source="link"):
        if row.get("status") == "queued":
            task_store.update_task(row["id"], status="cancelled", err="test reset", bump_run=True)
    rec = {}
    def fake_run_item(page_url, selection, cfg_snap, **kw):
        rec["page_url"] = page_url
        rec["selection"] = dict(selection)
        fp = os.path.join(LINK, "背景音乐.m4a")
        with open(fp, "wb") as f:
            f.write(b"fake-audio" * 1000)
        kw["on_progress"](100.0)
        kw["on_line"]("FILE:" + fp)
        return True, "下载完成", fp
    core.run_media_list_item = fake_run_item
    core.run_link_download = lambda *a, **k: (_ for _ in ()).throw(AssertionError("整页下载不应被调用"))
    win._download_link_list("bgm", False)  # _link_pump 仍是 stub，手动恢复真实调度
    assert len(win._link_queue) == 1
    import types
    win._link_pump = types.MethodType(ui.MainWindow._link_pump, win)
    win._link_pump()
    assert pump_until(lambda: not win.dl_running and win._link_active is None, timeout=5.0)
    assert rec.get("page_url") == "https://v.douyin.com/abc123"
    assert rec.get("selection", {}).get("list_key") == "bgm"
    assert rec.get("selection", {}).get("url") == "https://v.example/bgm.mp3"
    saved_row = task_store.get_task(q0["task_id"]) if False else None
    # 新任务行应标记 saved 且文件名/路径正确
    saved_rows = [r for r in task_store.load_tasks(limit=0, source="link") if r.get("status") == "saved"]
    assert saved_rows and saved_rows[-1]["file"].endswith("背景音乐.m4a"), saved_rows
    assert win.pb.value() == 100 and "下载完成" in win.lbl_dl.text()

    # ---- 6. 重启恢复：三列表条目按原 task_id/run_id/media_sel 恢复且不串成普通整页任务 ----
    win._link_queue.clear(); win._link_paused.clear(); win._link_active = None
    auto.save_queue([])
    rid_m = task_store.new_run_id()
    task_store.update_task("t-media-restore", source="link", kind="link", status="queued",
                           url="https://v.douyin.com/abc123", title="背景音乐 · restore",
                           media_sel=json.dumps(fake_lists["bgm"][0], ensure_ascii=False),
                           run_id=rid_m, ts=time.time(), updated=time.time())
    auto.save_queue([{"url": "https://v.douyin.com/abc123", "status": "queued",
                      "priority": "normal", "media_item": fake_lists["bgm"][0]}])
    win._restore_link_queue()
    restored = [x for x in win._link_queue if x.get("task_id") == "t-media-restore"]
    assert len(restored) == 1, win._link_queue
    assert restored[0]["run_id"] == rid_m and restored[0]["media_item"]["list_key"] == "bgm"
    assert win._link_known_urls() == set(), "三列表任务不应占用普通整页 URL 去重"
    assert len(win._link_known_keys()) == 1
    # 从下载记录重试带 media_sel 的任务：仍按背景音乐单条入队
    win._link_pump = lambda: None
    win._link_queue.clear(); auto.save_queue([])
    old_rid = task_store.new_run_id()
    task_store.update_task("t-media-failed", source="link", kind="link", status="failed",
                           url="https://v.douyin.com/abc123", title="背景音乐 · fail",
                           media_sel=json.dumps(fake_lists["bgm"][0], ensure_ascii=False),
                           run_id=old_rid, ts=time.time(), updated=time.time())
    t_failed = task_store.get_task("t-media-failed")
    win._resume_link_task = lambda tid: False
    assert win._hub_requeue_link_task(t_failed) is True
    assert len(win._link_queue) == 1 and win._link_queue[0]["media_item"]["list_key"] == "bgm"
    # v6.0.x：重试复用原 task_id 重新入队，左侧同一行继续显示，不再先删旧任务再建新行
    assert win._link_queue[0]["task_id"] == "t-media-failed"
    _restarted = task_store.get_task("t-media-failed")
    assert _restarted and _restarted["status"] == "queued", _restarted

    # ---- 7. 切换语言重建界面：三列表仍保留条目与数量 ----
    win._link_queue.clear(); win._link_paused.clear(); auto.save_queue([])
    ui.set_language("en")
    win._rebuild_ui_for_language()
    app.processEvents()
    assert win.tabs.tabText(1) == "Link download"
    assert [win.lbl_link_media_head[k].text() for k in ("video", "audio", "bgm", "image")] == [
        "Video (1)", "Audio (1)", "Background music (1)", "Images (1)"]
    assert [win.lst_link_media[k].item(0).text() for k in ("video", "audio", "bgm", "image")] == [
        "三列表测试视频", "Original audio (extracted)", "Background music", "Image 1"]
    ui.set_language("zh")
    win._rebuild_ui_for_language()
    app.processEvents()
    assert win.lbl_link_media_head["bgm"].text() == "背景音乐 (1)"
finally:
    core.preview_link_media_lists = _orig_preview
    core.fetch_link_cover = _orig_fetch_cover
    for t in ("timer_status", "timer_clip", "timer_auto"):
        try:
            getattr(win, t).stop()
        except Exception:
            pass
    win.hide()
    try:
        win.close()
    except Exception:
        pass
    app.processEvents()
    shutil.rmtree(ROOT, ignore_errors=True)

print("GUI_V529_THREE_LISTS_OK parse=ok lists=ok separate_download=ok persist=ok pause_resume_cancel=ok worker=ok restore=ok retry=ok lang_rebuild=ok")
