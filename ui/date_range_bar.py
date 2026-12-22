from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, Optional, Tuple

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QTextCharFormat
from PySide6.QtWidgets import (
    QButtonGroup,
    QCalendarWidget,
    QDateEdit,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QWidget,
)


def _style_fluent_calendar(cal: QCalendarWidget) -> None:
    """将 Qt 默认复古日历美化为现代 Windows 11 浅色 Fluent 风格。"""
    cal.setObjectName("FluentCalendar")
    cal.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
    cal.setHorizontalHeaderFormat(QCalendarWidget.ShortDayNames)
    cal.setFirstDayOfWeek(Qt.Monday)
    cal.setGridVisible(False)
    cal.setNavigationBarVisible(True)
    cal.setMinimumSize(288, 256)

    # 覆盖刺眼大红周末，统一为清爽柔和浅灰，工作日为深石板色
    weekday_fmt = QTextCharFormat()
    weekday_fmt.setForeground(QBrush(QColor("#1E293B")))
    weekend_fmt = QTextCharFormat()
    weekend_fmt.setForeground(QBrush(QColor("#64748B")))
    header_fmt = QTextCharFormat()
    header_fmt.setForeground(QBrush(QColor("#64748B")))
    header_fmt.setBackground(QBrush(QColor("#FFFFFF")))
    hfont = QFont("Microsoft YaHei", 9)
    hfont.setWeight(QFont.DemiBold)
    header_fmt.setFont(hfont)
    cal.setHeaderTextFormat(header_fmt)

    for day in (Qt.Monday, Qt.Tuesday, Qt.Wednesday, Qt.Thursday, Qt.Friday):
        cal.setWeekdayTextFormat(day, weekday_fmt)
    for day in (Qt.Saturday, Qt.Sunday):
        cal.setWeekdayTextFormat(day, weekend_fmt)

    # 替换粗黑默认三角箭头为清爽现代切月符号
    prev_btn = cal.findChild(QToolButton, "qt_calendar_prevmonth")
    next_btn = cal.findChild(QToolButton, "qt_calendar_nextmonth")
    if prev_btn is not None:
        prev_btn.setIcon(prev_btn.style().standardIcon(prev_btn.style().StandardPixmap.SP_CustomBase))
        prev_btn.setText("‹")
        prev_btn.setCursor(Qt.PointingHandCursor)
    if next_btn is not None:
        next_btn.setIcon(next_btn.style().standardIcon(next_btn.style().StandardPixmap.SP_CustomBase))
        next_btn.setText("›")
        next_btn.setCursor(Qt.PointingHandCursor)
    for tb in cal.findChildren(QToolButton):
        tb.setCursor(Qt.PointingHandCursor)


def _make_fluent_date_edit(default_date: QDate, parent=None) -> QDateEdit:
    edit = QDateEdit(parent)
    edit.setObjectName("FluentDateEdit")
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy-MM-dd")
    edit.setDate(default_date)
    edit.setFixedWidth(122)
    cal = edit.calendarWidget()
    if cal is not None:
        _style_fluent_calendar(cal)
    return edit


class DateRangeBar(QWidget):
    """
    统一日期快捷筛选条（用于「查验历史」与「统计分析」）：
    - 快捷项：今天 / 本周 / 本月 / 本年 / 全部（无「自定义」按钮）；
    - 点击快捷项时自动刷新两个日期框；
    - 两个日期框始终可手动修改，一旦用户手动改动任意日期，快捷胶囊全部自动取消选中。
    """

    range_changed = Signal(str, str)  # (start_date_iso, end_date_iso); 全部时为空串 ("", "")

    PRESETS = (
        ("today", "今天"),
        ("week", "本周"),
        ("month", "本月"),
        ("year", "本年"),
        ("all", "全部"),
    )

    def __init__(self, default_preset: str = "all", parent=None) -> None:
        super().__init__(parent)
        self._active_preset: Optional[str] = default_preset
        self._syncing: bool = False

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # 快捷胶囊组
        preset_wrap = QWidget()
        preset_wrap.setObjectName("FilterGroup")
        play = QHBoxLayout(preset_wrap)
        play.setContentsMargins(3, 3, 3, 3)
        play.setSpacing(2)

        self._preset_group = QButtonGroup(self)
        self._preset_group.setExclusive(True)
        self._preset_buttons: Dict[str, QPushButton] = {}
        for key, label in self.PRESETS:
            btn = QPushButton(label)
            btn.setObjectName("FilterPill")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self.select_preset(k, emit_signal=True))
            self._preset_group.addButton(btn)
            self._preset_buttons[key] = btn
            play.addWidget(btn)
        lay.addWidget(preset_wrap)

        # 始终可手动修改的起止美化日期框
        today_q = QDate.currentDate()
        self.date_start = _make_fluent_date_edit(today_q.addMonths(-1), self)
        self.date_end = _make_fluent_date_edit(today_q, self)
        self.date_start.dateChanged.connect(self._on_user_edited_date)
        self.date_end.dateChanged.connect(self._on_user_edited_date)

        lbl_to = QLabel("至")
        lbl_to.setObjectName("MutedHint")

        lay.addWidget(self.date_start)
        lay.addWidget(lbl_to)
        lay.addWidget(self.date_end)

        self.select_preset(default_preset, emit_signal=False)

    @staticmethod
    def _compute_preset_dates(preset_key: str) -> Tuple[date, date]:
        today = date.today()
        if preset_key == "today":
            return today, today
        if preset_key == "week":
            monday = today - timedelta(days=today.weekday())
            return monday, today
        if preset_key == "month":
            return today.replace(day=1), today
        if preset_key == "year":
            return today.replace(month=1, day=1), today
        # "all"：展示近一年参考日期供随时点开手改，但实际查询返回 ("", "") 不限范围
        return today.replace(year=today.year - 1), today

    def _clear_preset_selection(self) -> None:
        self._active_preset = None
        self._preset_group.setExclusive(False)
        for btn in self._preset_buttons.values():
            btn.setChecked(False)
        self._preset_group.setExclusive(True)

    def select_preset(self, preset_key: str, *, emit_signal: bool = True) -> None:
        if preset_key not in self._preset_buttons:
            preset_key = "all"
        self._active_preset = preset_key
        self._preset_buttons[preset_key].setChecked(True)

        d_start, d_end = self._compute_preset_dates(preset_key)
        self._syncing = True
        try:
            self.date_start.setDate(QDate(d_start.year, d_start.month, d_start.day))
            self.date_end.setDate(QDate(d_end.year, d_end.month, d_end.day))
        finally:
            self._syncing = False

        if emit_signal:
            s, e = self.current_bounds()
            self.range_changed.emit(s, e)

    def _on_user_edited_date(self) -> None:
        if self._syncing:
            return
        # 用户手动修改日期后，所有快捷选项自动取消选中
        self._clear_preset_selection()
        # 若开始日期晚于结束日期，自动对齐避免无效倒挂区间
        if self.date_start.date() > self.date_end.date():
            self._syncing = True
            try:
                if self.sender() is self.date_start:
                    self.date_end.setDate(self.date_start.date())
                else:
                    self.date_start.setDate(self.date_end.date())
            finally:
                self._syncing = False
        s, e = self.current_bounds()
        self.range_changed.emit(s, e)

    def set_custom_bounds(self, start_date: str, end_date: str, *, emit_signal: bool = False) -> None:
        """外部联动同步区间：传空串切回「全部」，传具体起止日期则填框并取消快捷选中。"""
        if not start_date and not end_date:
            self.select_preset("all", emit_signal=emit_signal)
            return

        self._syncing = True
        try:
            self._clear_preset_selection()
            if start_date:
                qd_s = QDate.fromString(start_date[:10], "yyyy-MM-dd")
                if qd_s.isValid():
                    self.date_start.setDate(qd_s)
            if end_date:
                qd_e = QDate.fromString(end_date[:10], "yyyy-MM-dd")
                if qd_e.isValid():
                    self.date_end.setDate(qd_e)
        finally:
            self._syncing = False

        if emit_signal:
            s, e = self.current_bounds()
            self.range_changed.emit(s, e)

    def current_bounds(self) -> Tuple[str, str]:
        if self._active_preset == "all":
            return "", ""
        return (
            self.date_start.date().toString("yyyy-MM-dd"),
            self.date_end.date().toString("yyyy-MM-dd"),
        )

    @property
    def active_preset(self) -> Optional[str]:
        return self._active_preset
