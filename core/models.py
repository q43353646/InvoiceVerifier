from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict


class InvoiceType(str, Enum):
    DIGITAL = "数电票"
    VAT_NORMAL = "增值税电子普通发票"
    VAT_SPECIAL = "增值税电子专用发票"
    SCANNED = "扫描件/图片PDF"
    UNKNOWN = "未识别票种"


class VerifyStatus(str, Enum):
    PENDING = "待查验"
    RUNNING = "查验中"
    SUCCESS_MATCH = "一致"
    SUCCESS_VOID = "已作废"
    SUCCESS_RED = "已红冲"
    SUCCESS_MISMATCH = "不一致/查无此票"
    SKIPPED_SCANNED = "扫描件跳过"
    SKIPPED_DONE = "已完成(断点跳过)"
    RATE_LIMITED = "超当日查验次数"
    FAILED_PARSE = "解析失败"
    FAILED_VERIFY = "查验失败"
    FAILED_WEB_BUSY = "失败（网页繁忙）"
    NON_INVOICE = "非发票/未解析"


TERMINAL_SUCCESS_STATUSES = {
    VerifyStatus.SUCCESS_MATCH,
    VerifyStatus.SUCCESS_VOID,
    VerifyStatus.SUCCESS_RED,
    VerifyStatus.SUCCESS_MISMATCH,
}

FAILED_STATUSES = {
    VerifyStatus.FAILED_PARSE,
    VerifyStatus.FAILED_VERIFY,
    VerifyStatus.FAILED_WEB_BUSY,
    VerifyStatus.RATE_LIMITED,
}

SKIPPED_STATUSES = {
    VerifyStatus.SKIPPED_SCANNED,
    VerifyStatus.SKIPPED_DONE,
}

NON_INVOICE_STATUSES = {
    VerifyStatus.NON_INVOICE,
}

RETRYABLE_STATUSES = {
    VerifyStatus.PENDING,
    VerifyStatus.FAILED_VERIFY,
    VerifyStatus.FAILED_WEB_BUSY,
    VerifyStatus.RATE_LIMITED,
}


@dataclass
class InvoiceRecord:
    file_path: str
    file_name: str
    file_hash: str = ""
    invoice_type: InvoiceType = InvoiceType.UNKNOWN
    invoice_code: str = ""          # 传统发票 10/12 位代码（数电票为空）
    invoice_number: str = ""        # 数电票 20 位号码 / 传统发票 8 位号码
    issue_date: str = ""            # 标准化 YYYYMMDD
    total_amount: str = ""          # 价税合计（数电票查验必填）
    amount_without_tax: str = ""    # 不含税金额（传统专票查验必填）
    check_code: str = ""            # 校验码（传统普票取后 6 位）
    seller_name: str = ""           # 销售方名称
    verify_method: str = ""         # 查验方式：平台导入 / 表单输入
    status: VerifyStatus = VerifyStatus.PENDING
    verify_time: str = ""
    result_pdf_name: str = ""
    elapsed_sec: float = 0.0        # 单个发票查验耗时（秒）
    message: str = ""               # 失败原因 / 查验摘要 / 跳过说明
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def check_code_last6(self) -> str:
        digits = "".join(ch for ch in self.check_code if ch.isdigit())
        return digits[-6:] if len(digits) >= 6 else digits

    @property
    def source_folder(self) -> str:
        """相对于所选发票文件夹的子目录相对路径（根目录为空字符串）。"""
        rel = str(self.extra.get("source_folder", "") or "").strip().strip("/\\")
        return rel.replace("\\", "/")

    @property
    def source_folder_display(self) -> str:
        """界面与台账展示用：根目录显示“根目录”，子目录显示 北京出差/打车。"""
        return self.source_folder or "根目录"

    @property
    def archive_original_name(self) -> str:
        return str(self.extra.get("archive_original_name", "") or "")

    @property
    def archive_result_name(self) -> str:
        return str(self.extra.get("archive_result_name", "") or "")

    @property
    def fill_method_label(self) -> str:
        """表格/台账展示用填入方式：导入（平台自动填表）/ 填写（本地解析后手动填表）。"""
        if self.verify_method == "平台导入":
            return "导入"
        if self.verify_method == "表单输入":
            return "填写"
        return ""

    def get_verify_amount_or_code(self) -> str:
        """返回国税局查验表单中第 4 栏需要填入的值（金额或校验码后6位）。"""
        if self.invoice_type == InvoiceType.DIGITAL:
            return self.total_amount
        if self.invoice_type == InvoiceType.VAT_NORMAL:
            return self.check_code_last6
        if self.invoice_type == InvoiceType.VAT_SPECIAL:
            return self.amount_without_tax
        return self.total_amount or self.check_code_last6 or self.amount_without_tax

    def is_verify_ready(self) -> bool:
        """判断关键查验字段是否齐全。"""
        if self.invoice_type == InvoiceType.DIGITAL:
            return bool(self.invoice_number and self.issue_date and self.total_amount)
        if self.invoice_type == InvoiceType.VAT_NORMAL:
            return bool(
                self.invoice_code
                and self.invoice_number
                and self.issue_date
                and len(self.check_code_last6) == 6
            )
        if self.invoice_type == InvoiceType.VAT_SPECIAL:
            return bool(
                self.invoice_code
                and self.invoice_number
                and self.issue_date
                and self.amount_without_tax
            )
        return False

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["invoice_type"] = self.invoice_type.value
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "InvoiceRecord":
        payload = dict(data)
        payload["invoice_type"] = InvoiceType(payload.get("invoice_type", InvoiceType.UNKNOWN.value))
        payload["status"] = VerifyStatus(payload.get("status", VerifyStatus.PENDING.value))
        payload.setdefault("verify_method", "")
        payload.setdefault("elapsed_sec", 0.0)
        payload.setdefault("extra", {})
        return cls(**payload)


def format_elapsed_short(seconds: float) -> str:
    """单个文件耗时显示：如 8.4s；无有效耗时返回 '-'。"""
    try:
        val = float(seconds or 0.0)
    except (TypeError, ValueError):
        val = 0.0
    if val <= 0:
        return "-"
    return f"{val:.1f}s"


def format_total_time(seconds: float) -> str:
    """总用时格式：MM:SS；超过 1 小时用 HH:MM:SS（如 01:26）。"""
    try:
        total = int(round(max(0.0, float(seconds or 0.0))))
    except (TypeError, ValueError):
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
