from __future__ import annotations

import json
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.models import (
    FAILED_STATUSES,
    InvoiceRecord,
    NON_INVOICE_STATUSES,
    SKIPPED_STATUSES,
    TERMINAL_SUCCESS_STATUSES,
    VerifyStatus,
)

LEDGER_FILENAME = "查验汇总台账.xlsx"


class StateManager:
    """管理输出目录中的 state.json，实现断点续跑与防重复查验。"""

    def __init__(self, output_dir: str | Path) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.output_dir / "state.json"
        self._records: Dict[str, Dict] = {}
        self.load()

    def load(self) -> None:
        if not self.state_path.exists():
            self._records = {}
            return
        try:
            with self.state_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            self._records = data if isinstance(data, dict) else {}
        except Exception:
            self._records = {}

    def save(self) -> None:
        with self.state_path.open("w", encoding="utf-8") as f:
            json.dump(self._records, f, ensure_ascii=False, indent=2)

    def get_key(self, record: InvoiceRecord) -> str:
        base = record.file_hash or record.file_name
        rel = record.source_folder
        return f"{base}:{rel}" if rel else base

    def apply_resume_state(self, records: List[InvoiceRecord]) -> None:
        """若历史 state.json 中已查验完成，则回填结果并标记断点跳过。"""
        for rec in records:
            key = self.get_key(rec)
            saved = self._records.get(key)
            if not saved:
                continue
            try:
                saved_status = VerifyStatus(saved.get("status", ""))
            except ValueError:
                continue
            if saved_status in TERMINAL_SUCCESS_STATUSES:
                rec.status = saved_status
                rec.verify_time = saved.get("verify_time", "")
                rec.result_pdf_name = saved.get("result_pdf_name", "")
                rec.seller_name = saved.get("seller_name", rec.seller_name)
                rec.verify_method = saved.get("verify_method", rec.verify_method)
                try:
                    rec.elapsed_sec = float(saved.get("elapsed_sec", 0.0) or 0.0)
                except (TypeError, ValueError):
                    rec.elapsed_sec = 0.0
                saved_extra = saved.get("extra") or {}
                if isinstance(saved_extra, dict):
                    for extra_key in (
                        "archive_original_name",
                        "archive_result_name",
                        "archive_rel_folder",
                        "archive_pending_check",
                        "archived",
                    ):
                        if extra_key in saved_extra:
                            rec.extra[extra_key] = saved_extra[extra_key]
                rec.message = f"断点续跑：历史已查验（{saved_status.value}）"
                rec.extra["resumed"] = True

    def update_record(self, record: InvoiceRecord) -> None:
        key = self.get_key(record)
        self._records[key] = record.to_dict()
        self.save()

    def sync_records(self, records: List[InvoiceRecord]) -> None:
        """一次性同步全部发票记录到 state.json（用于归档/收尾后固化最终结果路径）。"""
        self._records = {self.get_key(rec): rec.to_dict() for rec in records}
        self.save()


def _estimate_width(text: str) -> int:
    width = 0
    for ch in str(text):
        width += 2 if ord(ch) > 127 else 1
    return width


def _parse_amount(rec: InvoiceRecord) -> float:
    raw = str(rec.total_amount or "").strip() or str(rec.get_verify_amount_or_code() or "").strip()
    cleaned = raw.replace(",", "").replace("¥", "").replace("￥", "").strip()
    try:
        return float(cleaned)
    except (TypeError, ValueError):
        return 0.0


def _style_header_row(ws, headers: List[str], header_fill, header_font, border) -> None:
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    ws.row_dimensions[1].height = 24


def _autofit_columns(ws, headers: List[str], row_count: int) -> None:
    for col_idx, header in enumerate(headers, start=1):
        max_w = _estimate_width(header)
        for row_idx in range(2, row_count + 2):
            val = ws.cell(row=row_idx, column=col_idx).value or ""
            max_w = max(max_w, _estimate_width(str(val)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_w + 4, 10), 48)


def export_to_excel(records: List[InvoiceRecord], output_dir: str | Path) -> Path:
    """
    导出唯一一份总 Excel 汇总台账（覆盖旧台账，避免顶层出现多份）：
    - 工作表「发票查验汇总」：明细（新增 来源文件夹 / 归档新文件名 两列）；
    - 工作表「按文件夹汇总」：按来源文件夹聚合总张数、成功数、失败数、跳过数、总金额。
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    excel_path = out_dir / LEDGER_FILENAME

    # 顶层只保留 1 份总台账：清理历史带时间戳或旧命名的台账文件
    for old in out_dir.glob("查验汇总台账*.xlsx"):
        if old.resolve() != excel_path.resolve():
            try:
                old.unlink()
            except Exception:
                pass

    wb = Workbook()
    ws = wb.active
    ws.title = "发票查验汇总"

    headers = [
        "序号",
        "原文件名",
        "识别票种",
        "发票代码",
        "发票号码",
        "开票日期",
        "金额/校验码(后6位)",
        "查验方式",
        "查验状态",
        "销售方名称",
        "查验时间",
        "结果PDF文件名",
        "备注/失败原因",
        "来源文件夹",
        "归档新文件名",
        "填入方式",
        "耗时(秒)",
    ]

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10)
    thin_side = Side(style="thin", color="D9D9D9")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    fill_green = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
    fill_red = PatternFill(start_color="FCE4D6", end_color="FCE4D6", fill_type="solid")
    fill_yellow = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
    fill_neutral = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    neutral_font = Font(name="Microsoft YaHei", size=10, color="64748B")

    _style_header_row(ws, headers, header_fill, header_font, border)

    detail_rows = 0
    for idx, rec in enumerate(records, start=1):
        elapsed_val = round(float(rec.elapsed_sec or 0.0), 1) if float(rec.elapsed_sec or 0.0) > 0 else ""
        row_values = [
            idx,
            rec.file_name,
            rec.invoice_type.value,
            rec.invoice_code,
            rec.invoice_number,
            rec.issue_date,
            rec.get_verify_amount_or_code(),
            rec.verify_method or "-",
            rec.status.value,
            rec.seller_name,
            rec.verify_time,
            rec.result_pdf_name,
            rec.message,
            rec.source_folder_display,
            rec.archive_original_name,
            rec.fill_method_label or "-",
            elapsed_val,
        ]
        ws.append(row_values)
        row_num = idx + 1
        detail_rows += 1
        ws.row_dimensions[row_num].height = 20

        status_fill = None
        if rec.status == VerifyStatus.SUCCESS_MATCH:
            status_fill = fill_green
        elif rec.status in (VerifyStatus.SUCCESS_VOID, VerifyStatus.SUCCESS_RED, VerifyStatus.SUCCESS_MISMATCH):
            status_fill = fill_red
        elif rec.status in NON_INVOICE_STATUSES:
            status_fill = fill_neutral
        elif rec.status in FAILED_STATUSES or rec.status in SKIPPED_STATUSES:
            status_fill = fill_yellow

        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_num, column=col_idx)
            cell.font = neutral_font if (col_idx == 9 and rec.status in NON_INVOICE_STATUSES) else body_font
            cell.border = border
            cell.alignment = Alignment(
                horizontal="center" if col_idx in (1, 3, 4, 6, 8, 9, 11, 14, 16, 17) else "left",
                vertical="center",
            )
            if col_idx == 9 and status_fill is not None:
                cell.fill = status_fill
            # 强制发票代码/号码/校验码按文本存储，防止科学计数法截断
            if col_idx in (4, 5, 7):
                cell.number_format = "@"
            if col_idx == 17 and elapsed_val != "":
                cell.number_format = "0.0"

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(len(records) + 1, 1)}"
    _autofit_columns(ws, headers, len(records))

    # 第二个工作表：按文件夹汇总
    ws2 = wb.create_sheet("按文件夹汇总")
    sum_headers = ["来源文件夹", "总张数", "成功数", "失败数", "跳过数", "总金额"]
    _style_header_row(ws2, sum_headers, header_fill, header_font, border)

    groups: "OrderedDict[str, Dict[str, float]]" = OrderedDict()
    for rec in records:
        folder = rec.source_folder_display
        bucket = groups.setdefault(folder, {"total": 0, "success": 0, "failed": 0, "skipped": 0, "amount": 0.0})
        bucket["total"] += 1
        if rec.status in TERMINAL_SUCCESS_STATUSES:
            bucket["success"] += 1
        elif rec.status in FAILED_STATUSES:
            bucket["failed"] += 1
        elif rec.status in SKIPPED_STATUSES or rec.status in NON_INVOICE_STATUSES:
            bucket["skipped"] += 1
        if rec.status not in NON_INVOICE_STATUSES:
            bucket["amount"] += _parse_amount(rec)

    grand = {"total": 0, "success": 0, "failed": 0, "skipped": 0, "amount": 0.0}
    row_num = 2
    for folder, stat in groups.items():
        ws2.append([
            folder,
            int(stat["total"]),
            int(stat["success"]),
            int(stat["failed"]),
            int(stat["skipped"]),
            round(stat["amount"], 2),
        ])
        for col_idx in range(1, len(sum_headers) + 1):
            cell = ws2.cell(row=row_num, column=col_idx)
            cell.font = body_font
            cell.border = border
            cell.alignment = Alignment(horizontal="left" if col_idx == 1 else "center", vertical="center")
            if col_idx == 6:
                cell.number_format = "0.00"
        for k in grand:
            grand[k] += stat[k]
        row_num += 1

    if groups:
        ws2.append([
            "合计",
            int(grand["total"]),
            int(grand["success"]),
            int(grand["failed"]),
            int(grand["skipped"]),
            round(grand["amount"], 2),
        ])
        for col_idx in range(1, len(sum_headers) + 1):
            cell = ws2.cell(row=row_num, column=col_idx)
            cell.font = Font(name="Microsoft YaHei", size=10, bold=True)
            cell.border = border
            cell.fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
            cell.alignment = Alignment(horizontal="left" if col_idx == 1 else "center", vertical="center")
            if col_idx == 6:
                cell.number_format = "0.00"
        row_num += 1

    ws2.freeze_panes = "A2"
    if groups:
        ws2.auto_filter.ref = f"A1:{get_column_letter(len(sum_headers))}{max(len(groups) + 1, 1)}"
    _autofit_columns(ws2, sum_headers, row_num - 2)

    wb.save(excel_path)
    return excel_path
