from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.history_store import HistoryStore
from ui.chart_widgets import (
    AmountCountTrendChart,
    DualRatioBar,
    HorizontalBarListWidget,
    StatusDonutChart,
)
from ui.date_range_bar import DateRangeBar


def _format_saved_duration(seconds: float) -> str:
    sec = int(round(max(0.0, float(seconds or 0.0))))
    if sec >= 3600:
        return f"{sec / 3600.0:.1f} 小时"
    if sec >= 60:
        mins, rem = divmod(sec, 60)
        return f"{mins} 分 {rem} 秒" if rem else f"{mins} 分钟"
    return f"{sec} 秒"


class AnalyticsPage(QWidget):
    """「统计分析」财务仪表盘 + 查验效能概览页面（纯 QPainter 自绘图表）。"""

    jump_to_duplicate_history = Signal(str, str, str, str)  # (date_field, start_date, end_date, preset_key)

    def __init__(self, history_store: HistoryStore, parent=None) -> None:
        super().__init__(parent)
        self.history_store = history_store
        self._date_field: str = "verify_time"

        self._build_ui()
        self.refresh_data()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        # 1. 顶部范围控制条
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        lbl_title = QLabel("统计分析")
        lbl_title.setObjectName("PageTitle")
        top_bar.addWidget(lbl_title)
        top_bar.addSpacing(6)

        field_wrap = QWidget()
        field_wrap.setObjectName("FilterGroup")
        flay = QHBoxLayout(field_wrap)
        flay.setContentsMargins(3, 3, 3, 3)
        flay.setSpacing(2)
        self._field_group = QButtonGroup(self)
        self._field_group.setExclusive(True)
        for label, key in (("按查验日期", "verify_time"), ("按开票日期", "issue_date")):
            b = QPushButton(label)
            b.setObjectName("FilterPill")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            if key == "verify_time":
                b.setChecked(True)
            b.clicked.connect(lambda _=False, k=key: self._set_date_field(k))
            self._field_group.addButton(b)
            flay.addWidget(b)
        top_bar.addWidget(field_wrap)

        # 统一快捷日期条（今天 / 本周 / 本月 / 本年 / 全部，无自定义按钮，手动改日期自动取消快捷选中）
        self.date_bar = DateRangeBar(default_preset="all", parent=self)
        self.date_bar.range_changed.connect(lambda _s, _e: self.refresh_data())
        top_bar.addWidget(self.date_bar)
        top_bar.addStretch(1)

        self.lbl_dedup_hint = QLabel("已按当前范围发票号码去重 · 共 0 张")
        self.lbl_dedup_hint.setObjectName("MutedHint")
        top_bar.addWidget(self.lbl_dedup_hint)
        outer.addLayout(top_bar)

        # 可滚动主体容器
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        body = QWidget()
        body.setStyleSheet(".QWidget { background: transparent; }")
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(0, 2, 4, 4)
        body_lay.setSpacing(12)

        # 第一层 · 4 张财务核心 KPI 卡片
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)

        self.kpi_amount_val, self.kpi_amount_sub, card_amt = self._make_kpi_card(
            "核验有效总金额", "¥0.00", "去重后「查验一致」发票价税合计", "#059669"
        )
        self.kpi_count_val, self.kpi_count_sub, card_cnt = self._make_kpi_card(
            "唯一发票总数", "0 张", "查验一致率 0.0%", "#0F172A"
        )
        self.kpi_abn_val, self.kpi_abn_sub, card_abn = self._make_kpi_card(
            "异常票拦截", "0 张", "作废 0 · 红冲 0 · 查无此票 0", "#0F172A"
        )
        self.kpi_dup_val, self.kpi_dup_sub, card_dup = self._make_kpi_card(
            "重复查验预警", "0 次", "全库出现 ≥2 次的发票流水", "#0F172A", with_dup_link=True
        )
        for c in (card_amt, card_cnt, card_abn, card_dup):
            kpi_row.addWidget(c, 1)
        body_lay.addLayout(kpi_row)

        # 第二层 · 财务图表区（65% 趋势图 + 35% 环形图）
        charts_row = QHBoxLayout()
        charts_row.setSpacing(12)

        trend_card = QFrame()
        trend_card.setObjectName("Card")
        t_lay = QVBoxLayout(trend_card)
        t_lay.setContentsMargins(16, 12, 16, 12)
        t_lay.setSpacing(6)
        t_head = QHBoxLayout()
        lbl_t_title = QLabel("核验金额与张数趋势")
        lbl_t_title.setObjectName("CardTitle")
        self.lbl_trend_gran = QLabel("按日聚合")
        self.lbl_trend_gran.setObjectName("MutedHint")
        t_head.addWidget(lbl_t_title)
        t_head.addStretch(1)
        t_head.addWidget(self.lbl_trend_gran)
        t_lay.addLayout(t_head)
        self.trend_chart = AmountCountTrendChart()
        t_lay.addWidget(self.trend_chart, 1)

        donut_card = QFrame()
        donut_card.setObjectName("Card")
        d_lay = QVBoxLayout(donut_card)
        d_lay.setContentsMargins(16, 12, 16, 12)
        d_lay.setSpacing(6)
        lbl_d_title = QLabel("发票状态分布")
        lbl_d_title.setObjectName("CardTitle")
        d_lay.addWidget(lbl_d_title)
        self.donut_chart = StatusDonutChart()
        d_lay.addWidget(self.donut_chart, 1)

        charts_row.addWidget(trend_card, 65)
        charts_row.addWidget(donut_card, 35)
        body_lay.addLayout(charts_row)

        # 第三层 · 分布与排行（50% 票种占比 + 50% 高频销售方 Top 10）
        dist_row = QHBoxLayout()
        dist_row.setSpacing(12)

        type_card = QFrame()
        type_card.setObjectName("Card")
        type_card.setMinimumHeight(190)
        ty_lay = QVBoxLayout(type_card)
        ty_lay.setContentsMargins(16, 12, 16, 12)
        ty_lay.setSpacing(8)
        lbl_ty = QLabel("发票类型占比")
        lbl_ty.setObjectName("CardTitle")
        ty_lay.addWidget(lbl_ty)
        self.type_list = HorizontalBarListWidget("当前范围暂无发票类型分布")
        ty_lay.addWidget(self.type_list, 1)

        seller_card = QFrame()
        seller_card.setObjectName("Card")
        seller_card.setMinimumHeight(190)
        sl_lay = QVBoxLayout(seller_card)
        sl_lay.setContentsMargins(16, 12, 16, 12)
        sl_lay.setSpacing(8)
        lbl_sl = QLabel("高频销售方 Top 10")
        lbl_sl.setObjectName("CardTitle")
        sl_lay.addWidget(lbl_sl)
        self.seller_list = HorizontalBarListWidget("当前范围暂无销售方排行数据")
        sl_lay.addWidget(self.seller_list, 1)

        dist_row.addWidget(type_card, 1)
        dist_row.addWidget(seller_card, 1)
        body_lay.addLayout(dist_row)

        # 第四层 · 底部轻量条 · 查验效能概览
        eff_card = QFrame()
        eff_card.setObjectName("Card")
        eff_lay = QHBoxLayout(eff_card)
        eff_lay.setContentsMargins(16, 11, 16, 11)
        eff_lay.setSpacing(16)

        lbl_eff_tag = QLabel("查验效能概览")
        lbl_eff_tag.setStyleSheet("color:#0F172A; font-size:12.5px; font-weight:700; background:transparent;")
        eff_lay.addWidget(lbl_eff_tag)

        self.lbl_eff_success = QLabel("查验成功率：0.0% (0/0次)")
        self.lbl_eff_elapsed = QLabel("平均耗时：0.0s")
        self.lbl_eff_saved = QLabel("累计节省：0 秒")
        for idx_lb, lb in enumerate((self.lbl_eff_success, self.lbl_eff_elapsed, self.lbl_eff_saved)):
            lb.setObjectName(f"EffMetric_{idx_lb}")
            lb.setStyleSheet(f"QLabel#EffMetric_{idx_lb} {{ color:#334155; font-size:12px; font-weight:500; background:transparent; }}")
            eff_lay.addWidget(lb)

        method_box = QHBoxLayout()
        method_box.setSpacing(6)
        self.lbl_eff_method = QLabel("导入 0% / 表单 0%")
        self.lbl_eff_method.setStyleSheet("color:#475569; font-size:12px; background:transparent;")
        self.dual_ratio_bar = DualRatioBar()
        method_box.addWidget(self.lbl_eff_method)
        method_box.addWidget(self.dual_ratio_bar)
        eff_lay.addLayout(method_box)

        eff_lay.addStretch(1)

        self.lbl_non_invoice = QLabel("跳过非发票 0 份")
        self.lbl_non_invoice.setStyleSheet(
            "background-color:#F1F5F9; color:#64748B; border:1px solid #E2E8F0; "
            "border-radius:8px; padding:2px 9px; font-size:11.5px; font-weight:600;"
        )
        eff_lay.addWidget(self.lbl_non_invoice)
        body_lay.addWidget(eff_card)

        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

    def _make_kpi_card(
        self,
        title: str,
        value: str,
        subtitle: str,
        value_color: str,
        with_dup_link: bool = False,
    ) -> tuple[QLabel, QLabel, QFrame]:
        card = QFrame()
        card.setObjectName("Card")
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        lbl_t = QLabel(title)
        lbl_t.setStyleSheet("color:#64748B; font-size:12px; font-weight:600; background:transparent;")
        head.addWidget(lbl_t)
        head.addStretch(1)
        if with_dup_link:
            self.btn_goto_dup = QPushButton("去历史查看 →")
            self.btn_goto_dup.setObjectName("InlineLinkBtn")
            self.btn_goto_dup.setCursor(Qt.PointingHandCursor)
            self.btn_goto_dup.clicked.connect(self._on_jump_to_dup)
            head.addWidget(self.btn_goto_dup)
        lay.addLayout(head)

        lbl_v = QLabel(value)
        lbl_v.setStyleSheet(
            f"color:{value_color}; font-size:22px; font-weight:700; background:transparent;"
        )
        lay.addWidget(lbl_v)

        lbl_s = QLabel(subtitle)
        lbl_s.setStyleSheet("color:#64748B; font-size:11.5px; background:transparent;")
        lay.addWidget(lbl_s)
        return lbl_v, lbl_s, card

    def _set_date_field(self, field_key: str) -> None:
        self._date_field = field_key
        self.refresh_data()

    def _on_jump_to_dup(self) -> None:
        start_d, end_d = self.date_bar.current_bounds()
        preset_key = self.date_bar.active_preset or ""
        self.jump_to_duplicate_history.emit(self._date_field, start_d, end_d, preset_key)

    def refresh_data(self) -> None:
        start_d, end_d = self.date_bar.current_bounds()
        data = self.history_store.get_analytics(
            date_field=self._date_field,
            start_date=start_d,
            end_date=end_d,
        )

        uniq_n = int(data["unique_invoice_count"])
        self.lbl_dedup_hint.setText(f"已按当前范围发票号码去重 · 共 {uniq_n} 张")

        self.kpi_amount_val.setText(f"¥{float(data['valid_total_amount']):,.2f}")
        self.kpi_amount_sub.setText(f"去重后查验一致 {int(data['match_count'])} 张")

        self.kpi_count_val.setText(f"{uniq_n} 张")
        self.kpi_count_sub.setText(f"查验一致率 {float(data['match_rate']):.1f}%")

        abn = int(data["abnormal_total"])
        self.kpi_abn_val.setText(f"{abn} 张")
        abn_color = "#DC2626" if abn > 0 else "#0F172A"
        self.kpi_abn_val.setStyleSheet(
            f"color:{abn_color}; font-size:22px; font-weight:700; background:transparent;"
        )
        self.kpi_abn_sub.setText(
            f"作废 {int(data['void_count'])} · 红冲 {int(data['red_count'])} · 查无此票 {int(data['mismatch_count'])}"
        )

        dup_n = int(data["dup_warning_count"])
        self.kpi_dup_val.setText(f"{dup_n} 次")
        dup_color = "#D97706" if dup_n > 0 else "#0F172A"
        self.kpi_dup_val.setStyleSheet(
            f"color:{dup_color}; font-size:22px; font-weight:700; background:transparent;"
        )
        self.kpi_dup_sub.setText("当前范围涉及重复查验流水" if dup_n > 0 else "当前范围未发现重复查验")

        self.lbl_trend_gran.setText("按月聚合" if data["granularity"] == "month" else "按日聚合")
        self.trend_chart.set_data(data["trend_points"], granularity=data["granularity"])
        self.donut_chart.set_data(
            data["status_distribution"],
            match_rate=float(data["match_rate"]),
            total=uniq_n,
        )

        self.type_list.set_type_items(data["type_distribution"])
        self.seller_list.set_seller_items(data["top_sellers"])

        total_runs = int(data.get("total_runs", 0))
        success_runs = int(data.get("success_runs", 0))
        self.lbl_eff_success.setText(
            f"查验成功率：{float(data['success_rate']):.1f}% ({success_runs}/{total_runs}次)"
        )
        self.lbl_eff_success.setToolTip(
            f"按当前所选日期范围内全部有效查验流水统计（不含非发票跳过）：\n"
            f"成功 {success_runs} 次 / 共查验 {total_runs} 次"
        )
        self.lbl_eff_elapsed.setText(f"平均耗时：{float(data['avg_elapsed_sec']):.1f}s")
        self.lbl_eff_saved.setText(f"累计节省：{_format_saved_duration(float(data['saved_seconds']))}")
        self.lbl_eff_method.setText(
            f"平台导入 {float(data['import_ratio']):.0f}% / 表单 {float(data['form_ratio']):.0f}%"
        )
        self.dual_ratio_bar.set_ratios(
            float(data["import_ratio"]),
            float(data["form_ratio"]),
            import_count=int(data["import_count"]),
            form_count=int(data["form_count"]),
        )
        non_inv = int(data["non_invoice_count"])
        self.lbl_non_invoice.setText(f"跳过非发票 {non_inv} 份")
