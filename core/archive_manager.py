from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Callable, List, Optional

from core.models import InvoiceRecord

ARCHIVE_ROOT_NAME = "已归档_日期-金额"
RESULT_PDF_DIR_NAME = "查验结果PDF"
STAGING_RESULTS_DIR_NAME = "查验结果暂存"
PENDING_CHECK_TAG = "_待核对"


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _normalize_archive_date(rec: InvoiceRecord) -> str:
    """返回 8 位 YYYYMMDD 开票日期；无法提取时返回空字符串。"""
    digits = re.sub(r"\D+", "", str(rec.issue_date or ""))
    if len(digits) >= 8:
        digits = digits[:8]
    if len(digits) == 8 and digits.startswith(("19", "20")):
        return digits
    return ""


def _normalize_archive_amount(rec: InvoiceRecord) -> str:
    """返回两位小数的价税合计金额；缺失或非法时返回空字符串。"""
    raw_candidates = [
        str(rec.total_amount or ""),
        str(rec.get_verify_amount_or_code() or "") if rec.invoice_type.value != "扫描件/图片PDF" else "",
        str(rec.amount_without_tax or ""),
    ]
    for raw in raw_candidates:
        cleaned = raw.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").strip()
        if not cleaned:
            continue
        m = re.search(r"-?\d+(?:\.\d+)?", cleaned)
        if not m:
            continue
        try:
            value = float(m.group(0))
        except ValueError:
            continue
        return f"{value:.2f}"
    return ""


def _next_pair_names(
    dest_dir: Path,
    orig_src: Path,
    result_src: Optional[Path],
    base_name: Optional[str],
) -> tuple[str, str]:
    """
    计算同目录内不冲突的成对文件名：
    - base_name 非空：`日期-金额<后缀>` 与 `日期-金额_查验<结果后缀>`，重名时成对追加 `_2`、`_3`；
    - base_name 为空：保留原文件名并在后缀前加 `_待核对`（结果文件名同样处理）。
    原件与结果文件绑定同一序号，绝不互相覆盖。
    """
    orig_ext = orig_src.suffix
    res_ext = result_src.suffix if result_src is not None else ""
    seq = 1
    while True:
        suffix_tag = "" if seq == 1 else f"_{seq}"
        if base_name:
            orig_name = f"{base_name}{suffix_tag}{orig_ext}"
            res_name = f"{base_name}{suffix_tag}_查验{res_ext}" if result_src is not None else ""
        else:
            orig_name = f"{orig_src.stem}{PENDING_CHECK_TAG}{suffix_tag}{orig_ext}"
            if result_src is not None:
                res_name = f"{result_src.stem}{PENDING_CHECK_TAG}{suffix_tag}{res_ext}"
            else:
                res_name = ""
        conflict = (dest_dir / orig_name).exists() or (res_name and (dest_dir / res_name).exists())
        if not conflict:
            return orig_name, res_name
        seq += 1


def archive_verified_invoices(
    records: List[InvoiceRecord],
    output_dir: str | Path,
    log_cb: Optional[Callable[[str], None]] = None,
    source_root: str | Path | None = None,
) -> Path:
    """
    一键改名归档：
    - 严格保留原发票不动，在 <查验输出>/已归档_日期-金额/ 下按原相对文件夹结构复制；
    - 原件副本命名为 YYYYMMDD-金额(2位小数)<原后缀>，查验结果副本为 YYYYMMDD-金额_查验<结果后缀>；
    - 同目录重名自动成对追加 _2、_3；已归档的文件再次收尾时自动跳过，不重复复制；
    - 归档完成后清理外层/暂存目录中重复的 *_查验结果.pdf，使 查验输出/ 顶层只保留归档目录、
      state.json 与汇总台账；
    - 缺少开票日期或金额时保留原名并追加 _待核对，同时记录日志与台账备注。
    返回归档根目录。
    """
    out_root = Path(output_dir)
    archive_root = out_root / ARCHIVE_ROOT_NAME
    archive_root.mkdir(parents=True, exist_ok=True)

    def log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    archived_count = 0
    pending_count = 0
    skipped_existing = 0

    for rec in records:
        rel_folder = rec.source_folder
        dest_dir = archive_root / rel_folder if rel_folder else archive_root

        # 已归档且归档文件仍存在：跳过复制，仅同步最终结果路径，避免重复生成 _2/_3
        existing_orig_name = rec.archive_original_name
        if rec.extra.get("archived") and existing_orig_name and (dest_dir / existing_orig_name).is_file():
            existing_res_name = rec.archive_result_name
            if existing_res_name and (dest_dir / existing_res_name).is_file():
                rec.result_pdf_name = (
                    (Path(ARCHIVE_ROOT_NAME) / rel_folder / existing_res_name).as_posix()
                    if rel_folder
                    else (Path(ARCHIVE_ROOT_NAME) / existing_res_name).as_posix()
                )
            else:
                rec.extra["archive_result_name"] = ""
                rec.result_pdf_name = ""
            skipped_existing += 1
            continue

        src = Path(rec.file_path)
        if not src.is_file():
            log(f"[归档] 跳过（原发票文件不存在）: {rec.file_name}")
            continue

        dest_dir.mkdir(parents=True, exist_ok=True)

        result_src: Optional[Path] = None
        if rec.result_pdf_name:
            candidate = out_root / Path(rec.result_pdf_name.replace("\\", "/"))
            if candidate.is_file():
                result_src = candidate
            else:
                legacy = out_root / "pdfs" / candidate.name
                if legacy.is_file():
                    result_src = legacy

        date_str = _normalize_archive_date(rec)
        amount_str = _normalize_archive_amount(rec)
        base_name: Optional[str] = None
        if date_str and amount_str:
            base_name = f"{date_str}-{amount_str}"
        else:
            pending_count += 1
            missing = []
            if not date_str:
                missing.append("开票日期")
            if not amount_str:
                missing.append("金额")
            note = f"归档待核对：缺少{'/'.join(missing)}，已保留原文件名并加 {PENDING_CHECK_TAG}"
            if note not in (rec.message or ""):
                rec.message = f"{rec.message}；{note}" if rec.message else note
            rec.extra["archive_pending_check"] = True
            log(f"[归档] {rec.file_name} 缺少{'/'.join(missing)}，保留原名并标记 {PENDING_CHECK_TAG}")

        orig_name, res_name = _next_pair_names(dest_dir, src, result_src, base_name)
        try:
            shutil.copy2(src, dest_dir / orig_name)
        except Exception as exc:
            log(f"[归档] 复制原发票失败 {rec.file_name}: {exc}")
            continue

        if result_src is not None and res_name:
            try:
                dest_result = dest_dir / res_name
                if result_src.resolve() != dest_result.resolve():
                    shutil.copy2(result_src, dest_result)
                # 删除外层 / 暂存目录中重复的 *_查验结果.pdf（归档内已保留改名副本）
                if _is_within(result_src, out_root) and not _is_within(result_src, archive_root):
                    try:
                        result_src.unlink()
                    except Exception:
                        pass
                rec.result_pdf_name = (
                    (Path(ARCHIVE_ROOT_NAME) / rel_folder / res_name).as_posix()
                    if rel_folder
                    else (Path(ARCHIVE_ROOT_NAME) / res_name).as_posix()
                )
            except Exception as exc:
                log(f"[归档] 复制查验结果失败 {rec.file_name}: {exc}")
                res_name = ""
                rec.extra["archive_result_name"] = ""
        else:
            rec.result_pdf_name = ""

        rec.extra["archive_original_name"] = orig_name
        rec.extra["archive_result_name"] = res_name
        rec.extra["archive_rel_folder"] = rel_folder
        rec.extra["archived"] = True
        archived_count += 1

    # 清理 查验输出 下除归档目录及其祖先/内部目录之外的空目录（如 查验结果PDF / 查验结果暂存）
    try:
        for d in sorted([p for p in out_root.rglob("*") if p.is_dir()], key=lambda p: len(p.parts), reverse=True):
            if _is_within(d, archive_root) or _is_within(archive_root, d):
                continue
            try:
                if not any(d.iterdir()):
                    d.rmdir()
            except OSError:
                pass
    except Exception:
        pass

    log(
        f"[归档] 已归档 {archived_count} 张发票（其中待核对 {pending_count} 张，"
        f"已存在跳过 {skipped_existing} 张）到: {archive_root}"
    )
    return archive_root
