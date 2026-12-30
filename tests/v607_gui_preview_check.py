# -*- coding: utf-8 -*-
"""v6.0.9 离屏 GUI 检查：下载记录视频优先显示缓存封面（无本地文件也可预览）。"""
import os
import sys
import tempfile
import time

ROOT = tempfile.mkdtemp(prefix="vcg_v607_preview_")
CAP = os.path.join(ROOT, "capture")
SAVE = os.path.join(ROOT, "save")
LINK = os.path.join(ROOT, "link")
for d in (CAP, SAVE, LINK, os.path.join(ROOT, "out"), os.path.join(ROOT, "data")):
    os.makedirs(d, exist_ok=True)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = os.path.join(ROOT, "data")
os.environ["DY_CAPTURE_ROOT"] = CAP
os.environ["DY_OUT_DIR"] = os.path.join(ROOT, "out")
os.environ["DY_SMOKE"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app_core as core  # noqa: E402
import douyin_helper as ui  # noqa: E402

cfg = core.load_config()
cfg["save_dir"] = SAVE
cfg["link_dir"] = LINK
cfg["language"] = "zh"
core.save_config(cfg)
app = QApplication(sys.argv[:1])
ui.set_language("zh")
win = ui.MainWindow(smoke=True)
win.resize(1280, 900)
win.show()
app.processEvents()


def pump_until(pred, timeout=4.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def make_png(path, color=Qt.green):
    pm = QPixmap(96, 54)
    pm.fill(color)
    assert pm.save(path, "PNG")
    return path


_orig_fetch = core.fetch_link_cover
_orig_thumb = core.make_video_thumbnail
try:
    # 1) 已缓存封面 + 无本地文件：应立即显示封面而不是“没有本地视频文件”
    cu1 = "https://img.example.com/cached-cover.png"
    cover_file = make_png(os.path.join(ROOT, "cached.png"))
    cp = core.link_cover_cache_path(cu1)
    os.makedirs(os.path.dirname(cp), exist_ok=True)
    with open(cover_file, "rb") as f:
        data = f.read()
    with open(cp, "wb") as f:
        f.write(data)
    row1 = {"key": "task:t1", "title": "未下载视频", "status": "failed", "file": "",
            "url": "https://v.example.com/post/1", "cover_url": cu1, "task": {}, "record": None}
    win._show_hub_preview(row1)
    app.processEvents()
    assert win.lbl_hub_thumb.pixmap() is not None and not win.lbl_hub_thumb.pixmap().isNull()
    assert "没有可预览的本地视频文件" not in win.lbl_hub_thumb.text()

    # 2) 未缓存封面：后台缓存后显示
    cu2 = "https://img.example.com/remote-cover.png"
    fetched = []
    def fake_fetch(url, cfg=None, **kw):
        fetched.append((url, dict(kw)))
        p = make_png(os.path.join(ROOT, "remote.png"), Qt.blue)
        if kw.get("page_url"):
            alias = core.link_cover_cache_path(kw["page_url"])
            os.makedirs(os.path.dirname(alias), exist_ok=True)
            with open(p, "rb") as f:
                with open(alias, "wb") as g:
                    g.write(f.read())
        return p
    core.fetch_link_cover = fake_fetch
    row2 = {"key": "task:t2", "title": "排队视频", "status": "queued", "file": "",
            "url": "https://v.example.com/post/2", "cover_url": cu2, "task": {}, "record": None}
    win._show_hub_preview(row2)
    assert pump_until(lambda: win.lbl_hub_thumb.pixmap() is not None
                      and not win.lbl_hub_thumb.pixmap().isNull(), timeout=3.0)
    assert fetched and fetched[0][0] == cu2

    # 3) 封面缓存失败且无本地文件：明确提示
    cu3 = "https://img.example.com/bad-cover.png"
    core.fetch_link_cover = lambda *a, **k: ""
    row3 = {"key": "task:t3", "title": "失败视频", "status": "failed", "file": "",
            "url": "https://v.example.com/post/3", "cover_url": cu3, "task": {}, "record": None}
    win._show_hub_preview(row3)
    assert pump_until(lambda: "封面缓存失败" in win.lbl_hub_thumb.text(), timeout=3.0)

    # 4) 封面失败但有本地视频：回退本地抽帧缩略图
    local_mp4 = os.path.join(ROOT, "local.mp4")
    with open(local_mp4, "wb") as f:
        f.write(b"fake-video" * 200)
    thumb_png = make_png(os.path.join(ROOT, "thumb.png"), Qt.yellow)
    calls = []
    def fake_thumb(path, *a, **k):
        calls.append(path)
        return thumb_png
    core.make_video_thumbnail = fake_thumb
    core.fetch_link_cover = lambda *a, **k: ""
    row4 = {"key": "task:t4", "title": "本地视频", "status": "saved", "file": local_mp4,
            "url": "https://v.example.com/post/4", "cover_url": "https://img.example.com/bad2.png",
            "task": {}, "record": None}
    win._show_hub_preview(row4)
    assert pump_until(lambda: calls and win.lbl_hub_thumb.pixmap() is not None
                      and not win.lbl_hub_thumb.pixmap().isNull(), timeout=3.0)
    assert calls and calls[0] == local_mp4

    # 5) 媒体列表复选框：默认不勾选，可隔一个点一个（勾 0、2，不勾 1）
    win._link_lists_page_url = "https://v.example.com/post/grid"
    win._link_lists = {
        "video": [
            {"url": "https://v.example.com/v1.mp4", "kind": "video", "role": "video",
             "list_key": "video", "index": 0, "label": "视频A", "title": "视频A",
             "cover_url": "https://img.example.com/a.jpg", "extract_audio": False},
            {"url": "https://v.example.com/v2.mp4", "kind": "video", "role": "video",
             "list_key": "video", "index": 1, "label": "视频B", "title": "视频B",
             "cover_url": "https://img.example.com/b.jpg", "extract_audio": False},
            {"url": "https://v.example.com/v3.mp4", "kind": "video", "role": "video",
             "list_key": "video", "index": 2, "label": "视频C", "title": "视频C",
             "cover_url": "https://img.example.com/c.jpg", "extract_audio": False},
        ],
        "audio": [], "bgm": [], "image": [],
    }
    win._link_checked = {}
    win._update_link_lists_ui()
    app.processEvents()
    lst_v = win.lst_link_media["video"]
    assert win.lst_link_media["video"].selectionMode() == ui.QAbstractItemView.NoSelection
    assert [lst_v.item(i).checkState() for i in range(3)] == [Qt.Unchecked] * 3
    assert not win.btn_link_media_sel["video"].isEnabled()
    lst_v.item(0).setCheckState(Qt.Checked)
    lst_v.item(2).setCheckState(Qt.Checked)
    app.processEvents()
    picked = win._selected_link_list_items("video")
    assert [x["index"] for x in picked] == [0, 2], picked
    assert lst_v.item(1).checkState() == Qt.Unchecked
    assert win.btn_link_media_sel["video"].isEnabled()
    # 用真实鼠标点方框：点行文字不改变勾选；点第 0 行方框取消/再勾上（隔一个点一个）
    win.tabs.setCurrentWidget(win.page_link)
    app.processEvents()
    rect1 = lst_v.visualItemRect(lst_v.item(1))
    QTest.mouseClick(lst_v.viewport(), Qt.LeftButton, Qt.NoModifier,
                     QPoint(rect1.left() + rect1.width() - 10, rect1.center().y()))
    app.processEvents()
    assert [x["index"] for x in win._selected_link_list_items("video")] == [0, 2]
    assert lst_v.item(1).checkState() == Qt.Unchecked
    rect0 = lst_v.visualItemRect(lst_v.item(0))
    QTest.mouseClick(lst_v.viewport(), Qt.LeftButton, Qt.NoModifier,
                     QPoint(rect0.left() + 8, rect0.center().y()))
    app.processEvents()
    assert [x["index"] for x in win._selected_link_list_items("video")] == [2], [
        lst_v.item(i).checkState() for i in range(3)]
    rect0 = lst_v.visualItemRect(lst_v.item(0))
    QTest.mouseClick(lst_v.viewport(), Qt.LeftButton, Qt.NoModifier,
                     QPoint(rect0.left() + 8, rect0.center().y()))
    app.processEvents()
    assert [x["index"] for x in win._selected_link_list_items("video")] == [0, 2], [
        lst_v.item(i).checkState() for i in range(3)]
    # 6) 同一封面地址的缓存线程进行中切换记录：在途结果不能被新 token 作废丢弃
    import threading
    gate6 = threading.Event()
    started6 = threading.Event()
    cu_sw = "https://img.example.com/shared-cover.png"

    def gated_fetch6(url, cfg=None, **kw):
        started6.set()
        gate6.wait(3.0)
        return make_png(os.path.join(ROOT, "shared_cover.png"), Qt.magenta)

    core.fetch_link_cover = gated_fetch6
    row6a = {"key": "task:sw-a", "title": "共享封面A", "status": "queued", "file": "",
             "url": "https://v.example.com/post/sw-a", "cover_url": cu_sw, "task": {}, "record": None}
    row6b = {"key": "task:sw-b", "title": "共享封面B", "status": "queued", "file": "",
             "url": "https://v.example.com/post/sw-b", "cover_url": cu_sw, "task": {}, "record": None}
    win._reset_hub_preview()
    win._show_hub_preview(row6a)
    assert started6.wait(2.0), "cover fetch did not start"
    win._show_hub_preview(row6b)
    gate6.set()
    assert pump_until(lambda: win.lbl_hub_thumb.pixmap() is not None
                      and not win.lbl_hub_thumb.pixmap().isNull(), timeout=3.0), \
        "switching to another row sharing the same pending cover got stuck"
    assert "正在缓存视频封面" not in win.lbl_hub_thumb.text()

    # 7) 同一本地视频的缩略图生成中切换记录：不能卡在“正在生成预览图…”
    local2 = os.path.join(ROOT, "local_sw.mp4")
    with open(local2, "wb") as f:
        f.write(b"fake-video" * 200)
    gate7 = threading.Event()
    started7 = threading.Event()
    thumb_sw = make_png(os.path.join(ROOT, "thumb_sw.png"), Qt.cyan)

    def gated_thumb7(path, *a, **k):
        started7.set()
        gate7.wait(3.0)
        return thumb_sw

    core.fetch_link_cover = lambda *a, **k: ""
    core.make_video_thumbnail = gated_thumb7
    row7a = {"key": "task:loc-a", "title": "同文件A", "status": "saved", "file": local2,
             "url": "https://v.example.com/post/loc-a", "cover_url": "", "task": {}, "record": None}
    row7b = {"key": "task:loc-b", "title": "同文件B", "status": "saved", "file": local2,
             "url": "https://v.example.com/post/loc-b", "cover_url": "", "task": {}, "record": None}
    win._reset_hub_preview()
    win._show_hub_preview(row7a)
    assert started7.wait(2.0), "local thumbnail did not start"
    win._show_hub_preview(row7b)
    gate7.set()
    assert pump_until(lambda: win.lbl_hub_thumb.pixmap() is not None
                      and not win.lbl_hub_thumb.pixmap().isNull(), timeout=3.0), \
        "switching to another row sharing the same pending local thumbnail got stuck"

    # 8) 本地缩略图失败后切走再切回：失败提示不能残留上一行的文案
    local3 = os.path.join(ROOT, "local_fail.mp4")
    with open(local3, "wb") as f:
        f.write(b"fake-video" * 200)
    core.fetch_link_cover = lambda *a, **k: ""
    core.make_video_thumbnail = lambda *a, **k: ""
    row8a = {"key": "task:fail-a", "title": "本地失败A", "status": "saved", "file": local3,
             "url": "https://v.example.com/post/fail-a", "cover_url": "", "task": {}, "record": None}
    row8b = {"key": "task:fail-b", "title": "无本地B", "status": "failed", "file": "",
             "url": "https://v.example.com/post/fail-b", "cover_url": "", "task": {}, "record": None}
    win._reset_hub_preview()
    win._show_hub_preview(row8a)
    assert pump_until(lambda: "暂无缩略图" in win.lbl_hub_thumb.text(), timeout=2.0)
    win._show_hub_preview(row8b)
    assert "没有可预览的本地视频文件" in win.lbl_hub_thumb.text()
    win._show_hub_preview(row8a)
    assert pump_until(lambda: "暂无缩略图" in win.lbl_hub_thumb.text(), timeout=2.0), \
        "revisiting failed local thumb did not restore failure hint"

    # 9) 同一行封面失败后用本地抽帧回退，自动刷新（标题/状态变化）不得重复请求封面
    local4 = os.path.join(ROOT, "local_cover_fail.mp4")
    with open(local4, "wb") as f:
        f.write(b"fake-video" * 200)
    thumb9 = make_png(os.path.join(ROOT, "thumb9.png"), Qt.darkGreen)
    cover_calls9 = []

    def fail_fetch9(url, cfg=None, **kw):
        cover_calls9.append(url)
        return ""

    core.fetch_link_cover = fail_fetch9
    core.make_video_thumbnail = lambda path, *a, **k: thumb9
    cu9 = "https://img.example.com/cover-fail-9.png"
    row9 = {"key": "task:cover9", "title": "封面失败本地回退", "status": "saved", "file": local4,
            "url": "https://v.example.com/post/cover9", "cover_url": cu9, "task": {}, "record": None}
    win._reset_hub_preview()
    win._show_hub_preview(row9)
    assert pump_until(lambda: cover_calls9 and win.lbl_hub_thumb.pixmap() is not None
                      and not win.lbl_hub_thumb.pixmap().isNull(), timeout=3.0)
    row9b = dict(row9, title="封面失败本地回退（已更新）")
    win._show_hub_preview(row9b, preserve_scroll=True)
    for _ in range(15):
        app.processEvents()
        time.sleep(0.01)
    assert len(cover_calls9) == 1, ("auto refresh retried failed cover", cover_calls9)

    # 10) 表单多选（勾选列批量）时必须作废在途封面线程，不能覆盖“已选择 N 条记录”
    gate10 = threading.Event()
    started10 = threading.Event()
    cu10 = "https://img.example.com/multi-race.png"

    def gated_fetch10(url, cfg=None, **kw):
        started10.set()
        gate10.wait(3.0)
        return make_png(os.path.join(ROOT, "multi_race.png"), Qt.red)

    core.fetch_link_cover = gated_fetch10
    row10 = {"key": "task:multi-a", "title": "多选封面竞态", "status": "failed", "file": "",
             "url": "https://v.example.com/post/multi-a", "cover_url": cu10, "task": {}, "record": None}
    win._reset_hub_preview()
    win._show_hub_preview(row10)
    assert started10.wait(2.0)
    _orig_selected_rows = win._hub_selected_rows
    try:
        win._hub_selected_rows = lambda include_current=False: [row10, row10]
        win._on_hub_selection_changed(preserve_scroll=False)
        gate10.set()
        for _ in range(15):
            app.processEvents()
            time.sleep(0.01)
        assert win.lbl_hub_thumb.pixmap() is None or win.lbl_hub_thumb.pixmap().isNull(), \
            "stale cover overwrote multi-selection preview"
        assert "已选择 2 条记录" in win.lbl_hub_thumb.text()
    finally:
        gate10.set()
        win._hub_selected_rows = _orig_selected_rows

    # 11) 点击无封面的视频条目后，上一条视频的在途封面不能回来覆盖提示
    gate11 = threading.Event()
    started11 = threading.Event()
    cu11 = "https://img.example.com/pending-item-cover.png"

    def gated_fetch11(url, cfg=None, **kw):
        started11.set()
        gate11.wait(3.0)
        return make_png(os.path.join(ROOT, "pending_item.png"), Qt.gray)

    core.fetch_link_cover = gated_fetch11
    win._link_lists_page_url = "https://v.example.com/post/nocover-check"
    win._link_lists = {
        "video": [
            {"url": "https://v.example.com/p1.mp4", "kind": "video", "role": "video",
             "list_key": "video", "index": 0, "label": "有封面", "title": "有封面",
             "cover_url": cu11, "extract_audio": False},
            {"url": "https://v.example.com/p2.mp4", "kind": "video", "role": "video",
             "list_key": "video", "index": 1, "label": "无封面", "title": "无封面",
             "cover_url": "", "extract_audio": False},
        ],
        "audio": [], "bgm": [], "image": [],
    }
    win._link_lists_cover_url = ""
    win._link_checked = {}
    win._update_link_lists_ui()
    win._reset_link_cover()
    win._show_link_cover(cu11, win._link_lists_page_url)
    assert started11.wait(2.0), "link cover fetch did not start"
    win._on_link_media_item_clicked("video", win.lst_link_media["video"].item(1))
    assert "没有返回封面" in win.lbl_link_cover.text()
    gate11.set()
    for _ in range(15):
        app.processEvents()
        time.sleep(0.01)
    assert win.lbl_link_cover.pixmap() is None or win.lbl_link_cover.pixmap().isNull(), \
        "stale link cover overwrote the no-cover item hint"
    assert "没有返回封面" in win.lbl_link_cover.text()

    print("GUI_V607_PREVIEW_OK cached=ok remote=ok fail_text=ok local_fallback=ok checkbox_alternate=ok real_click=ok same_cover_switch=ok same_thumb_switch=ok failure_hint_restore=ok cover_fail_no_retry=ok multi_select_cancel_cover=ok no_cover_click_cancel_cover=ok")
finally:
    core.fetch_link_cover = _orig_fetch
    core.make_video_thumbnail = _orig_thumb
    win.hide()
    try:
        win.close()
    except Exception:
        pass
