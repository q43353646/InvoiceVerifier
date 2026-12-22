from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.history_store import HistoryStore, export_history_to_excel
from core.models import VerifyStatus
from ui.date_range_bar import DateRangeBar
from ui.widgets import MethodTag, StatusPill, wrap_pill_widget


def _open_local_path(path_str: str, reveal_dir: bool = False) -> bool:
    p = Path(path_str)
    target = p.parent if reveal_dir else p
    if not target.exists():
        return False
    try:
        if sys.platform.startswith("win"):
            if reveal_dir and p.is_file():
                subprocess.Popen(["explorer", f"/select,{str(p)}"])
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            if reveal_dir and p.is_file():
                subprocess.Popen(["open", "-R", str(p)])
            else:
                subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
        return True
    except Exception:
        return False


def _status_pill_variant(status_val: str) -> str:
    if status_val == VerifyStatus.SUCCESS_MATCH.value:
        return "success"
    if status_val in (
        VerifyStatus.SUCCESS_VOID.value,
        VerifyStatus.SUCCESS_RED.value,
        VerifyStatus.SUCCESS_MISMATCH.value,
    ):
        return "fail"
    if status_val == VerifyStatus.NON_INVOICE.value:
        return "neutral"
    if status_val in (
        VerifyStatus.FAILED_PARSE.value,
        VerifyStatus.FAILED_VERIFY.value,
        VerifyStatus.FAILED_WEB_BUSY.value,
        VerifyStatus.RATE_LIMITED.value,
    ):
        return "amber"
    return "pending"


class _ElidedLabel(QLabel):
    """自动按可用宽度末尾省略文字的标签，保证所有行字体与字号 100% 一致且不裁半字。"""

    def __init__(self, full_text: str, parent=None) -> None:
        super().__init__(parent)
        self._full_text = full_text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(40)
        self._apply_elide()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        w = max(30, self.width() - 2)
        elided = QFontMetrics(self.font()).elidedText(self._full_text, Qt.ElideRight, w)
        super().setText(elided)


class HistoryPage(QWidget):
    """全局跨批次「查验历史」台账页面。"""

    reverify_requested = Signal(list)  # List[str] 原发票绝对路径

    def __init__(self, history_store: HistoryStore, parent=None) -> None:
        super().__init__(parent)
        self.history_store = history_store
        self._current_rows: List[Dict[str, Any]] = []
        self._row_checkboxes: Dict[int, QCheckBox] = {}
        self._page: int = 1
        self._page_size: int = 20
        self._total: int = 0
        self._date_field: str = "verify_time"

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(260)
        self._search_timer.timeout.connect(self._reset_and_refresh)

        self._build_ui()
        self.refresh_data()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 1. 顶部标题与批量操作栏
        header_row = QHBoxLayout()
        header_row.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QLabel("查验历史")
        lbl_title.setObjectName("PageTitle")
        lbl_sub = QLabel("全局跨批次查验流水台账 · 数据独立存储于本机用户目录")
        lbl_sub.setObjectName("MutedHint")
        title_col.addWidget(lbl_title)
        title_col.addWidget(lbl_sub)
        header_row.addLayout(title_col, 1)

        self.btn_reverify_sel = QPushButton("重新查验选中")
        self.btn_reverify_sel.setObjectName("ScanBtn")
        self.btn_reverify_sel.setCursor(Qt.PointingHandCursor)
        self.btn_reverify_sel.clicked.connect(self._reverify_selected)

        self.btn_export_excel = QPushButton("导出 Excel 台账")
        self.btn_export_excel.setObjectName("EmeraldBtn")
        self.btn_export_excel.setCursor(Qt.PointingHandCursor)
        self.btn_export_excel.clicked.connect(self._export_filtered_excel)

        self.btn_delete_sel = QPushButton("删除选中")
        self.btn_delete_sel.setObjectName("StopBtn")
        self.btn_delete_sel.setCursor(Qt.PointingHandCursor)
        self.btn_delete_sel.clicked.connect(self._delete_selected)

        header_row.addWidget(self.btn_reverify_sel)
        header_row.addWidget(self.btn_export_excel)
        header_row.addWidget(self.btn_delete_sel)
        root.addLayout(header_row)

        # 2. 筛选工具栏卡片
        filter_card = QFrame()
        filter_card.setObjectName("Card")
        fc_lay = QVBoxLayout(filter_card)
        fc_lay.setContentsMargins(14, 10, 14, 10)
        fc_lay.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.edit_search = QLineEdit()
        self.edit_search.setPlaceholderText("搜索文件名 / 销售方名称 / 发票号码...")
        self.edit_search.setClearButtonEnabled(True)
        self.edit_search.setMinimumWidth(240)
        self.edit_search.textChanged.connect(lambda _: self._search_timer.start())
        self.edit_search.returnPressed.connect(self._reset_and_refresh)
        row1.addWidget(self.edit_search, 1)

        self.combo_status = QComboBox()
        self.combo_status.setFixedWidth(182)
        self.combo_status.addItem("全部状态", "all")
        self.combo_status.addItem("查验一致", "match")
        self.combo_status.addItem("异常（作废/红冲/查无此票）", "abnormal")
        self.combo_status.addItem("查验失败", "failed")
        self.combo_status.addItem("非发票/未解析", "non_invoice")
        self.combo_status.currentIndexChanged.connect(self._reset_and_refresh)
        row1.addWidget(self.combo_status)

        self.btn_only_dup = QPushButton("仅看重复查验")
        self.btn_only_dup.setObjectName("DupToggleBtn")
        self.btn_only_dup.setCheckable(True)
        self.btn_only_dup.setCursor(Qt.PointingHandCursor)
        self.btn_only_dup.clicked.connect(self._reset_and_refresh)
        row1.addWidget(self.btn_only_dup)
        fc_lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)

        # 日期口径分段切换
        field_wrap = QWidget()
        field_wrap.setObjectName("FilterGroup")
        flay = QHBoxLayout(field_wrap)
        flay.setContentsMargins(3, 3, 3, 3)
        flay.setSpacing(2)
        self._field_group = QButtonGroup(self)
        self._field_group.setExclusive(True)
        self.btn_field_verify = QPushButton("按查验日期")
        self.btn_field_issue = QPushButton("按开票日期")
        for btn, key in ((self.btn_field_verify, "verify_time"), (self.btn_field_issue, "issue_date")):
            btn.setObjectName("FilterPill")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            if key == "verify_time":
                btn.setChecked(True)
            btn.clicked.connect(lambda _=False, k=key: self._set_date_field(k))
            self._field_group.addButton(btn)
            flay.addWidget(btn)
        row2.addWidget(field_wrap)

        # 统一快捷日期条（今天 / 本周 / 本月 / 本年 / 全部 + 美化日历）
        self.date_bar = DateRangeBar(default_preset="all", parent=self)
        self.date_bar.range_changed.connect(lambda _s, _e: self._reset_and_refresh())
        row2.addWidget(self.date_bar)
        row2.addStretch(1)

        self.chk_select_all = QCheckBox("全选当前页")
        self.chk_select_all.setCursor(Qt.PointingHandCursor)
        self.chk_select_all.setStyleSheet("color: #475569; font-size: 12px;")
        self.chk_select_all.stateChanged.connect(self._toggle_select_all)
        row2.addWidget(self.chk_select_all)

        fc_lay.addLayout(row2)
        root.addWidget(filter_card)

        # 3. 流水表格（第 2 列为「发票文件名称」，彻底避免重影与字号不一）
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            [
                "",
                "查验时间",
                "发票文件名称",
                "开票日期",
                "价税合计",
                "销售方名称",
                "发票类型",
                "查验方式",
                "状态",
                "操作",
            ]
        )
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignCenter)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 38)
        hdr.setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 154)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.Fixed)
        self.table.setColumnWidth(3, 92)
        hdr.setSectionResizeMode(4, QHeaderView.Fixed)
        self.table.setColumnWidth(4, 92)
        hdr.setSectionResizeMode(5, QHeaderView.Stretch)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.Fixed)
        self.table.setColumnWidth(7, 64)
        hdr.setSectionResizeMode(8, QHeaderView.Fixed)
        self.table.setColumnWidth(8, 114)
        hdr.setSectionResizeMode(9, QHeaderView.Fixed)
        self.table.setColumnWidth(9, 168)
        root.addWidget(self.table, 1)

        # 4. 底部简洁分页栏
        pager_card = QFrame()
        pager_card.setObjectName("Card")
        pl = QHBoxLayout(pager_card)
        pl.setContentsMargins(14, 8, 14, 8)
        pl.setSpacing(10)

        self.lbl_total = QLabel("共 0 条查验流水")
        self.lbl_total.setObjectName("MutedHint")
        pl.addWidget(self.lbl_total)
        pl.addStretch(1)

        self.combo_page_size = QComboBox()
        self.combo_page_size.setFixedWidth(96)
        self.combo_page_size.addItem("20 条/页", 20)
        self.combo_page_size.addItem("50 条/页", 50)
        self.combo_page_size.currentIndexChanged.connect(self._on_page_size_changed)
        pl.addWidget(self.combo_page_size)

        self.btn_prev = QPushButton("上一页")
        self.btn_prev.setObjectName("PresetBtn")
        self.btn_prev.setCursor(Qt.PointingHandCursor)
        self.btn_prev.clicked.connect(self._prev_page)

        self.lbl_page = QLabel("第 1 / 1 页")
        self.lbl_page.setStyleSheet("color: #334155; font-size: 12px; font-weight: 600;")

        self.btn_next = QPushButton("下一页")
        self.btn_next.setObjectName("PresetBtn")
        self.btn_next.setCursor(Qt.PointingHandCursor)
        self.btn_next.clicked.connect(self._next_page)

        pl.addWidget(self.btn_prev)
        pl.addWidget(self.lbl_page)
        pl.addWidget(self.btn_next)
        root.addWidget(pager_card)

    # ------------------------------------------------------------------
    # 筛选与外部联动接口
    # ------------------------------------------------------------------
    def _set_date_field(self, field_key: str) -> None:
        self._date_field = field_key
        self._reset_and_refresh()

    def apply_external_filter(
        self,
        *,
        date_field: str = "verify_time",
        start_date: str = "",
        end_date: str = "",
        only_duplicates: bool = True,
        preset_key: str | None = None,
    ) -> None:
        """供「统计分析」点击「去历史查看 ->」时同步口径、快捷项或日期区间并开启仅看重复。"""
        self._date_field = "issue_date" if date_field == "issue_date" else "verify_time"
        self.btn_field_verify.setChecked(self._date_field == "verify_time")
        self.btn_field_issue.setChecked(self._date_field == "issue_date")

        self.edit_search.clear()
        self.combo_status.setCurrentIndex(0)
        self.btn_only_dup.setChecked(bool(only_duplicates))

        if preset_key:
            self.date_bar.select_preset(preset_key, emit_signal=False)
        else:
            self.date_bar.set_custom_bounds(start_date, end_date, emit_signal=False)
        self._reset_and_refresh()

    # ------------------------------------------------------------------
    # 数据查询与表格渲染
    # ------------------------------------------------------------------
    def _reset_and_refresh(self) -> None:
        self._page = 1
        self.refresh_data()

    def _on_page_size_changed(self) -> None:
        self._page_size = int(self.combo_page_size.currentData() or 20)
        self._reset_and_refresh()

    def _prev_page(self) -> None:
        if self._page > 1:
            self._page -= 1
            self.refresh_data()

    def _next_page(self) -> None:
        max_page = max(1, (self._total + self._page_size - 1) // self._page_size)
        if self._page < max_page:
            self._page += 1
            self.refresh_data()

    def refresh_data(self) -> None:
        start_d, end_d = self.date_bar.current_bounds()
        status_key = str(self.combo_status.currentData() or "all")
        res = self.history_store.query_history(
            search=self.edit_search.text().strip(),
            date_field=self._date_field,
            start_date=start_d,
            end_date=end_d,
            status_filter=status_key,
            only_duplicates=self.btn_only_dup.isChecked(),
            page=self._page,
            page_size=self._page_size,
        )
        self._total = int(res["total"])
        self._current_rows = list(res["rows"])
        self._render_rows()
        self._sync_pager()

    def _sync_pager(self) -> None:
        max_page = max(1, (self._total + self._page_size - 1) // self._page_size)
        if self._page > max_page:
            self._page = max_page
        self.lbl_total.setText(f"共 {self._total} 条查验流水")
        self.lbl_page.setText(f"第 {self._page} / {max_page} 页")
        self.btn_prev.setEnabled(self._page > 1)
        self.btn_next.setEnabled(self._page < max_page)

    def _render_rows(self) -> None:
        self.chk_select_all.blockSignals(True)
        self.chk_select_all.setChecked(False)
        self.chk_select_all.blockSignals(False)
        self._row_checkboxes.clear()

        # 彻底清空旧单元格与旧 cellWidget，根治刷新后 QTableWidgetItem 与 QWidget 叠字重影
        self.table.clearContents()
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._current_rows))

        uniform_font = QFont("Microsoft YaHei", 10)
        uniform_font.setPixelSize(13)

        for r_idx, row in enumerate(self._current_rows):
            row_id = int(row["id"])

            # 0. 勾选框
            chk = QCheckBox()
            chk.setCursor(Qt.PointingHandCursor)
            self._row_checkboxes[row_id] = chk
            chk_wrap = QWidget()
            chk_wrap.setStyleSheet(".QWidget { background: transparent; }")
            clay = QHBoxLayout(chk_wrap)
            clay.setContentsMargins(0, 0, 0, 0)
            clay.setAlignment(Qt.AlignCenter)
            clay.addWidget(chk)
            self.table.setCellWidget(r_idx, 0, chk_wrap)

            # 1. 查验时间
            it_time = QTableWidgetItem(str(row.get("verify_time") or "-"))
            it_time.setTextAlignment(Qt.AlignCenter)
            it_time.setForeground(QColor("#475569"))
            self.table.setItem(r_idx, 1, it_time)

            # 2. 发票文件名称（严格用对象名/点类选择器隔离 QSS，绝不级联污染 QToolTip 导致黑框）
            file_name = str(row.get("file_name") or "").strip() or "-"
            inv_no = str(row.get("invoice_number") or "").strip()
            dup_n = int(row.get("dup_count") or 0)
            is_dup_group = bool(inv_no) and dup_n >= 2
            tip_text = f"文件名：{file_name}\n发票号码：{inv_no}" if inv_no else f"文件名：{file_name}"

            name_cell = QWidget()
            name_cell.setObjectName("HistNameCell")
            name_cell.setStyleSheet("QWidget#HistNameCell { background: transparent; }")
            name_cell.setToolTip(tip_text)
            nlay = QHBoxLayout(name_cell)
            nlay.setContentsMargins(6 if is_dup_group else 8, 0, 8, 0)
            nlay.setSpacing(6)

            if is_dup_group:
                grp_bar = QFrame()
                grp_bar.setObjectName("HistDupGroupBar")
                grp_bar.setFixedSize(3, 22)
                grp_bar.setStyleSheet("QFrame#HistDupGroupBar { background-color: #F59E0B; border: none; border-radius: 1px; }")
                nlay.addWidget(grp_bar, 0, Qt.AlignVCenter)

            lbl_name = _ElidedLabel(file_name)
            lbl_name.setObjectName("HistFileNameLbl")
            lbl_name.setFont(uniform_font)
            lbl_name.setStyleSheet("QLabel#HistFileNameLbl { color: #0F172A; font-size: 13px; background: transparent; }")
            lbl_name.setToolTip(tip_text)
            nlay.addWidget(lbl_name, 1)

            if is_dup_group:
                badge = QLabel(f"重复 ×{dup_n}")
                badge.setObjectName("HistDupBadge")
                badge.setStyleSheet(
                    "QLabel#HistDupBadge { background-color:#FFF7ED; color:#EA580C; border:1px solid #FDBA74; "
                    "border-radius:8px; padding:1px 6px; font-size:11px; font-weight:700; }"
                )
                badge.setToolTip(f"同一发票号码（{inv_no}）在全局历史中出现 {dup_n} 次，已紧贴归组展示")
                nlay.addWidget(badge, 0, Qt.AlignVCenter)

            self.table.setCellWidget(r_idx, 2, name_cell)

            # 3. 开票日期
            it_date = QTableWidgetItem(str(row.get("issue_date") or "-"))
            it_date.setTextAlignment(Qt.AlignCenter)
            it_date.setForeground(QColor("#334155"))
            self.table.setItem(r_idx, 3, it_date)

            # 4. 价税合计
            amt = float(row.get("amount") or 0.0)
            amt_str = f"¥{amt:,.2f}" if amt else "-"
            it_amt = QTableWidgetItem(amt_str)
            it_amt.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            it_amt.setForeground(QColor("#0F172A"))
            self.table.setItem(r_idx, 4, it_amt)

            # 5. 销售方名称
            seller = str(row.get("seller_name") or "").strip() or "-"
            it_seller = QTableWidgetItem(seller)
            it_seller.setForeground(QColor("#1E293B"))
            if seller != "-":
                it_seller.setToolTip(seller)
            self.table.setItem(r_idx, 5, it_seller)

            # 6. 发票类型
            it_type = QTableWidgetItem(str(row.get("invoice_type") or "-"))
            it_type.setTextAlignment(Qt.AlignCenter)
            it_type.setForeground(QColor("#475569"))
            self.table.setItem(r_idx, 6, it_type)

            # 7. 查验方式
            vm = str(row.get("verify_method") or "")
            if vm == "平台导入":
                m_txt, m_var = "导入", "import"
            elif vm == "表单输入":
                m_txt, m_var = "填写", "form"
            else:
                m_txt, m_var = "-", "none"
            self.table.setCellWidget(r_idx, 7, wrap_pill_widget(MethodTag(m_txt, m_var)))

            # 8. 状态胶囊
            st_val = str(row.get("status") or "-")
            pill = StatusPill(st_val, _status_pill_variant(st_val))
            msg = str(row.get("message") or "")
            if msg:
                pill.setToolTip(msg)
            self.table.setCellWidget(r_idx, 8, wrap_pill_widget(pill))

            # 9. 操作列（查看PDF / 目录 / 重查）
            act_w = QWidget()
            act_w.setStyleSheet(".QWidget { background: transparent; }")
            alay = QHBoxLayout(act_w)
            alay.setContentsMargins(4, 0, 4, 0)
            alay.setSpacing(4)

            pdf_path = str(row.get("result_pdf_path") or "").strip()
            src_path = str(row.get("source_file_path") or "").strip()
            pdf_exists = bool(pdf_path) and Path(pdf_path).is_file()
            src_exists = bool(src_path) and Path(src_path).is_file()
            dir_target = pdf_path if pdf_exists else (src_path if src_exists else "")
            is_non_inv = st_val == VerifyStatus.NON_INVOICE.value

            btn_pdf = QPushButton("查看PDF")
            btn_pdf.setObjectName("TableLinkBtn")
            btn_pdf.setEnabled(pdf_exists)
            btn_pdf.setCursor(Qt.PointingHandCursor if pdf_exists else Qt.ForbiddenCursor)
            btn_pdf.setToolTip(pdf_path if pdf_exists else "文件已移动或不存在")
            btn_pdf.clicked.connect(lambda _=False, p=pdf_path: _open_local_path(p, reveal_dir=False))

            btn_dir = QPushButton("目录")
            btn_dir.setObjectName("TableLinkBtn")
            btn_dir.setEnabled(bool(dir_target))
            btn_dir.setCursor(Qt.PointingHandCursor if dir_target else Qt.ForbiddenCursor)
            btn_dir.setToolTip(str(Path(dir_target).parent) if dir_target else "文件已移动或不存在")
            btn_dir.clicked.connect(lambda _=False, p=dir_target: _open_local_path(p, reveal_dir=True))

            btn_retry = QPushButton("重查")
            btn_retry.setObjectName("TableLinkBtn")
            can_retry = src_exists and not is_non_inv
            btn_retry.setEnabled(can_retry)
            btn_retry.setCursor(Qt.PointingHandCursor if can_retry else Qt.ForbiddenCursor)
            if is_non_inv:
                btn_retry.setToolTip("非发票/未解析文件不支持重新查验")
            elif not src_exists:
                btn_retry.setToolTip("原发票文件已移动或不存在")
            else:
                btn_retry.setToolTip(f"重新查验：{src_path}")
            btn_retry.clicked.connect(lambda _=False, p=src_path: self._emit_reverify([p]))

            alay.addWidget(btn_pdf)
            alay.addWidget(btn_dir)
            alay.addWidget(btn_retry)
            self.table.setCellWidget(r_idx, 9, act_w)

    # ------------------------------------------------------------------
    # 批量操作
    # ------------------------------------------------------------------
    def _toggle_select_all(self, state: int) -> None:
        checked = state == Qt.Checked.value if hasattr(Qt.Checked, "value") else bool(state)
        for chk in self._row_checkboxes.values():
            chk.setChecked(checked)

    def _selected_rows(self) -> List[Dict[str, Any]]:
        selected_ids = {rid for rid, chk in self._row_checkboxes.items() if chk.isChecked()}
        return [r for r in self._current_rows if int(r["id"]) in selected_ids]

    def _emit_reverify(self, paths: List[str]) -> None:
        valid = [p for p in paths if p and Path(p).is_file()]
        if not valid:
            QMessageBox.information(self, "提示", "所选记录的原发票文件已移动或不存在，无法重新查验。")
            return
        self.reverify_requested.emit(valid)

    def _reverify_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先勾选需要重新查验的历史记录。")
            return

        valid_paths: List[str] = []
        skipped_non_invoice = 0
        skipped_missing = 0
        seen: set[str] = set()

        for r in rows:
            if str(r.get("status") or "") == VerifyStatus.NON_INVOICE.value:
                skipped_non_invoice += 1
                continue
            p = str(r.get("source_file_path") or "").strip()
            if not p or not Path(p).is_file():
                skipped_missing += 1
                continue
            if p not in seen:
                seen.add(p)
                valid_paths.append(p)

        if skipped_non_invoice or skipped_missing:
            notes = []
            if skipped_non_invoice:
                notes.append(f"跳过 {skipped_non_invoice} 条「非发票/未解析」记录")
            if skipped_missing:
                notes.append(f"跳过 {skipped_missing} 条原文件缺失记录")
            if not valid_paths:
                QMessageBox.information(self, "无法重新查验", "；".join(notes) + "，没有可提交查验的原文件。")
                return
            QMessageBox.information(
                self,
                "已自动过滤不可重查项",
                f"已{'，'.join(notes)}，其余 {len(valid_paths)} 份发票将加入查验队列。",
            )

        if valid_paths:
            self.reverify_requested.emit(valid_paths)

    def _export_filtered_excel(self) -> None:
        start_d, end_d = self.date_bar.current_bounds()
        rows = self.history_store.query_all_filtered(
            search=self.edit_search.text().strip(),
            date_field=self._date_field,
            start_date=start_d,
            end_date=end_d,
            status_filter=str(self.combo_status.currentData() or "all"),
            only_duplicates=self.btn_only_dup.isChecked(),
        )
        if not rows:
            QMessageBox.information(self, "提示", "当前筛选条件下没有可导出的历史记录。")
            return

        default_name = f"查验历史台账_{date.today().strftime('%Y%m%d')}.xlsx"
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出查验历史 Excel 台账",
            str(Path.home() / "Desktop" / default_name),
            "Excel 文件 (*.xlsx)",
        )
        if not save_path:
            return
        try:
            out = export_history_to_excel(rows, save_path)
            QMessageBox.information(self, "导出成功", f"已导出 {len(rows)} 条记录至：\n{out}")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", f"导出 Excel 时出错：{exc}")

    def _delete_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            QMessageBox.information(self, "提示", "请先勾选需要删除的历史记录。")
            return
        reply = QMessageBox.question(
            self,
            "确认删除历史记录",
            f"确认从历史数据库中删除已勾选的 {len(rows)} 条记录吗？\n\n"
            "注意：此操作仅删除数据库流水记录，绝不会删除您磁盘上的原发票文件或查验结果 PDF。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        ids = [int(r["id"]) for r in rows]
        self.history_store.delete_records(ids)
        self.refresh_data()
