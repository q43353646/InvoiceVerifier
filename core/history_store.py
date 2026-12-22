from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import sys
import threading
from typing import Any, Dict, List, Optional, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.models import InvoiceRecord, VerifyStatus
from core.seller_extractor import normalize_issue_date_iso, parse_amount_float

MANUAL_SEC_PER_INVOICE = 45.0

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS verify_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL DEFAULT '',
    verify_time TEXT NOT NULL DEFAULT '',
    issue_date TEXT NOT NULL DEFAULT '',
    invoice_code TEXT NOT NULL DEFAULT '',
    invoice_number TEXT NOT NULL DEFAULT '',
    invoice_type TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL DEFAULT 0.0,
    seller_name TEXT NOT NULL DEFAULT '',
    verify_method TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    elapsed_sec REAL NOT NULL DEFAULT 0.0,
    file_name TEXT NOT NULL DEFAULT '',
    source_file_path TEXT NOT NULL DEFAULT '',
    result_pdf_path TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_vh_invoice_number ON verify_history(invoice_number);
CREATE INDEX IF NOT EXISTS idx_vh_verify_time ON verify_history(verify_time);
CREATE INDEX IF NOT EXISTS idx_vh_issue_date ON verify_history(issue_date);
CREATE INDEX IF NOT EXISTS idx_vh_status ON verify_history(status);
"""

_ABNORMAL_STATUS_VALUES = (
    VerifyStatus.SUCCESS_VOID.value,
    VerifyStatus.SUCCESS_RED.value,
    VerifyStatus.SUCCESS_MISMATCH.value,
)
_FAILED_STATUS_VALUES = (
    VerifyStatus.FAILED_PARSE.value,
    VerifyStatus.FAILED_VERIFY.value,
    VerifyStatus.FAILED_WEB_BUSY.value,
    VerifyStatus.RATE_LIMITED.value,
)
_TERMINAL_SUCCESS_VALUES = (
    VerifyStatus.SUCCESS_MATCH.value,
    VerifyStatus.SUCCESS_VOID.value,
    VerifyStatus.SUCCESS_RED.value,
    VerifyStatus.SUCCESS_MISMATCH.value,
)


def default_history_db_path() -> Path:
    """返回与程序目录完全解耦的系统用户数据目录 history.db 路径。"""
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "InvoiceVerifier" / "history.db"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "InvoiceVerifier" / "history.db"


def _resolve_result_pdf_abs_path(rec: InvoiceRecord, output_dir: Optional[str | Path]) -> str:
    """计算查验结果 PDF 的绝对路径（优先识别一键归档后的最终路径）。"""
    if output_dir is None:
        return ""
    out_root = Path(output_dir)
    # 1. 若已归档，优先使用归档后的真实副本路径
    if rec.extra.get("archived") and rec.extra.get("archive_result_name"):
        rel_folder = str(rec.extra.get("archive_rel_folder", "") or rec.source_folder or "").strip().strip("/\\")
        arch_dir = out_root / "已归档_日期-金额"
        cand = (arch_dir / rel_folder / rec.extra["archive_result_name"]) if rel_folder else (arch_dir / rec.extra["archive_result_name"])
        return str(cand.resolve())
    # 2. 否则使用 rec.result_pdf_name 相对 output_dir 的绝对路径
    rel_pdf = str(rec.result_pdf_name or "").strip()
    if not rel_pdf:
        return ""
    p = Path(rel_pdf)
    if not p.is_absolute():
        p = out_root / p
    return str(p.resolve())


def _extract_record_amount(rec: InvoiceRecord) -> float:
    for raw in (rec.total_amount, rec.amount_without_tax):
        val = parse_amount_float(raw)
        if val != 0.0:
            return round(val, 2)
    return 0.0


class HistoryStore:
    """全局跨批次发票查验历史数据库（SQLite，线程安全）。"""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_history_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)

    def record_verify_event(
        self,
        rec: InvoiceRecord,
        *,
        batch_id: str = "",
        output_dir: Optional[str | Path] = None,
    ) -> int:
        verify_time = str(rec.verify_time or "").strip() or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        issue_date = normalize_issue_date_iso(rec.issue_date)
        amount = _extract_record_amount(rec)
        source_abs = str(Path(rec.file_path).resolve()) if rec.file_path else ""
        result_pdf_abs = _resolve_result_pdf_abs_path(rec, output_dir)

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO verify_history (
                    batch_id, verify_time, issue_date, invoice_code, invoice_number,
                    invoice_type, amount, seller_name, verify_method, status,
                    elapsed_sec, file_name, source_file_path, result_pdf_path, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(batch_id or ""),
                    verify_time,
                    issue_date,
                    str(rec.invoice_code or "").strip(),
                    str(rec.invoice_number or "").strip(),
                    rec.invoice_type.value if hasattr(rec.invoice_type, "value") else str(rec.invoice_type or ""),
                    float(amount),
                    str(rec.seller_name or "").strip(),
                    str(rec.verify_method or "").strip(),
                    rec.status.value if hasattr(rec.status, "value") else str(rec.status or ""),
                    float(rec.elapsed_sec or 0.0),
                    str(rec.file_name or "").strip(),
                    source_abs,
                    result_pdf_abs,
                    str(rec.message or "").strip(),
                ),
            )
            return int(cur.lastrowid or 0)

    def update_result_pdf_path(self, row_id: int, new_pdf_path: str | Path) -> None:
        if not row_id or not new_pdf_path:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE verify_history SET result_pdf_path = ? WHERE id = ?",
                (str(Path(new_pdf_path).resolve()), int(row_id)),
            )

    def delete_records(self, ids: Sequence[int]) -> int:
        """仅删除 SQLite 表记录，绝不删除磁盘上的原发票或查验结果 PDF。"""
        clean_ids = [int(i) for i in ids if i is not None]
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with self._lock, self._connect() as conn:
            cur = conn.execute(f"DELETE FROM verify_history WHERE id IN ({placeholders})", clean_ids)
            return int(cur.rowcount or 0)

    @staticmethod
    def _build_where_clause(
        *,
        search: str = "",
        date_field: str = "verify_time",
        start_date: str = "",
        end_date: str = "",
        status_filter: str = "all",
        only_duplicates: bool = False,
    ) -> tuple[str, List[Any]]:
        clauses: List[str] = []
        params: List[Any] = []

        q = str(search or "").strip()
        if q:
            like = f"%{q}%"
            clauses.append("(vh.invoice_number LIKE ? OR vh.seller_name LIKE ? OR vh.file_name LIKE ?)")
            params.extend([like, like, like])

        date_expr = "substr(vh.verify_time, 1, 10)" if date_field != "issue_date" else "vh.issue_date"
        s_date = normalize_issue_date_iso(start_date) if start_date else ""
        e_date = normalize_issue_date_iso(end_date) if end_date else ""
        if s_date:
            clauses.append(f"({date_expr} != '' AND {date_expr} >= ?)")
            params.append(s_date)
        if e_date:
            clauses.append(f"({date_expr} != '' AND {date_expr} <= ?)")
            params.append(e_date)

        if status_filter == "match":
            clauses.append("vh.status = ?")
            params.append(VerifyStatus.SUCCESS_MATCH.value)
        elif status_filter == "abnormal":
            placeholders = ",".join("?" for _ in _ABNORMAL_STATUS_VALUES)
            clauses.append(f"vh.status IN ({placeholders})")
            params.extend(_ABNORMAL_STATUS_VALUES)
        elif status_filter == "failed":
            placeholders = ",".join("?" for _ in _FAILED_STATUS_VALUES)
            clauses.append(f"vh.status IN ({placeholders})")
            params.extend(_FAILED_STATUS_VALUES)
        elif status_filter == "non_invoice":
            clauses.append("vh.status = ?")
            params.append(VerifyStatus.NON_INVOICE.value)

        if only_duplicates:
            clauses.append("vh.invoice_number != '' AND COALESCE(dups.cnt, 0) >= 2")

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, params

    def query_history(
        self,
        *,
        search: str = "",
        date_field: str = "verify_time",
        start_date: str = "",
        end_date: str = "",
        status_filter: str = "all",
        only_duplicates: bool = False,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        page = max(1, int(page))
        page_size = max(1, int(page_size))
        where_sql, params = self._build_where_clause(
            search=search,
            date_field=date_field,
            start_date=start_date,
            end_date=end_date,
            status_filter=status_filter,
            only_duplicates=only_duplicates,
        )
        dup_join = """
            LEFT JOIN (
                SELECT invoice_number, COUNT(*) AS cnt
                FROM verify_history
                WHERE invoice_number != ''
                GROUP BY invoice_number
            ) dups ON vh.invoice_number = dups.invoice_number
        """
        with self._lock, self._connect() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS total FROM verify_history vh {dup_join} {where_sql}",
                params,
            ).fetchone()
            total = int(total_row["total"] if total_row else 0)

            offset = (page - 1) * page_size
            rows = conn.execute(
                f"""
                WITH filtered AS (
                    SELECT vh.*, COALESCE(dups.cnt, 0) AS dup_count
                    FROM verify_history vh
                    {dup_join}
                    {where_sql}
                ),
                grp_latest AS (
                    SELECT invoice_number, MAX(verify_time) AS grp_time, MAX(id) AS grp_id
                    FROM filtered
                    WHERE invoice_number != ''
                    GROUP BY invoice_number
                )
                SELECT f.*
                FROM filtered f
                LEFT JOIN grp_latest g ON f.invoice_number = g.invoice_number
                ORDER BY
                    CASE WHEN f.invoice_number != '' THEN COALESCE(g.grp_time, f.verify_time) ELSE f.verify_time END DESC,
                    CASE WHEN f.invoice_number != '' THEN COALESCE(g.grp_id, f.id) ELSE f.id END DESC,
                    f.invoice_number DESC,
                    f.verify_time DESC,
                    f.id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            ).fetchall()

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "rows": [dict(r) for r in rows],
        }

    def query_all_filtered(
        self,
        *,
        search: str = "",
        date_field: str = "verify_time",
        start_date: str = "",
        end_date: str = "",
        status_filter: str = "all",
        only_duplicates: bool = False,
    ) -> List[Dict[str, Any]]:
        where_sql, params = self._build_where_clause(
            search=search,
            date_field=date_field,
            start_date=start_date,
            end_date=end_date,
            status_filter=status_filter,
            only_duplicates=only_duplicates,
        )
        dup_join = """
            LEFT JOIN (
                SELECT invoice_number, COUNT(*) AS cnt
                FROM verify_history
                WHERE invoice_number != ''
                GROUP BY invoice_number
            ) dups ON vh.invoice_number = dups.invoice_number
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                WITH filtered AS (
                    SELECT vh.*, COALESCE(dups.cnt, 0) AS dup_count
                    FROM verify_history vh
                    {dup_join}
                    {where_sql}
                ),
                grp_latest AS (
                    SELECT invoice_number, MAX(verify_time) AS grp_time, MAX(id) AS grp_id
                    FROM filtered
                    WHERE invoice_number != ''
                    GROUP BY invoice_number
                )
                SELECT f.*
                FROM filtered f
                LEFT JOIN grp_latest g ON f.invoice_number = g.invoice_number
                ORDER BY
                    CASE WHEN f.invoice_number != '' THEN COALESCE(g.grp_time, f.verify_time) ELSE f.verify_time END DESC,
                    CASE WHEN f.invoice_number != '' THEN COALESCE(g.grp_id, f.id) ELSE f.id END DESC,
                    f.invoice_number DESC,
                    f.verify_time DESC,
                    f.id DESC
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_analytics(
        self,
        *,
        date_field: str = "verify_time",
        start_date: str = "",
        end_date: str = "",
    ) -> Dict[str, Any]:
        """
        统计分析核心聚合：
        1. 先按日期口径（verify_time / issue_date）和区间筛选流水；
        2. 将非发票/未解析（NON_INVOICE）单独计数为 non_invoice_count，不计入财务指标与成功率分母；
        3. 有效流水按 invoice_number 去重，每个发票号码仅取该范围内最新一条记录（无号码的失败流水保留计入失败数）；
        4. 金额、张数、状态、票种、趋势、销售方 Top 10 基于去重结果；效能指标基于有效总流水。
        """
        where_sql, params = self._build_where_clause(
            date_field=date_field,
            start_date=start_date,
            end_date=end_date,
        )
        dup_join = """
            LEFT JOIN (
                SELECT invoice_number, COUNT(*) AS cnt
                FROM verify_history
                WHERE invoice_number != ''
                GROUP BY invoice_number
            ) dups ON vh.invoice_number = dups.invoice_number
        """
        with self._lock, self._connect() as conn:
            all_rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT vh.*, COALESCE(dups.cnt, 0) AS dup_count
                    FROM verify_history vh
                    {dup_join}
                    {where_sql}
                    ORDER BY vh.verify_time DESC, vh.id DESC
                    """,
                    params,
                ).fetchall()
            ]

        non_invoice_val = VerifyStatus.NON_INVOICE.value
        non_invoice_count = sum(1 for r in all_rows if r["status"] == non_invoice_val)
        valid_runs = [r for r in all_rows if r["status"] != non_invoice_val]

        # 按 invoice_number 去重：因 SQL 已按 verify_time DESC, id DESC 排序，首次出现即该范围最新一条
        seen_numbers: set[str] = set()
        deduped: List[Dict[str, Any]] = []
        for r in valid_runs:
            inv_no = str(r.get("invoice_number") or "").strip()
            if inv_no:
                if inv_no in seen_numbers:
                    continue
                seen_numbers.add(inv_no)
                deduped.append(r)
            else:
                # 无发票号码的失败流水保留计入失败数
                if r["status"] in _FAILED_STATUS_VALUES:
                    deduped.append(r)

        unique_total = len(deduped)
        match_rows = [r for r in deduped if r["status"] == VerifyStatus.SUCCESS_MATCH.value]
        void_count = sum(1 for r in deduped if r["status"] == VerifyStatus.SUCCESS_VOID.value)
        red_count = sum(1 for r in deduped if r["status"] == VerifyStatus.SUCCESS_RED.value)
        mismatch_count = sum(1 for r in deduped if r["status"] == VerifyStatus.SUCCESS_MISMATCH.value)
        failed_count = sum(1 for r in deduped if r["status"] in _FAILED_STATUS_VALUES)
        other_count = max(0, unique_total - len(match_rows) - void_count - red_count - mismatch_count - failed_count)

        valid_total_amount = round(sum(float(r.get("amount") or 0.0) for r in match_rows), 2)
        match_rate = (len(match_rows) / unique_total * 100.0) if unique_total > 0 else 0.0
        abnormal_total = void_count + red_count + mismatch_count

        # 重复查验预警：当前范围内涉及全库 dup_count >= 2 的流水次数
        dup_warning_count = sum(
            1 for r in valid_runs if str(r.get("invoice_number") or "").strip() and int(r.get("dup_count") or 0) >= 2
        )

        # 趋势聚合：跨度 <= 31 天按日，> 31 天按月
        def _row_day(row: Dict[str, Any]) -> str:
            if date_field == "issue_date":
                d = str(row.get("issue_date") or "").strip()
                if len(d) >= 10:
                    return d[:10]
            vt = str(row.get("verify_time") or "").strip()
            return vt[:10] if len(vt) >= 10 else ""

        days = sorted({d for d in (_row_day(r) for r in deduped) if len(d) == 10})
        use_monthly = False
        s_iso = normalize_issue_date_iso(start_date) if start_date else (days[0] if days else "")
        e_iso = normalize_issue_date_iso(end_date) if end_date else (days[-1] if days else "")
        if s_iso and e_iso:
            try:
                span_days = (datetime.strptime(e_iso, "%Y-%m-%d") - datetime.strptime(s_iso, "%Y-%m-%d")).days
                use_monthly = span_days > 31
            except ValueError:
                use_monthly = len(days) > 31
        else:
            use_monthly = len(days) > 31

        trend_map: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        for r in sorted(deduped, key=lambda x: (_row_day(x), x.get("id", 0))):
            day = _row_day(r)
            if not day:
                continue
            bucket_key = day[:7] if use_monthly else day
            entry = trend_map.setdefault(bucket_key, {"label": bucket_key, "amount": 0.0, "count": 0})
            entry["count"] += 1
            if r["status"] == VerifyStatus.SUCCESS_MATCH.value:
                entry["amount"] = round(entry["amount"] + float(r.get("amount") or 0.0), 2)

        # 状态分布环形图数据
        status_distribution = [
            {"key": "match", "label": "查验一致", "count": len(match_rows), "color": "#10B981"},
            {"key": "abnormal", "label": "异常（作废/红冲/查无）", "count": abnormal_total, "color": "#EF4444"},
            {"key": "failed", "label": "查验失败", "count": failed_count, "color": "#F59E0B"},
        ]
        if other_count > 0:
            status_distribution.append({"key": "other", "label": "其他", "count": other_count, "color": "#94A3B8"})
        for item in status_distribution:
            item["ratio"] = (item["count"] / unique_total * 100.0) if unique_total > 0 else 0.0

        # 发票类型占比
        type_counts: Dict[str, int] = {}
        for r in deduped:
            tname = str(r.get("invoice_type") or "").strip() or "未识别票种"
            type_counts[tname] = type_counts.get(tname, 0) + 1
        type_distribution = [
            {
                "label": k,
                "count": v,
                "ratio": (v / unique_total * 100.0) if unique_total > 0 else 0.0,
            }
            for k, v in sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        # 高频销售方 Top 10（基于去重有效记录，过滤空销售方）
        seller_stats: Dict[str, Dict[str, Any]] = {}
        for r in deduped:
            sname = str(r.get("seller_name") or "").strip()
            if not sname:
                continue
            st = seller_stats.setdefault(sname, {"seller_name": sname, "amount": 0.0, "count": 0})
            st["count"] += 1
            if r["status"] == VerifyStatus.SUCCESS_MATCH.value:
                st["amount"] = round(st["amount"] + float(r.get("amount") or 0.0), 2)
        sorted_sellers = sorted(
            seller_stats.values(),
            key=lambda x: (-x["amount"], -x["count"], x["seller_name"]),
        )[:10]
        max_seller_amount = max((s["amount"] for s in sorted_sellers), default=0.0)
        max_seller_count = max((s["count"] for s in sorted_sellers), default=1)
        for s in sorted_sellers:
            if max_seller_amount > 0:
                s["ratio"] = s["amount"] / max_seller_amount * 100.0
            else:
                s["ratio"] = s["count"] / max_seller_count * 100.0

        # 查验效能指标（基于范围内非 NON_INVOICE 总流水）
        total_runs = len(valid_runs)
        success_runs = sum(1 for r in valid_runs if r["status"] in _TERMINAL_SUCCESS_VALUES)
        success_rate = (success_runs / total_runs * 100.0) if total_runs > 0 else 0.0
        elapsed_list = [float(r.get("elapsed_sec") or 0.0) for r in valid_runs if float(r.get("elapsed_sec") or 0.0) > 0]
        avg_elapsed_sec = (sum(elapsed_list) / len(elapsed_list)) if elapsed_list else 0.0
        actual_total_sec = sum(elapsed_list)
        saved_seconds = max(0.0, MANUAL_SEC_PER_INVOICE * total_runs - actual_total_sec)
        import_count = sum(1 for r in valid_runs if r.get("verify_method") == "平台导入")
        form_count = sum(1 for r in valid_runs if r.get("verify_method") == "表单输入")
        method_total = import_count + form_count
        import_ratio = (import_count / method_total * 100.0) if method_total > 0 else 0.0
        form_ratio = (form_count / method_total * 100.0) if method_total > 0 else 0.0

        return {
            "date_field": date_field,
            "start_date": s_iso,
            "end_date": e_iso,
            "granularity": "month" if use_monthly else "day",
            "unique_invoice_count": unique_total,
            "valid_total_amount": valid_total_amount,
            "match_count": len(match_rows),
            "match_rate": round(match_rate, 1),
            "abnormal_total": abnormal_total,
            "void_count": void_count,
            "red_count": red_count,
            "mismatch_count": mismatch_count,
            "failed_count": failed_count,
            "dup_warning_count": dup_warning_count,
            "trend_points": list(trend_map.values()),
            "status_distribution": status_distribution,
            "type_distribution": type_distribution,
            "top_sellers": sorted_sellers,
            "total_runs": total_runs,
            "success_runs": success_runs,
            "success_rate": round(success_rate, 1),
            "avg_elapsed_sec": round(avg_elapsed_sec, 1),
            "saved_seconds": round(saved_seconds, 1),
            "import_count": import_count,
            "form_count": form_count,
            "import_ratio": round(import_ratio, 1),
            "form_ratio": round(form_ratio, 1),
            "non_invoice_count": non_invoice_count,
        }


def export_history_to_excel(rows: Sequence[Dict[str, Any]], dst_path: str | Path) -> Path:
    """将查验历史筛选结果导出为格式化 Excel 台账。"""
    out = Path(dst_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "查验历史台账"

    headers = [
        "序号",
        "查验时间",
        "发票号码",
        "重复次数",
        "开票日期",
        "价税合计",
        "销售方名称",
        "发票类型",
        "查验方式",
        "状态",
        "耗时(秒)",
        "原文件名",
        "备注/说明",
        "原发票路径",
        "查验结果PDF路径",
    ]

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10)
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    fill_green = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    fill_red = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    fill_amber = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    fill_gray = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")

    ws.append(headers)
    for c_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=c_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    ws.row_dimensions[1].height = 24

    for idx, r in enumerate(rows, start=1):
        dup_n = int(r.get("dup_count") or 0)
        dup_label = f"重复 ×{dup_n}" if (str(r.get("invoice_number") or "").strip() and dup_n >= 2) else "1"
        amt = float(r.get("amount") or 0.0)
        elap = float(r.get("elapsed_sec") or 0.0)
        st = str(r.get("status") or "")
        ws.append(
            [
                idx,
                r.get("verify_time", ""),
                r.get("invoice_number", ""),
                dup_label,
                r.get("issue_date", ""),
                round(amt, 2) if amt else "",
                r.get("seller_name", ""),
                r.get("invoice_type", ""),
                r.get("verify_method", "") or "-",
                st,
                round(elap, 1) if elap > 0 else "",
                r.get("file_name", ""),
                r.get("message", ""),
                r.get("source_file_path", ""),
                r.get("result_pdf_path", ""),
            ]
        )
        row_num = idx + 1
        ws.row_dimensions[row_num].height = 20
        status_fill = None
        if st == VerifyStatus.SUCCESS_MATCH.value:
            status_fill = fill_green
        elif st in _ABNORMAL_STATUS_VALUES:
            status_fill = fill_red
        elif st in _FAILED_STATUS_VALUES:
            status_fill = fill_amber
        elif st == VerifyStatus.NON_INVOICE.value:
            status_fill = fill_gray

        for c_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_num, column=c_idx)
            cell.font = body_font
            cell.border = border
            cell.alignment = Alignment(
                horizontal="center" if c_idx in (1, 2, 4, 5, 8, 9, 10, 11) else "left",
                vertical="center",
            )
            if c_idx == 3:
                cell.number_format = "@"
            elif c_idx == 6 and amt:
                cell.number_format = "0.00"
            elif c_idx == 10 and status_fill is not None:
                cell.fill = status_fill
            elif c_idx == 11 and elap > 0:
                cell.number_format = "0.0"

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(len(rows) + 1, 1)}"
    for c_idx, header in enumerate(headers, start=1):
        max_w = sum(2 if ord(ch) > 127 else 1 for ch in header)
        for r_idx in range(2, len(rows) + 2):
            v = str(ws.cell(row=r_idx, column=c_idx).value or "")
            max_w = max(max_w, sum(2 if ord(ch) > 127 else 1 for ch in v))
        ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max_w + 4, 10), 46)

    wb.save(str(out))
    return out
