from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

_CSV_LOCK = threading.RLock()
LABELS_HEADERS = ["filename", "label", "prompt", "local_pred", "llm_pred", "local_match", "saved_at"]
PENDING_HEADERS = ["filename", "sample_hash", "prompt", "local_pred", "llm_pred", "reason", "saved_at", "status"]
REVIEW_FLAGS_HEADERS = [
    "filename",
    "current_label",
    "suggested_label",
    "severity",
    "issue_type",
    "reason",
    "prompt",
    "local_pred",
    "llm_pred",
    "status",
]
PENDING_FLAGS_HEADERS = [
    "filename",
    "tier",
    "suggested_label",
    "severity",
    "issue_type",
    "reason",
    "prompt",
    "local_pred",
    "llm_pred",
    "status",
]
TRASH_LOG_HEADERS = [
    "deleted_at",
    "pool",
    "filename",
    "trashed_name",
    "label_or_local",
    "prompt",
    "llm_pred",
    "raw_row_json",
]


def bytes_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sanitize_captcha_label(label: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "", (label or "").strip())


def ensure_utf8_sig_csv(csv_path: Path) -> bool:
    """
    确保 CSV 为标准 UTF-8 with BOM（兼容 Excel 与 Python）：
    若检测到缺少 BOM 或混入 GBK/GB18030 历史行（如曾被 Excel 另存后又追加 UTF-8），
    按行无损解码（UTF-8 优先，失败回退 GB18030）并原子重写为 utf-8-sig。
    返回 True 表示执行了修复重写。
    """
    if not csv_path.exists():
        return False

    with _CSV_LOCK:
        raw = csv_path.read_bytes()
        has_bom = raw.startswith(b"\xef\xbb\xbf")
        if has_bom:
            try:
                raw.decode("utf-8-sig")
                return False
            except UnicodeDecodeError:
                pass

        had_non_utf8 = False
        decoded_lines: List[str] = []
        for idx, line_bytes in enumerate(raw.splitlines()):
            if idx == 0 and line_bytes.startswith(b"\xef\xbb\xbf"):
                line_bytes = line_bytes[3:]
            try:
                decoded_lines.append(line_bytes.decode("utf-8"))
            except UnicodeDecodeError:
                had_non_utf8 = True
                decoded_lines.append(line_bytes.decode("gb18030", errors="replace"))

        if had_non_utf8:
            bak_path = csv_path.with_name(f"{csv_path.name}.bak")
            if not bak_path.exists():
                shutil.copy2(csv_path, bak_path)

        tmp_path = csv_path.with_name(f".{csv_path.name}.tmp")
        with tmp_path.open("w", encoding="utf-8-sig", newline="\r\n") as f:
            for line in decoded_lines:
                f.write(line + "\n")
        os.replace(tmp_path, csv_path)
        return True


def _write_csv_atomic(csv_path: Path, fieldnames: List[str], rows: List[Dict[str, str]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = csv_path.with_name(f".{csv_path.name}.tmp")
    with tmp_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})
    os.replace(tmp_path, csv_path)


def _unique_filename(stem_prefix: str, dirs: Tuple[Path, ...]) -> str:
    fname = f"{stem_prefix}.png"
    seq = 1
    while any((d / fname).exists() for d in dirs):
        fname = f"{stem_prefix}_{seq}.png"
        seq += 1
    return fname


def pending_dirs(output_dir: Path) -> Tuple[Path, Path, Path, Path]:
    base = output_dir / "pending"
    return base, base / "processed", base / "raw", base / "pending.csv"


def save_captcha_sample(
    output_dir: Path,
    raw_bytes: bytes,
    processed_bytes: bytes,
    label: str,
    prompt_text: str,
    local_pred: str = "",
    llm_pred: str = "",
) -> Tuple[Path, Path]:
    """
    保存单条已标注验证码样本（线程安全，防并发重名与 CSV 混编码）：
    - processed/<答案>_<时间戳>.png：颜色过滤后的黑白图（直接喂给 dddd_trainer 训练）
    - raw/<答案>_<时间戳>.png：原始彩图备份（便于人工抽检复核）
    - labels.csv：完整标注台账（含本地模型预测对比，便于统计离线准确率）
    """
    clean_label = sanitize_captcha_label(label)
    if not clean_label:
        raise ValueError("标注答案不能为空")

    proc_dir = output_dir / "processed"
    raw_dir = output_dir / "raw"
    csv_path = output_dir / "labels.csv"

    with _CSV_LOCK:
        proc_dir.mkdir(parents=True, exist_ok=True)
        raw_dir.mkdir(parents=True, exist_ok=True)

        ts_ms = int(time.time() * 1000)
        fname = _unique_filename(f"{clean_label}_{ts_ms}", (proc_dir, raw_dir))
        proc_path = proc_dir / fname
        raw_path = raw_dir / fname

        proc_path.write_bytes(processed_bytes)
        raw_path.write_bytes(raw_bytes)

        if csv_path.exists():
            # 快速探测前 3 字节，仅在缺失 BOM 时才触发全量修复
            with csv_path.open("rb") as fb:
                prefix = fb.read(3)
            if prefix != b"\xef\xbb\xbf":
                ensure_utf8_sig_csv(csv_path)
            write_header = False
        else:
            write_header = True

        with csv_path.open("a", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            if write_header:
                writer.writerow(LABELS_HEADERS)
            local_match = "1" if (local_pred and local_pred.lower() == clean_label.lower()) else "0"
            writer.writerow(
                [
                    fname,
                    clean_label,
                    prompt_text,
                    local_pred,
                    llm_pred,
                    local_match,
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                ]
            )

    return proc_path, raw_path


def save_pending_sample(
    output_dir: Path,
    raw_bytes: bytes,
    processed_bytes: bytes,
    prompt_text: str,
    local_pred: str = "",
    llm_pred: str = "",
    reason: str = "",
    sample_hash: str = "",
) -> Tuple[Path, Path, str]:
    """
    保存未过票的验证码样本到 pending/，避免浪费国税抓取配额。
    返回: (proc_path, raw_path, filename)
    """
    _, proc_dir, raw_dir, csv_path = pending_dirs(output_dir)
    digest = (sample_hash or bytes_hash(raw_bytes))[:8]

    with _CSV_LOCK:
        proc_dir.mkdir(parents=True, exist_ok=True)
        raw_dir.mkdir(parents=True, exist_ok=True)

        ts_ms = int(time.time() * 1000)
        fname = _unique_filename(f"pending_{ts_ms}_{digest}", (proc_dir, raw_dir))
        proc_path = proc_dir / fname
        raw_path = raw_dir / fname

        proc_path.write_bytes(processed_bytes)
        raw_path.write_bytes(raw_bytes)

        if csv_path.exists():
            with csv_path.open("rb") as fb:
                prefix = fb.read(3)
            if prefix != b"\xef\xbb\xbf":
                ensure_utf8_sig_csv(csv_path)
            write_header = False
        else:
            write_header = True

        with csv_path.open("a", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            if write_header:
                writer.writerow(PENDING_HEADERS)
            writer.writerow(
                [
                    fname,
                    sample_hash or bytes_hash(raw_bytes),
                    prompt_text,
                    local_pred,
                    llm_pred,
                    reason,
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "pending",
                ]
            )

    return proc_path, raw_path, fname


def load_pending_samples(output_dir: Path) -> List[Dict[str, str]]:
    """读取 pending/pending.csv 中尚未解决且图片仍存在的样本。"""
    _, proc_dir, raw_dir, csv_path = pending_dirs(output_dir)
    if not csv_path.exists():
        return []

    with _CSV_LOCK:
        ensure_utf8_sig_csv(csv_path)
        items: List[Dict[str, str]] = []
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                fname = (row.get("filename") or "").strip()
                if not fname or (row.get("status") or "pending").strip() == "resolved":
                    continue
                if (raw_dir / fname).is_file() or (proc_dir / fname).is_file():
                    items.append(dict(row))
        return items


def count_pending_samples(output_dir: Path) -> int:
    return len(load_pending_samples(output_dir))


def pending_image_paths(output_dir: Path, filename: str) -> Tuple[Path, Path]:
    _, proc_dir, raw_dir, _ = pending_dirs(output_dir)
    return proc_dir / filename, raw_dir / filename


def update_pending_vote(output_dir: Path, filename: str, llm_pred: str, reason: str) -> None:
    """离线重投仍未达标时，原地更新该 pending 样本的最新投票记录与原因。"""
    _, _, _, csv_path = pending_dirs(output_dir)
    if not csv_path.exists():
        return

    with _CSV_LOCK:
        ensure_utf8_sig_csv(csv_path)
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = [dict(r) for r in csv.DictReader(f)]
        changed = False
        for row in rows:
            if (row.get("filename") or "").strip() == filename:
                row["llm_pred"] = llm_pred
                row["reason"] = reason
                row["status"] = "pending"
                changed = True
                break
        if changed:
            _write_csv_atomic(csv_path, PENDING_HEADERS, rows)


def promote_pending_sample(
    output_dir: Path,
    filename: str,
    label: str,
    llm_pred: str = "",
) -> Tuple[Path, Path]:
    """
    将 pending/ 中的单条样本转正写入正式库（大写标签 + labels.csv），
    并原子移除 pending.csv 记录及对应待复核图片。
    """
    clean_label = sanitize_captcha_label(label).upper()
    if not clean_label:
        raise ValueError("标注答案不能为空")

    _, proc_dir, raw_dir, csv_path = pending_dirs(output_dir)

    with _CSV_LOCK:
        rows: List[Dict[str, str]] = []
        target_row: Dict[str, str] = {}
        if csv_path.exists():
            ensure_utf8_sig_csv(csv_path)
            with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f):
                    if (r.get("filename") or "").strip() == filename and not target_row:
                        target_row = dict(r)
                    else:
                        rows.append(dict(r))

        raw_path = raw_dir / filename
        proc_path = proc_dir / filename
        if not raw_path.is_file() and not proc_path.is_file():
            raise FileNotFoundError(f"未找到 pending 图片：{filename}")

        raw_bytes = raw_path.read_bytes() if raw_path.is_file() else proc_path.read_bytes()
        proc_bytes = proc_path.read_bytes() if proc_path.is_file() else raw_bytes

        saved_proc, saved_raw = save_captcha_sample(
            output_dir=output_dir,
            raw_bytes=raw_bytes,
            processed_bytes=proc_bytes,
            label=clean_label,
            prompt_text=target_row.get("prompt", ""),
            local_pred=target_row.get("local_pred", ""),
            llm_pred=llm_pred or target_row.get("llm_pred", ""),
        )

        if csv_path.exists():
            _write_csv_atomic(csv_path, PENDING_HEADERS, rows)

        for p in (raw_path, proc_path):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

        _remove_pending_flag_locked(output_dir, filename)

    return saved_proc, saved_raw


def pending_flags_path(output_dir: Path) -> Path:
    return output_dir / "pending" / "pending_flags.csv"


def save_pending_flags(output_dir: Path, flags: List[Dict[str, str]]) -> Path:
    """原子写入非破坏性 pending 预审分档清单 pending/pending_flags.csv（不动 pending.csv 与样本图）。"""
    path = pending_flags_path(output_dir)
    with _CSV_LOCK:
        _write_csv_atomic(path, PENDING_FLAGS_HEADERS, flags)
    return path


def load_pending_flags(output_dir: Path) -> List[Dict[str, str]]:
    """读取 pending/pending_flags.csv 中尚未处理的预审分档记录。"""
    path = pending_flags_path(output_dir)
    if not path.exists():
        return []
    with _CSV_LOCK:
        ensure_utf8_sig_csv(path)
        items: List[Dict[str, str]] = []
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                fname = (row.get("filename") or "").strip()
                if not fname or (row.get("status") or "open").strip() == "resolved":
                    continue
                items.append(dict(row))
        return items


def count_pending_flags(output_dir: Path) -> int:
    return len(load_pending_flags(output_dir))


def _remove_pending_flag_locked(output_dir: Path, filename: str) -> None:
    fpath = pending_flags_path(output_dir)
    if not fpath.exists():
        return
    ensure_utf8_sig_csv(fpath)
    target_lower = filename.lower()
    with fpath.open("r", encoding="utf-8-sig", newline="") as f:
        kept = [dict(r) for r in csv.DictReader(f) if (r.get("filename") or "").strip().lower() != target_lower]
    _write_csv_atomic(fpath, PENDING_FLAGS_HEADERS, kept)


def trash_dir(output_dir: Path) -> Path:
    return output_dir / "_trash"


def _move_to_trash_locked(
    output_dir: Path,
    pool: str,
    filename: str,
    proc_path: Path | None,
    raw_path: Path | None,
    row_data: Dict[str, str] | None = None,
) -> str:
    """将样本图移入 _trash/<pool>/{processed,raw}/ 并追加 deleted_log.csv，防止误删不可恢复。"""
    tbase = trash_dir(output_dir)
    tproc = tbase / pool / "processed"
    traw = tbase / pool / "raw"
    tproc.mkdir(parents=True, exist_ok=True)
    traw.mkdir(parents=True, exist_ok=True)

    stem = filename.rsplit(".", 1)[0]
    ext = filename.rsplit(".", 1)[1] if "." in filename else "png"
    trashed_name = filename
    seq = 1
    while (tproc / trashed_name).exists() or (traw / trashed_name).exists():
        trashed_name = f"{stem}_{seq}.{ext}"
        seq += 1

    if proc_path is not None and proc_path.is_file():
        shutil.move(str(proc_path), str(tproc / trashed_name))
    if raw_path is not None and raw_path.is_file():
        shutil.move(str(raw_path), str(traw / trashed_name))

    log_path = tbase / "deleted_log.csv"
    if log_path.exists():
        with log_path.open("rb") as fb:
            prefix = fb.read(3)
        if prefix != b"\xef\xbb\xbf":
            ensure_utf8_sig_csv(log_path)
        write_header = False
    else:
        write_header = True

    row = row_data or {}
    label_or_local = (row.get("label") or row.get("local_pred") or "").strip()
    with log_path.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(TRASH_LOG_HEADERS)
        writer.writerow(
            [
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                pool,
                filename,
                trashed_name,
                label_or_local,
                (row.get("prompt") or "").strip(),
                (row.get("llm_pred") or "").strip(),
                json.dumps(row, ensure_ascii=False),
            ]
        )
    return trashed_name


def review_flags_path(output_dir: Path) -> Path:
    return output_dir / "review_flags.csv"


def _find_case_insensitive(folder: Path, filename: str) -> Path | None:
    direct = folder / filename
    if direct.is_file():
        return direct
    if not folder.is_dir():
        return None
    target_lower = filename.lower()
    for p in folder.iterdir():
        if p.is_file() and p.name.lower() == target_lower:
            return p
    return None


def _rename_with_case_safety(src: Path, target_name: str) -> Path:
    dst = src.with_name(target_name)
    if src.name == target_name:
        return src
    if src.name.lower() == target_name.lower():
        tmp = src.with_name(f"__tmp_{int(time.time() * 1000)}_{target_name}")
        src.rename(tmp)
        tmp.rename(dst)
        return dst
    src.rename(dst)
    return dst


def _backup_labels_once(output_dir: Path) -> None:
    csv_path = output_dir / "labels.csv"
    bak_path = output_dir / "labels.csv.review_bak"
    if csv_path.exists() and not bak_path.exists():
        shutil.copy2(csv_path, bak_path)


def save_review_flags(output_dir: Path, flags: List[Dict[str, str]]) -> Path:
    """原子写入非破坏性疑点清单 review_flags.csv（不修改 labels.csv 与样本图）。"""
    path = review_flags_path(output_dir)
    with _CSV_LOCK:
        _write_csv_atomic(path, REVIEW_FLAGS_HEADERS, flags)
    return path


def load_review_flags(output_dir: Path) -> List[Dict[str, str]]:
    """读取 review_flags.csv 中尚未处理的疑点记录。"""
    path = review_flags_path(output_dir)
    if not path.exists():
        return []
    with _CSV_LOCK:
        ensure_utf8_sig_csv(path)
        items: List[Dict[str, str]] = []
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                fname = (row.get("filename") or "").strip()
                if not fname or (row.get("status") or "open").strip() == "resolved":
                    continue
                items.append(dict(row))
        return items


def count_review_flags(output_dir: Path) -> int:
    return len(load_review_flags(output_dir))


def verified_image_paths(output_dir: Path, filename: str) -> Tuple[Path | None, Path | None]:
    """按大小写无关查找正式库 processed/ 与 raw/ 中对应样本路径。"""
    return (
        _find_case_insensitive(output_dir / "processed", filename),
        _find_case_insensitive(output_dir / "raw", filename),
    )


def _remove_review_flag_locked(output_dir: Path, filename: str) -> None:
    fpath = review_flags_path(output_dir)
    if not fpath.exists():
        return
    ensure_utf8_sig_csv(fpath)
    target_lower = filename.lower()
    with fpath.open("r", encoding="utf-8-sig", newline="") as f:
        kept = [dict(r) for r in csv.DictReader(f) if (r.get("filename") or "").strip().lower() != target_lower]
    _write_csv_atomic(fpath, REVIEW_FLAGS_HEADERS, kept)


def update_verified_sample_label(
    output_dir: Path,
    filename: str,
    new_label: str,
    note: str = "",
) -> Tuple[str, str]:
    """
    非破坏性复核后确认/修改正式库单条标签：
    - 首次修改前自动备份 labels.csv -> labels.csv.review_bak；
    - 同步安全重命名 processed/ 与 raw/ 图片（兼容 Windows 大小写不敏感）；
    - 更新 labels.csv 中 filename/label/local_match 并移除对应 review_flags.csv 条目。
    返回: (old_filename, new_filename)
    """
    clean_label = sanitize_captcha_label(new_label).upper()
    if not clean_label:
        raise ValueError("新标签不能为空")

    csv_path = output_dir / "labels.csv"
    proc_dir = output_dir / "processed"
    raw_dir = output_dir / "raw"
    target_lower = filename.lower()

    with _CSV_LOCK:
        if not csv_path.exists():
            raise FileNotFoundError(f"未找到台账文件：{csv_path}")
        _backup_labels_once(output_dir)
        ensure_utf8_sig_csv(csv_path)

        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = [dict(r) for r in csv.DictReader(f)]

        found_row: Dict[str, str] | None = None
        for r in rows:
            if (r.get("filename") or "").strip().lower() == target_lower:
                found_row = r
                break
        if found_row is None:
            raise KeyError(f"labels.csv 中未找到样本：{filename}")

        old_fname = (found_row.get("filename") or "").strip()
        old_proc = _find_case_insensitive(proc_dir, old_fname)
        old_raw = _find_case_insensitive(raw_dir, old_fname)

        stem = old_fname.rsplit(".", 1)[0]
        ext = old_fname.rsplit(".", 1)[1] if "." in old_fname else "png"
        ts_part = stem.rsplit("_", 1)[1] if "_" in stem else str(int(time.time() * 1000))

        # 若标签与现有文件均已完全一致，只消掉 flag
        desired = f"{clean_label}_{ts_part}.{ext}"
        existing_lower = {
            (r.get("filename") or "").strip().lower()
            for r in rows
            if r is not found_row
        }
        new_fname = desired
        seq = 1
        while (
            new_fname.lower() in existing_lower
            or (
                new_fname.lower() != old_fname.lower()
                and ((proc_dir / new_fname).exists() or (raw_dir / new_fname).exists())
            )
        ):
            new_fname = f"{clean_label}_{ts_part}_{seq}.{ext}"
            seq += 1

        if old_proc is not None and old_proc.name != new_fname:
            _rename_with_case_safety(old_proc, new_fname)
        if old_raw is not None and old_raw.name != new_fname:
            _rename_with_case_safety(old_raw, new_fname)

        local_pred = (found_row.get("local_pred") or "").strip()
        found_row["filename"] = new_fname
        found_row["label"] = clean_label
        found_row["local_match"] = "1" if (local_pred and local_pred.lower() == clean_label.lower()) else "0"
        if note:
            prev_llm = (found_row.get("llm_pred") or "").strip()
            found_row["llm_pred"] = f"{prev_llm} | {note}".strip(" |")

        _write_csv_atomic(csv_path, LABELS_HEADERS, rows)
        _remove_review_flag_locked(output_dir, old_fname)
        if old_fname.lower() != target_lower:
            _remove_review_flag_locked(output_dir, filename)
        return old_fname, new_fname


def delete_verified_sample(output_dir: Path, filename: str) -> bool:
    """
    移除确认损坏/无法辨认的正式库废图（备份 labels.csv、移入 _trash/verified/ 可回退目录、记录 deleted_log.csv 并清理 flag）。
    """
    csv_path = output_dir / "labels.csv"
    proc_dir = output_dir / "processed"
    raw_dir = output_dir / "raw"
    target_lower = filename.lower()
    removed = False
    removed_row: Dict[str, str] | None = None

    with _CSV_LOCK:
        if csv_path.exists():
            _backup_labels_once(output_dir)
            ensure_utf8_sig_csv(csv_path)
            with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = [dict(r) for r in csv.DictReader(f)]
            kept: List[Dict[str, str]] = []
            for r in rows:
                if (r.get("filename") or "").strip().lower() == target_lower and removed_row is None:
                    removed_row = r
                else:
                    kept.append(r)
            if len(kept) != len(rows):
                _write_csv_atomic(csv_path, LABELS_HEADERS, kept)
                removed = True

        p_proc = _find_case_insensitive(proc_dir, filename)
        p_raw = _find_case_insensitive(raw_dir, filename)
        if p_proc is not None or p_raw is not None or removed_row is not None:
            actual_name = (
                (removed_row.get("filename") or "").strip()
                if removed_row is not None
                else (p_proc.name if p_proc is not None else (p_raw.name if p_raw is not None else filename))
            )
            _move_to_trash_locked(output_dir, "verified", actual_name or filename, p_proc, p_raw, removed_row)
            if p_proc is not None or p_raw is not None:
                removed = True

        _remove_review_flag_locked(output_dir, filename)
    return removed


def delete_pending_sample(output_dir: Path, filename: str) -> bool:
    """
    移除确认无用的 pending 废图（移入 _trash/pending/ 可回退目录、记录 deleted_log.csv、更新 pending.csv 与 pending_flags.csv）。
    """
    _, proc_dir, raw_dir, csv_path = pending_dirs(output_dir)
    target_lower = filename.lower()
    removed = False
    removed_row: Dict[str, str] | None = None

    with _CSV_LOCK:
        if csv_path.exists():
            ensure_utf8_sig_csv(csv_path)
            with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = [dict(r) for r in csv.DictReader(f)]
            kept: List[Dict[str, str]] = []
            for r in rows:
                if (r.get("filename") or "").strip().lower() == target_lower and removed_row is None:
                    removed_row = r
                else:
                    kept.append(r)
            if len(kept) != len(rows):
                _write_csv_atomic(csv_path, PENDING_HEADERS, kept)
                removed = True

        p_proc = _find_case_insensitive(proc_dir, filename)
        p_raw = _find_case_insensitive(raw_dir, filename)
        if p_proc is not None or p_raw is not None or removed_row is not None:
            actual_name = (
                (removed_row.get("filename") or "").strip()
                if removed_row is not None
                else (p_proc.name if p_proc is not None else (p_raw.name if p_raw is not None else filename))
            )
            _move_to_trash_locked(output_dir, "pending", actual_name or filename, p_proc, p_raw, removed_row)
            if p_proc is not None or p_raw is not None:
                removed = True

        _remove_pending_flag_locked(output_dir, filename)
    return removed


TRAINER_LLM_PRESETS = {
    "deepseek_flash": {
        "label": "DeepSeek Flash",
        "provider": "openai_compatible",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
    },
    "gemini_3_8_flash": {
        "label": "Gemini 3.8 Flash",
        "provider": "gemini",
        "base_url": "https://generativelanguage.googleapis.com",
        "model": "gemini-3.8-flash",
    },
}


def get_trainer_llm_config(config: dict) -> dict:
    """读取训练工具专用的自定义大模型配置（绝不使用主程序内置模型），默认回退 DeepSeek Flash 预设。"""
    default_preset = TRAINER_LLM_PRESETS["deepseek_flash"]
    saved = config.get("trainer_vision_api")
    if isinstance(saved, dict) and (saved.get("base_url") or saved.get("model") or saved.get("api_key")):
        return {
            "provider": str(saved.get("provider") or default_preset["provider"]).strip(),
            "base_url": str(saved.get("base_url") or default_preset["base_url"]).strip(),
            "model": str(saved.get("model") or default_preset["model"]).strip(),
            "api_key": str(saved.get("api_key") or "").strip(),
        }
    return {
        "provider": default_preset["provider"],
        "base_url": default_preset["base_url"],
        "model": default_preset["model"],
        "api_key": "",
    }
