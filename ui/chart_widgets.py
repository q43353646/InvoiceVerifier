from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


def _draw_floating_card(
    painter: QPainter,
    canvas_w: int,
    canvas_h: int,
    anchor: QPointF,
    title: str,
    rows: List[Tuple[str, str, str]],  # (dot_color, label, value)
) -> None:
    """在图表画布内自绘浅色圆角悬浮数据卡，彻底规避 Windows 深色模式系统 Tooltip 变黑框。"""
    title_font = QFont("Microsoft YaHei", 9, QFont.Bold)
    body_font = QFont("Microsoft YaHei", 9)
    fm_t = QFontMetrics(title_font)
    fm_b = QFontMetrics(body_font)

    pad_x, pad_y = 12, 9
    row_h = 19
    max_w = fm_t.horizontalAdvance(title)
    for _c, lbl, val in rows:
        rw = 14 + fm_b.horizontalAdvance(lbl) + 14 + fm_b.horizontalAdvance(val)
        max_w = max(max_w, rw)

    card_w = max(148, max_w + pad_x * 2)
    card_h = pad_y * 2 + 20 + len(rows) * row_h

    tx = anchor.x() + 14
    if tx + card_w > canvas_w - 8:
        tx = anchor.x() - card_w - 14
    tx = max(8.0, min(tx, canvas_w - card_w - 8.0))

    ty = anchor.y() - card_h / 2.0
    ty = max(8.0, min(ty, canvas_h - card_h - 8.0))

    rect = QRectF(tx, ty, card_w, card_h)
    # 轻柔底影
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(15, 23, 42, 24))
    painter.drawRoundedRect(rect.translated(0, 3), 8, 8)
    # 白底卡片 + 柔和灰边框
    painter.setBrush(QColor("#FFFFFF"))
    painter.setPen(QPen(QColor("#CBD5E1"), 1.0))
    painter.drawRoundedRect(rect, 8, 8)

    painter.setFont(title_font)
    painter.setPen(QColor("#0F172A"))
    painter.drawText(QRectF(tx + pad_x, ty + pad_y, card_w - pad_x * 2, 18), Qt.AlignVCenter | Qt.AlignLeft, title)

    painter.setFont(body_font)
    y_cur = ty + pad_y + 22
    for dot_color, lbl, val in rows:
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(dot_color))
        painter.drawEllipse(QPointF(tx + pad_x + 4, y_cur + row_h / 2.0), 3.5, 3.5)
        painter.setPen(QColor("#475569"))
        painter.drawText(QRectF(tx + pad_x + 14, y_cur, card_w - pad_x * 2 - 14, row_h), Qt.AlignVCenter | Qt.AlignLeft, lbl)
        painter.setPen(QColor("#0F172A"))
        painter.drawText(QRectF(tx + pad_x, y_cur, card_w - pad_x * 2, row_h), Qt.AlignVCenter | Qt.AlignRight, val)
        y_cur += row_h


def _format_money_short(value: float) -> str:
    val = float(value or 0.0)
    if abs(val) >= 10000:
        return f"¥{val / 10000:.1f}万"
    if abs(val) >= 1000:
        return f"¥{val / 1000:.1f}k"
    return f"¥{val:.0f}"


class AmountCountTrendChart(QWidget):
    """纯 QPainter 自绘双轴趋势图：绿色圆角柱表示核验有效金额，蓝色平滑折线表示去重张数。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._points: List[Dict[str, Any]] = []
        self._granularity: str = "day"
        self._hover_idx: int = -1
        self._hover_pos: QPointF = QPointF()
        self._bar_rects: List[QRectF] = []
        self._line_pts: List[QPointF] = []
        self.setMouseTracking(True)
        self.setMinimumHeight(232)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_data(self, points: List[Dict[str, Any]], granularity: str = "day") -> None:
        self._points = list(points or [])
        self._granularity = granularity
        self._hover_idx = -1
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if not self._points or not self._bar_rects:
            return
        pos = event.position()
        self._hover_pos = pos
        hit = -1
        for i, rect in enumerate(self._bar_rects):
            band = QRectF(rect.left() - 10, 28, rect.width() + 20, max(10, self.height() - 56))
            if band.contains(pos):
                hit = i
                break
        if hit != self._hover_idx or hit >= 0:
            self._hover_idx = hit
            self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))

        w = self.width()
        h = self.height()
        self._bar_rects = []
        self._line_pts = []

        # 顶部图例
        legend_font = QFont("Microsoft YaHei", 9)
        painter.setFont(legend_font)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#10B981"))
        painter.drawRoundedRect(QRectF(w - 236, 8, 10, 10), 2, 2)
        painter.setPen(QColor("#64748B"))
        painter.drawText(QRectF(w - 222, 4, 96, 18), Qt.AlignVCenter | Qt.AlignLeft, "有效金额（柱）")

        painter.setPen(QPen(QColor("#2563EB"), 2))
        painter.drawLine(QPointF(w - 118, 13), QPointF(w - 104, 13))
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QPointF(w - 111, 13), 3.0, 3.0)
        painter.setPen(QColor("#64748B"))
        painter.drawText(QRectF(w - 98, 4, 92, 18), Qt.AlignVCenter | Qt.AlignLeft, "张数（折线）")

        if not self._points:
            painter.setPen(QColor("#94A3B8"))
            painter.setFont(QFont("Microsoft YaHei", 10))
            painter.drawText(self.rect(), Qt.AlignCenter, "当前日期范围内暂无查验趋势数据")
            painter.end()
            return

        left_pad = 60.0
        right_pad = 42.0
        top_pad = 34.0
        bottom_pad = 34.0
        plot_w = max(40.0, w - left_pad - right_pad)
        plot_h = max(40.0, h - top_pad - bottom_pad)
        plot_rect = QRectF(left_pad, top_pad, plot_w, plot_h)

        max_amt = max((float(p.get("amount", 0.0)) for p in self._points), default=0.0)
        max_amt = max(max_amt * 1.15, 100.0)
        max_cnt = max((int(p.get("count", 0)) for p in self._points), default=0)
        max_cnt = max(int(math.ceil(max_cnt * 1.2)), 4)

        axis_font = QFont("Microsoft YaHei", 8)
        painter.setFont(axis_font)
        grid_steps = 4
        for step in range(grid_steps + 1):
            frac = step / grid_steps
            y = plot_rect.bottom() - frac * plot_h
            pen = QPen(QColor("#E2E8F0") if step > 0 else QColor("#CBD5E1"), 1)
            if step > 0:
                pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(plot_rect.left(), y), QPointF(plot_rect.right(), y))

            painter.setPen(QColor("#94A3B8"))
            amt_val = max_amt * frac
            painter.drawText(
                QRectF(2, y - 9, left_pad - 8, 18),
                Qt.AlignRight | Qt.AlignVCenter,
                _format_money_short(amt_val),
            )
            cnt_val = int(round(max_cnt * frac))
            painter.drawText(
                QRectF(plot_rect.right() + 6, y - 9, right_pad - 8, 18),
                Qt.AlignLeft | Qt.AlignVCenter,
                f"{cnt_val}",
            )

        n = len(self._points)
        slot_w = plot_w / max(1, n)
        bar_w = max(8.0, min(32.0, slot_w * 0.52))

        # 1. 画悬停高亮列背景与绿色圆角柱
        for i, pt in enumerate(self._points):
            cx = plot_rect.left() + (i + 0.5) * slot_w
            amt = max(0.0, float(pt.get("amount", 0.0)))
            cnt = max(0, int(pt.get("count", 0)))

            if i == self._hover_idx:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(236, 253, 245, 160))
                painter.drawRoundedRect(
                    QRectF(cx - slot_w * 0.46, plot_rect.top(), slot_w * 0.92, plot_h),
                    6,
                    6,
                )

            bar_h = (amt / max_amt) * plot_h if max_amt > 0 else 0.0
            if amt > 0:
                bar_h = max(3.0, bar_h)
            bar_rect = QRectF(cx - bar_w / 2.0, plot_rect.bottom() - bar_h, bar_w, bar_h)
            self._bar_rects.append(bar_rect)

            if bar_h > 0:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#059669" if i == self._hover_idx else "#10B981"))
                path = QPainterPath()
                r = min(5.0, bar_w / 2.0, bar_h)
                path.moveTo(bar_rect.left(), bar_rect.bottom())
                path.lineTo(bar_rect.left(), bar_rect.top() + r)
                path.quadTo(bar_rect.left(), bar_rect.top(), bar_rect.left() + r, bar_rect.top())
                path.lineTo(bar_rect.right() - r, bar_rect.top())
                path.quadTo(bar_rect.right(), bar_rect.top(), bar_rect.right(), bar_rect.top() + r)
                path.lineTo(bar_rect.right(), bar_rect.bottom())
                path.closeSubpath()
                painter.drawPath(path)

            ly = plot_rect.bottom() - (cnt / max_cnt) * plot_h
            self._line_pts.append(QPointF(cx, ly))

        # 2. 画蓝色平滑折线与节点
        if len(self._line_pts) >= 2:
            line_path = QPainterPath(self._line_pts[0])
            for i in range(1, len(self._line_pts)):
                p0 = self._line_pts[i - 1]
                p1 = self._line_pts[i]
                mid_x = (p0.x() + p1.x()) / 2.0
                line_path.cubicTo(QPointF(mid_x, p0.y()), QPointF(mid_x, p1.y()), p1)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor("#2563EB"), 2.2))
            painter.drawPath(line_path)

        for i, lpt in enumerate(self._line_pts):
            rad = 4.5 if i == self._hover_idx else 3.2
            painter.setPen(QPen(QColor("#2563EB"), 2.0))
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(lpt, rad, rad)

        # 3. X 轴标签（自动稀疏避免文字重叠）
        painter.setPen(QColor("#64748B"))
        painter.setFont(axis_font)
        max_labels = max(2, int(plot_w // 58))
        step = max(1, int(math.ceil(n / max_labels)))
        for i, pt in enumerate(self._points):
            if i % step != 0 and i != n - 1:
                continue
            cx = plot_rect.left() + (i + 0.5) * slot_w
            raw_lbl = str(pt.get("label") or "")
            short_lbl = raw_lbl[5:] if (self._granularity == "day" and len(raw_lbl) == 10) else raw_lbl
            painter.drawText(
                QRectF(cx - 28, plot_rect.bottom() + 6, 56, 20),
                Qt.AlignCenter,
                short_lbl,
            )

        # 4. 画布内自绘浅色圆角悬浮数据气泡（告别深色模式黑方框）
        if 0 <= self._hover_idx < len(self._points):
            pt = self._points[self._hover_idx]
            anchor = self._line_pts[self._hover_idx] if self._hover_idx < len(self._line_pts) else self._hover_pos
            _draw_floating_card(
                painter,
                w,
                h,
                anchor,
                str(pt.get("label") or ""),
                [
                    ("#10B981", "核验有效金额", f"¥{float(pt.get('amount', 0.0)):,.2f}"),
                    ("#2563EB", "去重发票张数", f"{int(pt.get('count', 0))} 张"),
                ],
            )

        painter.end()


class StatusDonutChart(QWidget):
    """纯 QPainter 自绘发票状态分布环形图（中心展示查验一致率，下方展示图例）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: List[Dict[str, Any]] = []
        self._match_rate: float = 0.0
        self._total: int = 0
        self._hover_idx: int = -1
        self._hover_pos: QPointF = QPointF()
        self._slices: List[Tuple[float, float, int]] = []
        self._ring_center = QPointF(0, 0)
        self._outer_r = 0.0
        self._inner_r = 0.0
        self.setMouseTracking(True)
        self.setMinimumHeight(242)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_data(self, items: List[Dict[str, Any]], match_rate: float, total: int) -> None:
        self._items = list(items or [])
        self._match_rate = float(match_rate or 0.0)
        self._total = int(total or 0)
        self._hover_idx = -1
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._total <= 0 or not self._slices:
            return
        pos = event.position()
        self._hover_pos = pos
        dx = pos.x() - self._ring_center.x()
        dy = -(pos.y() - self._ring_center.y())
        dist = math.hypot(dx, dy)
        hit = -1
        if self._inner_r <= dist <= self._outer_r + 6:
            ang = (math.degrees(math.atan2(dy, dx)) + 360.0) % 360.0
            cw_from_top = (90.0 - ang + 360.0) % 360.0
            for start_cw, span_cw, idx in self._slices:
                if start_cw <= cw_from_top <= start_cw + span_cw:
                    hit = idx
                    break
        if hit != self._hover_idx or hit >= 0:
            self._hover_idx = hit
            self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))

        w = self.width()
        h = self.height()
        legend_h = 82
        ring_area_h = max(110, h - legend_h)
        diameter = min(w - 40, ring_area_h - 16, 158)
        outer_r = diameter / 2.0
        thickness = max(16.0, diameter * 0.17)
        inner_r = max(10.0, outer_r - thickness)

        cx = w / 2.0
        cy = ring_area_h / 2.0 + 4.0
        self._ring_center = QPointF(cx, cy)
        self._outer_r = outer_r
        self._inner_r = inner_r
        self._slices = []

        arc_rect = QRectF(cx - outer_r + thickness / 2.0, cy - outer_r + thickness / 2.0, diameter - thickness, diameter - thickness)

        if self._total <= 0:
            pen = QPen(QColor("#E2E8F0"), thickness)
            pen.setCapStyle(Qt.FlatCap)
            painter.setPen(pen)
            painter.drawArc(arc_rect, 0, 360 * 16)
            painter.setPen(QColor("#94A3B8"))
            painter.setFont(QFont("Microsoft YaHei", 13, QFont.Bold))
            painter.drawText(QRectF(cx - 50, cy - 18, 100, 24), Qt.AlignCenter, "--")
            painter.setFont(QFont("Microsoft YaHei", 8.5))
            painter.drawText(QRectF(cx - 50, cy + 4, 100, 18), Qt.AlignCenter, "暂无数据")
        else:
            start_cw = 0.0
            for idx, it in enumerate(self._items):
                cnt = int(it.get("count", 0))
                if cnt <= 0:
                    continue
                span_cw = (cnt / self._total) * 360.0
                self._slices.append((start_cw, span_cw, idx))
                pen_w = thickness + (4.0 if idx == self._hover_idx else 0.0)
                pen = QPen(QColor(it.get("color", "#94A3B8")), pen_w)
                pen.setCapStyle(Qt.FlatCap)
                painter.setPen(pen)
                qt_start = int(round((90.0 - start_cw) * 16))
                qt_span = -int(round(span_cw * 16))
                painter.drawArc(arc_rect, qt_start, qt_span)
                start_cw += span_cw

            painter.setPen(QColor("#0F172A"))
            painter.setFont(QFont("Microsoft YaHei", 15, QFont.Bold))
            painter.drawText(QRectF(cx - 52, cy - 18, 104, 24), Qt.AlignCenter, f"{self._match_rate:.1f}%")
            painter.setPen(QColor("#64748B"))
            painter.setFont(QFont("Microsoft YaHei", 8.5))
            painter.drawText(QRectF(cx - 52, cy + 6, 104, 18), Qt.AlignCenter, "查验一致率")

        # 底部图例
        ly = ring_area_h + 6
        leg_font = QFont("Microsoft YaHei", 9)
        painter.setFont(leg_font)
        for idx, it in enumerate(self._items[:4]):
            y = ly + idx * 17
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(it.get("color", "#94A3B8")))
            painter.drawEllipse(QPointF(16, y + 7), 4.0, 4.0)
            painter.setPen(QColor("#334155"))
            painter.drawText(QRectF(26, y, w - 120, 16), Qt.AlignVCenter | Qt.AlignLeft, str(it.get("label", "")))
            painter.setPen(QColor("#64748B"))
            val_txt = f"{int(it.get('count', 0))}张 ({float(it.get('ratio', 0.0)):.1f}%)"
            painter.drawText(QRectF(w - 104, y, 94, 16), Qt.AlignVCenter | Qt.AlignRight, val_txt)

        if 0 <= self._hover_idx < len(self._items):
            it = self._items[self._hover_idx]
            _draw_floating_card(
                painter,
                w,
                h,
                self._hover_pos,
                str(it.get("label") or ""),
                [
                    (
                        str(it.get("color", "#94A3B8")),
                        f"{int(it.get('count', 0))} 张",
                        f"{float(it.get('ratio', 0.0)):.1f}%",
                    )
                ],
            )

        painter.end()


class _ProgressBarPaint(QWidget):
    """轻量单条圆角进度条（纯 QPainter，避免 QProgressBar QSS 冲突）。"""

    def __init__(self, ratio: float, color: str, parent=None) -> None:
        super().__init__(parent)
        self._ratio = max(0.0, min(100.0, float(ratio)))
        self._color = QColor(color)
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(0, 0, self.width(), self.height())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#F1F5F9"))
        painter.drawRoundedRect(r, 4, 4)
        fill_w = (self._ratio / 100.0) * self.width()
        if fill_w > 0:
            fill_w = max(6.0, fill_w)
            painter.setBrush(self._color)
            painter.drawRoundedRect(QRectF(0, 0, min(fill_w, self.width()), self.height()), 4, 4)
        painter.end()


class HorizontalBarListWidget(QWidget):
    """通用横向进度条 / 排行榜卡片内容区（支持滚动与悬停完整名称）。"""

    _PALETTE = ("#10B981", "#2563EB", "#0EA5E9", "#8B5CF6", "#F59E0B", "#EC4899")

    def __init__(self, empty_text: str = "暂无数据", parent=None) -> None:
        super().__init__(parent)
        self._empty_text = empty_text
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self._body = QWidget()
        self._body.setStyleSheet(".QWidget { background: transparent; }")
        self._vbox = QVBoxLayout(self._body)
        self._vbox.setContentsMargins(2, 2, 6, 2)
        self._vbox.setSpacing(10)
        self._scroll.setWidget(self._body)
        root.addWidget(self._scroll)

    def _clear(self) -> None:
        while self._vbox.count():
            item = self._vbox.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def set_type_items(self, items: List[Dict[str, Any]]) -> None:
        self._clear()
        if not items:
            lbl = QLabel(self._empty_text)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet("color: #94A3B8; font-size: 12.5px; padding: 32px 0px; background: transparent;")
            self._vbox.addWidget(lbl)
            self._vbox.addStretch(1)
            return

        for idx, it in enumerate(items):
            row_w = QWidget()
            row_w.setStyleSheet(".QWidget { background: transparent; }")
            lay = QVBoxLayout(row_w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(4)

            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            lbl_name = QLabel(str(it.get("label", "")))
            lbl_name.setStyleSheet("color: #1E293B; font-size: 12.5px; font-weight: 600; background: transparent;")
            lbl_val = QLabel(f"{int(it.get('count', 0))} 张  ·  {float(it.get('ratio', 0.0)):.1f}%")
            lbl_val.setStyleSheet("color: #64748B; font-size: 12px; background: transparent;")
            head.addWidget(lbl_name)
            head.addStretch(1)
            head.addWidget(lbl_val)
            lay.addLayout(head)

            color = self._PALETTE[idx % len(self._PALETTE)]
            bar = _ProgressBarPaint(float(it.get("ratio", 0.0)), color)
            bar.setToolTip(f"{it.get('label', '')}：{int(it.get('count', 0))} 张（{float(it.get('ratio', 0.0)):.1f}%）")
            lay.addWidget(bar)
            self._vbox.addWidget(row_w)
        self._vbox.addStretch(1)

    def set_seller_items(self, items: List[Dict[str, Any]]) -> None:
        self._clear()
        if not items:
            lbl = QLabel(self._empty_text)
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet("color: #94A3B8; font-size: 12.5px; padding: 32px 0px; background: transparent;")
            self._vbox.addWidget(lbl)
            self._vbox.addStretch(1)
            return

        for idx, it in enumerate(items, start=1):
            row_w = QWidget()
            row_w.setStyleSheet(".QWidget { background: transparent; }")
            lay = QVBoxLayout(row_w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(4)

            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(6)

            badge = QLabel(str(idx))
            badge.setFixedSize(20, 20)
            badge.setAlignment(Qt.AlignCenter)
            if idx <= 3:
                badge.setStyleSheet(
                    "background-color:#ECFDF5; color:#059669; border-radius:10px; font-size:11px; font-weight:700;"
                )
            else:
                badge.setStyleSheet(
                    "background-color:#F1F5F9; color:#64748B; border-radius:10px; font-size:11px; font-weight:600;"
                )
            head.addWidget(badge)

            name = str(it.get("seller_name", ""))
            lbl_name = QLabel(name)
            lbl_name.setObjectName("SellerRankName")
            lbl_name.setToolTip(name)
            lbl_name.setStyleSheet("QLabel#SellerRankName { color: #1E293B; font-size: 12.5px; font-weight: 500; background: transparent; }")
            lbl_name.setMinimumWidth(80)
            head.addWidget(lbl_name, 1)

            amt = float(it.get("amount", 0.0))
            cnt = int(it.get("count", 0))
            lbl_val = QLabel(f"¥{amt:,.2f} · {cnt}张")
            lbl_val.setStyleSheet("color: #0F172A; font-size: 12px; font-weight: 600; background: transparent;")
            head.addWidget(lbl_val)
            lay.addLayout(head)

            bar = _ProgressBarPaint(float(it.get("ratio", 0.0)), "#10B981" if idx <= 3 else "#60A5FA")
            bar.setToolTip(f"{name}\n有效金额：¥{amt:,.2f}\n去重张数：{cnt} 张")
            lay.addWidget(bar)
            self._vbox.addWidget(row_w)
        self._vbox.addStretch(1)


class DualRatioBar(QWidget):
    """底部查验效能条中的双色比例进度条（平台导入 vs 表单输入）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._left_ratio = 0.0
        self._right_ratio = 0.0
        self.setFixedSize(130, 10)

    def set_ratios(self, import_ratio: float, form_ratio: float, import_count: int = 0, form_count: int = 0) -> None:
        self._left_ratio = max(0.0, min(100.0, float(import_ratio)))
        self._right_ratio = max(0.0, min(100.0, float(form_ratio)))
        self.setToolTip(
            f"平台导入：{import_count} 次（{self._left_ratio:.1f}%）\n"
            f"表单输入：{form_count} 次（{self._right_ratio:.1f}%）"
        )
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#E2E8F0"))
        painter.drawRoundedRect(QRectF(0, 0, w, h), 5, 5)

        total = self._left_ratio + self._right_ratio
        if total > 0:
            left_w = (self._left_ratio / total) * w
            if left_w > 0:
                painter.setBrush(QColor("#2563EB"))
                painter.drawRoundedRect(QRectF(0, 0, max(5.0, left_w), h), 5, 5)
            right_w = w - left_w
            if right_w > 0:
                painter.setBrush(QColor("#10B981"))
                painter.drawRoundedRect(QRectF(left_w, 0, max(5.0, right_w), h), 5, 5)
        painter.end()
