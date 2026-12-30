# -*- coding: utf-8 -*-
"""v5.2.6 离屏 GUI 检查：帮助页全功能清单、实时搜索过滤、作者 GitHub 关注卡片回显。"""
import os
import sys
import tempfile

ROOT = tempfile.mkdtemp(prefix="vcg_v523_gui_")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["DY_DATA_DIR"] = ROOT
os.environ["DY_CAPTURE_ROOT"] = os.path.join(ROOT, "capture")
os.environ["DY_ACCOUNT_PROFILES_FILE"] = os.path.join(ROOT, "capture", "accounts.json")

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from PySide6.QtWidgets import QApplication, QPushButton, QLineEdit  # noqa: E402

import douyin_helper as ui  # noqa: E402
import app_core as core  # noqa: E402

app = QApplication(sys.argv[:1])
win = ui.MainWindow(smoke=True)
win.tabs.setCurrentWidget(win.page_info)
app.processEvents()

rows = getattr(win, "_help_rows", [])
cards = getattr(win, "_help_cards", [])
assert len(rows) >= 100, len(rows)
assert len(cards) >= 15, len(cards)
assert hasattr(win, "edt_help_search") and isinstance(win.edt_help_search, QLineEdit)
assert win.lbl_help_count.text().strip(), "count label empty"
all_visible = sum(1 for r, _ in rows if (not r.isHidden()))
assert all_visible == len(rows), (all_visible, len(rows))

# 搜索：必须按关键词收窄结果并隐藏空分区
win.edt_help_search.setText("直播 录制")
app.processEvents()
vis = sum(1 for r, _ in rows if (not r.isHidden()))
assert 0 < vis < len(rows), vis
assert any(c.isHidden() for c, _ in cards) and any(not c.isHidden() for c, _ in cards)

# 搜索无结果：全部隐藏，计数为 0
win.edt_help_search.setText("zzz_not_exist_9527")
app.processEvents()
assert sum(1 for r, _ in rows if (not r.isHidden())) == 0
assert all(c.isHidden() for c, _ in cards)
assert "0" in win.lbl_help_count.text()

# 清空恢复全部
win.edt_help_search.setText("")
app.processEvents()
assert sum(1 for r, _ in rows if (not r.isHidden())) == len(rows)

# 作者卡片与 GitHub 关注按钮已恢复
btns = [b for b in win.page_info.findChildren(QPushButton) if "666906" in b.text()]
assert btns, [b.text() for b in win.page_info.findChildren(QPushButton)]
assert "关注 GitHub" in btns[0].text()
# 29 项功能开关详解已进入帮助页
texts = "\n".join(k for _, k in rows)
for row in core.FEATURE_FLAG_HELP:
    assert row[1].lower() in texts or row[2].lower() in texts, row[0]
# 旧隐藏提示函数不再存在
assert not hasattr(win, "_adv_hint")
assert "v6.0.11" in win.lbl_help_foot.text()

for t in ("timer_status", "timer_clip", "timer_auto"):
    try:
        getattr(win, t).stop()
    except Exception:
        pass
win.hide()
win.deleteLater()
app.processEvents()
print("GUI_V523_OFFSCREEN_OK rows=%d cards=%d search_filter=ok author_card=ok flags=29" % (len(rows), len(cards)))