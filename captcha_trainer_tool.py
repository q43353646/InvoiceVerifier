from __future__ import annotations

import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.browser_worker import (
    _find_visible_now,
    _get_image_src,
    _is_image_loaded,
    _launch_browser,
    _read_visible_text_now,
    _wait_first_visible,
)
from core.captcha_dataset import (
    bytes_hash as _bytes_hash,
    count_pending_samples,
    count_review_flags,
    delete_pending_sample,
    delete_verified_sample,
    ensure_utf8_sig_csv,
    load_pending_flags,
    load_pending_samples,
    load_review_flags,
    pending_image_paths,
    promote_pending_sample,
    sanitize_captcha_label as _sanitize_label,
    save_captcha_sample,
    save_pending_sample,
    update_pending_vote,
    update_verified_sample_label,
    verified_image_paths,
)
from core.captcha_solver import (
    LocalColorOCRSolver,
    VisionAPISolver,
    detect_target_color,
    filter_captcha_by_color,
    test_vision_api_connection,
)
from core.config_manager import BASE_DIR, load_config, load_selectors, save_config
from core.pdf_parser import parse_invoice_pdf
from ui.theme import apply_fluent_theme


def _clean_ocr_text(text: str) -> str:
    """只保留数字、字母与中文字符。"""
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5]+", "", text or "").strip()


DEFAULT_MODEL_POOL: List[Dict[str, Any]] = [
    {
        "enabled": True,
        "use_filtered": False,  # False=看原图, True=看过滤图
        "name": "Qwen4-Max",
        "provider": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen4-max",
        "api_key": "",
    },
    {
        "enabled": True,
        "use_filtered": True,
        "name": "GLM-5.4",
        "provider": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "glm-5.4",
        "api_key": "",
    },
    {
        "enabled": True,
        "use_filtered": True,
        "name": "Kimi-K3.1-Pro",
        "provider": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "kimi-k3.1-pro",
        "api_key": "",
    },
    {
        "enabled": True,
        "use_filtered": False,
        "name": "DeepSeek-V4.1-Flash",
        "provider": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "deepseek-v4.1-flash-1214",
        "api_key": "",
    },
]


def model_cache_key(item: Dict[str, Any]) -> str:
    return (
        f"{str(item.get('provider') or 'openai_compatible').strip()}|"
        f"{str(item.get('base_url') or '').strip().rstrip('/')}|"
        f"{str(item.get('model') or '').strip()}|"
        f"{int(bool(item.get('use_filtered', False)))}"
    )


def evaluate_votes(
    valid_votes: List[str],
    min_votes: int,
    remaining: int,
    total_models: int,
) -> Tuple[str, str, str]:
    """
    方案 A（严格防平票）增量判票器：
    - "win": 已达标且即使剩余模型全投对手也无法追平/反超（数学上与全调 100% 等价）
    - "dead": 即使剩余模型全投当前最高票也无法达成唯一 >= min_votes
    - "pending": 结果未定，需要继续调用剩余模型
    """
    if not valid_votes:
        if remaining < min_votes:
            return "dead", "", "无有效返回"
        return "pending", "", ""

    top = Counter(valid_votes).most_common(2)
    winner, top_count = top[0]
    second_count = top[1][1] if len(top) >= 2 else 0

    if top_count >= min_votes and second_count + remaining < top_count:
        return "win", winner, f"{top_count}/{total_models} 票唯一通过"

    if top_count + remaining < min_votes:
        return "dead", "", f"最高票 {top_count}（剩余 {remaining}）< 要求 {min_votes}"

    if remaining == 0:
        if top_count < min_votes:
            return "dead", "", f"最高票 {top_count} < 要求 {min_votes}"
        if len(top) >= 2 and second_count == top_count:
            return "dead", "", f"出现平票 ({top[0][0]} vs {top[1][0]} 各 {top_count} 票)"
        return "win", winner, f"{top_count}/{total_models} 票唯一通过"

    return "pending", "", ""


def build_pool_solvers(
    model_pool: List[Dict[str, Any]],
    latency_hints: Optional[Dict[str, int]] = None,
    log_cb: Optional[Callable[[str], None]] = None,
    timeout_sec: int = 35,
) -> List[Tuple[str, VisionAPISolver, bool, Optional[int]]]:
    solvers: List[Tuple[str, VisionAPISolver, bool, Optional[int]]] = []
    hints = latency_hints or {}
    for item in model_pool:
        if not item.get("enabled", True):
            continue
        name = str(item.get("name") or item.get("model") or "模型").strip()
        prov = str(item.get("provider") or "openai_compatible").strip()
        base_url = str(item.get("base_url") or "").strip()
        model = str(item.get("model") or "").strip()
        api_key = str(item.get("api_key") or "").strip()
        use_filtered = bool(item.get("use_filtered", False))
        if not (base_url and model and api_key):
            if log_cb:
                log_cb(f"  [跳过] 模型「{name}」缺少 Base URL / 模型 ID / API Key")
            continue
        hint_ms = hints.get(model_cache_key(item))
        solvers.append(
            (
                name,
                VisionAPISolver(
                    provider=prov,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    timeout_sec=timeout_sec,
                ),
                use_filtered,
                int(hint_ms) if hint_ms and hint_ms > 0 else None,
            )
        )
    return solvers


class PoolVoter:
    """
    动态模型池投票器（采集与 Pending 离线重投共用）：
    - 复用底层 httpx.Client 连接池与线程池；
    - 支持级联投票（先并发调最快 min_votes 个模型，达标且不可逆立即返回，否则补调剩余模型）；
    - 按最近真实视觉耗时动态调整快模型顺序。
    """

    def __init__(
        self,
        solvers: List[Tuple[str, Any, bool, Optional[int]]],
        min_votes: int = 2,
        cascade: bool = True,
        log_cb: Optional[Callable[[str], None]] = None,
        max_parallel_votes: int = 1,
    ) -> None:
        self.solvers = solvers
        self.min_votes = max(1, int(min_votes))
        self.cascade = bool(cascade)
        self.log_cb = log_cb

        self._lat_lock = threading.Lock()
        self._has_real_lat = [False] * len(solvers)
        self._latencies = [
            float(init_ms) if (init_ms is not None and init_ms > 0) else (10_000.0 + i)
            for i, (_, _, _, init_ms) in enumerate(solvers)
        ]
        workers = max(1, len(solvers) * max(1, int(max_parallel_votes)))
        self._executor = ThreadPoolExecutor(max_workers=workers)

    def close(self) -> None:
        self._executor.shutdown(wait=True)
        for _, solver, _, _ in self.solvers:
            close_fn = getattr(solver, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def _ordered_indices(self) -> List[int]:
        with self._lat_lock:
            return sorted(range(len(self.solvers)), key=lambda i: (self._latencies[i], i))

    def _record_latency(self, idx: int, elapsed_ms: int, succeeded: bool) -> None:
        if not succeeded or elapsed_ms <= 0:
            return
        with self._lat_lock:
            if not self._has_real_lat[idx]:
                self._latencies[idx] = float(elapsed_ms)
                self._has_real_lat[idx] = True
            else:
                self._latencies[idx] = self._latencies[idx] * 0.6 + float(elapsed_ms) * 0.4

    def _call_one(
        self,
        idx: int,
        raw_bytes: bytes,
        proc_bytes: bytes,
        prompt_text: str,
    ) -> Tuple[int, str, bool, str, int, bool]:
        name, solver, use_filtered, _ = self.solvers[idx]
        # 实测：全部文字 / 黄色文字下大模型直接看原图显著优于过滤图；蓝/红保留过滤优势
        tc = detect_target_color(prompt_text)
        effective_filtered = bool(use_filtered and tc in ("blue", "red"))
        t0 = time.perf_counter()
        try:
            img = proc_bytes if effective_filtered else raw_bytes
            pt = "" if effective_filtered else prompt_text
            solve_timed = getattr(solver, "solve_timed", None)
            if callable(solve_timed):
                ans, elapsed_ms = solve_timed(img, pt)
            else:
                ans = solver.solve(img, pt)
                elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            cleaned = _clean_ocr_text(ans)
            self._record_latency(idx, elapsed_ms, bool(cleaned))
            return idx, name, effective_filtered, cleaned, elapsed_ms, False
        except Exception as exc:
            elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            if self.log_cb:
                self.log_cb(f"  [API 警告] {name}({getattr(solver, 'model', '?')}) 异常({elapsed_ms}ms): {exc}")
            return idx, name, effective_filtered, "", elapsed_ms, True

    def vote(
        self,
        raw_bytes: bytes,
        proc_bytes: bytes,
        prompt_text: str,
    ) -> Tuple[str, str, bool, str, int, bool]:
        """
        返回: (display_str, winner, is_ok, reason, total_vote_ms, all_failed)
        """
        t_start = time.perf_counter()
        total_models = len(self.solvers)
        if total_models == 0:
            return "", "", False, "无可用模型", 0, True

        order = self._ordered_indices()
        wave1_size = min(total_models, self.min_votes) if self.cascade else total_models
        wave1 = order[:wave1_size]
        wave2 = order[wave1_size:]

        outcomes: Dict[int, Tuple[str, bool, str, int, bool]] = {}
        valid_votes: List[str] = []
        attempted = 0
        errors = 0

        def _run_wave(indices: List[int]) -> None:
            nonlocal attempted, errors
            futures = [self._executor.submit(self._call_one, i, raw_bytes, proc_bytes, prompt_text) for i in indices]
            for fut in futures:
                idx, name, use_f, val, ms, is_err = fut.result()
                outcomes[idx] = (name, use_f, val, ms, is_err)
                attempted += 1
                if is_err:
                    errors += 1
                if val and 1 <= len(val) <= 6:
                    valid_votes.append(val.upper())

        _run_wave(wave1)
        status, winner, reason = evaluate_votes(valid_votes, self.min_votes, len(wave2), total_models)

        if status == "pending" and wave2:
            _run_wave(wave2)
            status, winner, reason = evaluate_votes(valid_votes, self.min_votes, 0, total_models)

        tc = detect_target_color(prompt_text)
        parts: List[str] = []
        for idx, (name, _, use_f, _) in enumerate(self.solvers):
            if idx in outcomes:
                _, eff_f, val, ms, is_err = outcomes[idx]
                tag = "[滤]" if eff_f else "[原]"
                ans_txt = "ERR" if (is_err and not val) else (val or "-")
                parts.append(f"{name}{tag}:{ans_txt}({ms}ms)")
            else:
                tag = "[滤]" if (use_f and tc in ("blue", "red")) else "[原]"
                parts.append(f"{name}{tag}:[略]")
        display_str = " | ".join(parts)
        total_ms = max(1, int((time.perf_counter() - t_start) * 1000))
        all_failed = attempted > 0 and errors == attempted
        return display_str, winner if status == "win" else "", status == "win", reason, total_ms, all_failed


class CaptchaCollectorWorker(QThread):
    """
    国税验证码样本采集线程：
    - pool_auto 模式采用异步解耦流水线（前台抓图入队 + 后台并发级联投票 + 冷却期持续清队列）；
    - 未过票样本与手动停止时队内剩余样本一律落盘 pending/，零浪费配额；
    - 连续 API 全失败自动暂停抓取；
    - pool_confirm / manual_only 保持同步人工核对。
    """

    MAX_QUEUE_SIZE = 64
    MAX_CONSECUTIVE_API_FAILS = 5
    ASYNC_VOTE_WORKERS = 2

    log_message = Signal(str)
    sample_preview = Signal(bytes, bytes, str, str, str)  # raw, proc, prompt, local_pred, llm_pred
    await_human_confirm = Signal(bytes, bytes, str, str, str)
    stats_updated = Signal(int, int, int, int, int, int)  # saved, pending, in_flight, target, local_hits, evaluated
    finished_collect = Signal(str)
    fatal_error = Signal(str)

    def __init__(
        self,
        invoice_file: str,
        output_dir: Path,
        config: Dict[str, Any],
        target_count: int = 800,
        interval_sec: float = 2.5,
        label_mode: str = "pool_auto",  # pool_auto | pool_confirm | manual_only
        model_pool: Optional[List[Dict[str, Any]]] = None,
        min_votes: int = 2,
        cascade_vote: bool = True,
        latency_hints: Optional[Dict[str, int]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.invoice_file = invoice_file
        self.output_dir = Path(output_dir)
        self.config = config
        self.target_count = max(1, int(target_count))
        self.interval_sec = max(0.5, float(interval_sec))
        self.label_mode = label_mode
        self.model_pool = model_pool or []
        self.min_votes = max(1, int(min_votes))
        self.cascade_vote = bool(cascade_vote)
        self.latency_hints = latency_hints or {}

        self._stop_event = threading.Event()
        self._confirm_event = threading.Event()
        self._confirm_action = "skip"
        self._confirm_label = ""

        self._state_lock = threading.Lock()
        self._fetched_count = 0
        self._saved_count = 0
        self._pending_count = 0
        self._in_flight = 0
        self._local_hits = 0
        self._evaluated = 0
        self._consecutive_api_fails = 0
        self._api_paused_reason = ""
        self._cooldown_count = 0
        self._cooldown_total_sec = 0.0
        self._capture_ms_sum = 0.0
        self._capture_ms_cnt = 0
        self._refresh_ms_sum = 0.0
        self._refresh_ms_cnt = 0
        self._vote_ms_sum = 0.0
        self._vote_ms_cnt = 0

    def request_stop(self) -> None:
        self._stop_event.set()
        self._confirm_action = "stop"
        self._confirm_event.set()

    def submit_human_confirm(self, action: str, label: str = "") -> None:
        self._confirm_action = action
        self._confirm_label = label.strip()
        self._confirm_event.set()

    def _emit_stats(self) -> None:
        with self._state_lock:
            saved = self._saved_count
            pend = self._pending_count
            inflight = self._in_flight
            hits = self._local_hits
            ev = self._evaluated
        self.stats_updated.emit(saved, pend, inflight, self.target_count, hits, ev)

    def _sleep_interruptible(self, seconds: float) -> bool:
        """可被停止按钮随时中断的等待。返回 True 表示中途被停止。"""
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if self._stop_event.is_set():
                return True
            time.sleep(min(0.25, end - time.monotonic()))
        return self._stop_event.is_set()

    def _try_close_rate_limit_dialog(self, page) -> bool:
        """
        多策略强制关闭「您的访问过于频繁，请稍后再试」弹窗，并校验弹窗是否真的消失。
        返回 True 表示弹窗已成功关闭（或已不在页面上）。
        """
        btn_selectors = (
            ".t-dialog__footer button.t-button--theme-primary",
            ".t-dialog__footer button:has-text('确定')",
            ".t-dialog button:has-text('确定')",
            ".t-dialog__close",
            "button:has-text('确定')",
            "a:has-text('确定')",
            "span:has-text('确定')",
            ".layui-layer-btn0",
            "div[role='dialog'] button:has-text('确定')",
        )
        freq_loc = page.locator("text=/访问过于频繁|请稍后再试/").first

        for attempt in range(1, 4):
            try:
                if not freq_loc.is_visible(timeout=400):
                    return True
            except Exception:
                return True

            self.log_message.emit(f"  -> 尝试第 {attempt} 次关闭限流弹窗...")

            clicked = False
            for sel in btn_selectors:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=400):
                        try:
                            btn.click(timeout=1500)
                        except Exception:
                            btn.click(force=True, timeout=1500)
                        clicked = True
                        page.wait_for_timeout(500)
                        break
                except Exception:
                    continue

            if not clicked:
                try:
                    page.evaluate(
                        """() => {
                            const els = Array.from(document.querySelectorAll('button, a, span, div'));
                            for (const el of els) {
                                const txt = (el.innerText || '').trim();
                                if (txt === '确定' && el.offsetParent !== null) {
                                    el.click();
                                    return true;
                                }
                            }
                            return false;
                        }"""
                    )
                    page.wait_for_timeout(500)
                except Exception:
                    pass

            try:
                if freq_loc.is_visible(timeout=300):
                    page.keyboard.press("Enter")
                    page.wait_for_timeout(300)
                    if freq_loc.is_visible(timeout=300):
                        page.keyboard.press("Escape")
                        page.wait_for_timeout(300)
            except Exception:
                pass

        try:
            return not freq_loc.is_visible(timeout=400)
        except Exception:
            return True

    def _handle_rate_limit_if_needed(self, page) -> bool:
        """
        检测国税局「您的访问过于频繁，请稍后再试」弹窗。
        检测到则先尝试多策略关闭；若关闭失败，冷却结束后自动刷新页面并重新激活验证码。
        """
        try:
            freq_loc = page.locator("text=/访问过于频繁|请稍后再试/").first
            if not freq_loc.is_visible(timeout=400):
                return False

            self.log_message.emit("[限流检测] 触发「您的访问过于频繁，请稍后再试」弹窗！")
            closed = self._try_close_rate_limit_dialog(page)
            if closed:
                self.log_message.emit("  -> ✓ 已确认限流弹窗关闭")
            else:
                self.log_message.emit("  -> ⚠ 弹窗仍未关闭，将在冷却结束后自动重载页面恢复")

            wait_sec = random.randint(95, 135)
            with self._state_lock:
                self._cooldown_count += 1
                self._cooldown_total_sec += wait_sec
            self.log_message.emit(
                f"[冷却等待] 暂停抓取 {wait_sec} 秒（约 {wait_sec / 60:.1f} 分钟），后台队列将继续投票消化..."
            )
            t0 = time.monotonic()
            remain = wait_sec
            while remain > 0:
                if self._stop_event.is_set():
                    with self._state_lock:
                        self._cooldown_total_sec -= max(0.0, wait_sec - (time.monotonic() - t0))
                    return True
                step = min(15, remain)
                if self._sleep_interruptible(step):
                    with self._state_lock:
                        self._cooldown_total_sec -= max(0.0, wait_sec - (time.monotonic() - t0))
                    return True
                remain -= step
                if remain > 0:
                    self.log_message.emit(f"  ...限流冷却中，剩余 {remain} 秒")

            still_visible = False
            try:
                still_visible = freq_loc.is_visible(timeout=400)
            except Exception:
                still_visible = False

            if still_visible:
                self.log_message.emit("[恢复兜底] 冷却结束弹窗仍在，正在强制刷新页面并重新激活验证码...")
                try:
                    page.reload(wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(1200)
                    self._activate_captcha_with_invoice(page, load_selectors())
                except Exception as exc:
                    self.log_message.emit(f"  -> 页面重载异常: {exc}")

            self.log_message.emit("[冷却结束] 恢复验证码采集！")
            return True
        except Exception:
            pass
        return False

    def _activate_captcha_with_invoice(self, page, selectors: Dict[str, Any]) -> None:
        """通过导入或填写一张发票让国税页面激活验证码（绝不点击「查验」提交）。"""
        inv_path = Path(self.invoice_file)
        if not inv_path.exists():
            raise RuntimeError(f"发票文件不存在：{inv_path}")

        self.log_message.emit(f"正在加载触发用发票（仅激活验证码，绝不提交查验）: {inv_path.name}")

        imported = False
        if inv_path.suffix.lower() in (".pdf", ".ofd", ".xml") and inv_path.stat().st_size < 500 * 1024:
            import_btn = _find_visible_now(page, selectors.get("import_button", []))
            if import_btn is not None:
                try:
                    import_btn.click()
                    page.wait_for_timeout(300)
                    for sel in (
                        ".t-dialog:has-text('导入查验') input[type='file']",
                        ".t-dialog input[type='file']",
                        "input[type='file']",
                    ):
                        loc = page.locator(sel).first
                        if loc.count() > 0:
                            loc.set_input_files(str(inv_path))
                            page.wait_for_timeout(1200)
                            confirm_btn = _wait_first_visible(
                                page,
                                [
                                    ".t-dialog:has-text('导入查验') .t-dialog__footer button.t-button--theme-primary",
                                    ".t-dialog__footer button:has-text('导入')",
                                ],
                                timeout_ms=3000,
                            )
                            if confirm_btn is not None:
                                confirm_btn.click()
                                page.wait_for_timeout(1200)
                                imported = True
                            break
                except Exception:
                    imported = False

        if not imported:
            rec = parse_invoice_pdf(inv_path, config=self.config)
            if not rec.is_verify_ready():
                raise RuntimeError("所选发票既无法平台导入也无法本地解析，请换一张正常电子发票 PDF。")
            code_in = _find_visible_now(page, selectors.get("invoice_code_input", []))
            if code_in is not None and rec.invoice_code:
                code_in.fill(rec.invoice_code)
            num_in = _wait_first_visible(page, selectors.get("invoice_number_input", []), timeout_ms=5000)
            date_in = _wait_first_visible(page, selectors.get("issue_date_input", []), timeout_ms=5000)
            amt_in = _wait_first_visible(page, selectors.get("amount_or_checkcode_input", []), timeout_ms=5000)
            if num_in:
                num_in.fill(rec.invoice_number)
            if date_in:
                date_in.fill(rec.issue_date)
                try:
                    date_in.press("Enter")
                except Exception:
                    pass
            if amt_in:
                amt_in.fill(rec.get_verify_amount_or_code())
            page.wait_for_timeout(600)

        cap_img = _wait_first_visible(page, selectors.get("captcha_image", []), timeout_ms=6000)
        if cap_img is not None:
            try:
                cap_img.click()
                page.wait_for_timeout(900)
            except Exception:
                pass
        else:
            trigger = _find_visible_now(page, ["text=点击获取验证码", "text=点击图片刷新"])
            if trigger is not None:
                trigger.click()
                page.wait_for_timeout(900)

        self.log_message.emit("验证码已激活，开始循环刷新采集（全程不点「查验」提交）。")

    def _capture_captcha(self, page, selectors: Dict[str, Any]) -> Tuple[bytes, str, str, str]:
        img_loc = _wait_first_visible(page, selectors.get("captcha_image", []), timeout_ms=8000)
        if img_loc is None:
            raise RuntimeError("未检测到验证码图片元素，请确认页面已正常加载。")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not _is_image_loaded(img_loc):
            time.sleep(0.15)
        img_bytes = img_loc.screenshot(type="png")
        prompt_text = _read_visible_text_now(page, selectors.get("captcha_prompt_text", []))
        return img_bytes, prompt_text, _bytes_hash(img_bytes), _get_image_src(img_loc)

    def _refresh_and_wait_new(self, page, selectors: Dict[str, Any], prev_hash: str, prev_src: str) -> bool:
        self._handle_rate_limit_if_needed(page)
        refresh_loc = _find_visible_now(
            page,
            selectors.get("captcha_refresh", []) or selectors.get("captcha_image", []),
        )
        if refresh_loc is not None:
            try:
                refresh_loc.click()
            except Exception:
                pass

        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and not self._stop_event.is_set():
            if self._handle_rate_limit_if_needed(page):
                return False
            img_loc = _find_visible_now(page, selectors.get("captcha_image", []))
            if img_loc is not None and _is_image_loaded(img_loc):
                try:
                    cur_src = _get_image_src(img_loc)
                    cur_hash = _bytes_hash(img_loc.screenshot(type="png"))
                    if (prev_src and cur_src and cur_src != prev_src) or (prev_hash and cur_hash != prev_hash):
                        page.wait_for_timeout(300)
                        return True
                except Exception:
                    pass
            time.sleep(0.25)
        return False

    def _save_to_pending(
        self,
        raw_bytes: bytes,
        proc_bytes: bytes,
        prompt_text: str,
        local_pred: str,
        llm_pred: str,
        reason: str,
        sample_hash: str,
        vote_ms: int = 0,
    ) -> int:
        save_pending_sample(
            output_dir=self.output_dir,
            raw_bytes=raw_bytes,
            processed_bytes=proc_bytes,
            prompt_text=prompt_text,
            local_pred=local_pred,
            llm_pred=llm_pred,
            reason=reason,
            sample_hash=sample_hash,
        )
        with self._state_lock:
            self._pending_count += 1
            if self._in_flight > 0:
                self._in_flight -= 1
            pend_idx = self._pending_count
        self._emit_stats()
        timing_tag = f" | 投票 {vote_ms}ms" if vote_ms > 0 else ""
        self.log_message.emit(
            f"  -> [待复核 #{pend_idx}] {reason}{timing_tag} | {llm_pred or '-'} | 提示: {prompt_text or '全部'} | 已存入 pending/"
        )
        return pend_idx

    def _save_to_verified(
        self,
        raw_bytes: bytes,
        proc_bytes: bytes,
        label: str,
        prompt_text: str,
        local_pred: str,
        display_str: str,
        vote_ms: int = 0,
    ) -> None:
        final_label = label.upper()
        save_captcha_sample(
            output_dir=self.output_dir,
            raw_bytes=raw_bytes,
            processed_bytes=proc_bytes,
            label=final_label,
            prompt_text=prompt_text,
            local_pred=local_pred,
            llm_pred=display_str,
        )
        with self._state_lock:
            self._saved_count += 1
            self._evaluated += 1
            if self._in_flight > 0:
                self._in_flight -= 1
            hit = bool(local_pred and local_pred.lower() == final_label.lower())
            if hit:
                self._local_hits += 1
            saved = self._saved_count
            hits = self._local_hits
            ev = self._evaluated
        acc = (hits * 100.0 / ev) if ev else 0.0
        self._emit_stats()
        timing_tag = f" | 投票 {vote_ms}ms" if vote_ms > 0 else ""
        self.log_message.emit(
            f"[入库 {saved}/{self.target_count}] ✓ {final_label}{timing_tag} "
            f"({display_str or '-'} | 提示: {prompt_text or '全部'} | 本地: {local_pred or '-'} | "
            f"本地准确率: {acc:.1f}%)"
        )

    def _consume_task_loop(self, task_q: "queue.Queue[Optional[Dict[str, Any]]]", voter: PoolVoter) -> None:
        while True:
            task = task_q.get()
            if task is None:
                task_q.task_done()
                break

            try:
                raw_bytes = task["raw_bytes"]
                proc_bytes = task["proc_bytes"]
                prompt_text = task["prompt_text"]
                local_pred = task["local_pred"]
                cur_hash = task["hash"]

                with self._state_lock:
                    paused = bool(self._api_paused_reason)
                if self._stop_event.is_set() or paused:
                    reason = "手动停止未及投票" if self._stop_event.is_set() else "API故障暂停未及投票"
                    self._save_to_pending(raw_bytes, proc_bytes, prompt_text, local_pred, "", reason, cur_hash)
                    continue

                display_str, winner, is_ok, reason, vote_ms, all_failed = voter.vote(
                    raw_bytes, proc_bytes, prompt_text
                )
                with self._state_lock:
                    self._vote_ms_sum += vote_ms
                    self._vote_ms_cnt += 1
                    if all_failed:
                        self._consecutive_api_fails += 1
                        if (
                            self._consecutive_api_fails >= self.MAX_CONSECUTIVE_API_FAILS
                            and not self._api_paused_reason
                        ):
                            self._api_paused_reason = (
                                f"连续 {self._consecutive_api_fails} 张所有启用模型均调用失败，已自动暂停抓图防浪费配额"
                            )
                            self.log_message.emit(f"[安全暂停] {self._api_paused_reason}")
                    else:
                        self._consecutive_api_fails = 0

                self.sample_preview.emit(raw_bytes, proc_bytes, prompt_text, local_pred, display_str)

                final_label = _sanitize_label(winner) if is_ok else ""
                if final_label:
                    self._save_to_verified(
                        raw_bytes, proc_bytes, final_label, prompt_text, local_pred, display_str, vote_ms=vote_ms
                    )
                else:
                    self._save_to_pending(
                        raw_bytes,
                        proc_bytes,
                        prompt_text,
                        local_pred,
                        display_str,
                        reason if not all_failed else f"全部模型调用失败({reason})",
                        cur_hash,
                        vote_ms=vote_ms,
                    )
            except Exception as exc:
                self.log_message.emit(f"  [消费异常] 样本转存 pending 兜底: {exc}")
                try:
                    self._save_to_pending(
                        task["raw_bytes"],
                        task["proc_bytes"],
                        task["prompt_text"],
                        task["local_pred"],
                        "",
                        f"投票异常:{exc}",
                        task["hash"],
                    )
                except Exception:
                    with self._state_lock:
                        if self._in_flight > 0:
                            self._in_flight -= 1
                    self._emit_stats()
            finally:
                task_q.task_done()

    def _emit_run_summary(self, run_t0: float) -> None:
        total_sec = max(0.01, time.monotonic() - run_t0)
        with self._state_lock:
            fetched = self._fetched_count
            saved = self._saved_count
            pend = self._pending_count
            cd_cnt = self._cooldown_count
            cd_sec = self._cooldown_total_sec
            cap_avg = (self._capture_ms_sum / self._capture_ms_cnt) if self._capture_ms_cnt else 0.0
            ref_avg = (self._refresh_ms_sum / self._refresh_ms_cnt) if self._refresh_ms_cnt else 0.0
            vote_avg = (self._vote_ms_sum / self._vote_ms_cnt) if self._vote_ms_cnt else 0.0
        per_fetch = (total_sec / fetched) if fetched else 0.0
        per_saved = (total_sec / saved) if saved else 0.0
        self.log_message.emit(
            f"[本轮汇总] 总耗时 {total_sec:.1f}s | 抓取 {fetched} 张 | 入库 {saved} 张 | pending {pend} 张 | "
            f"平均每抓 {per_fetch:.1f}s/张 | 平均入库 {per_saved:.1f}s/张 | "
            f"冷却 {cd_cnt} 次（共 {cd_sec:.0f}s）| 均耗 抓图 {cap_avg:.0f}ms / 刷新 {ref_avg:.0f}ms / 投票 {vote_avg:.0f}ms"
        )

    def run(self) -> None:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError:
            self.fatal_error.emit("缺少 Playwright 组件，请先运行 start_windows.bat 安装依赖。")
            return

        ensure_utf8_sig_csv(self.output_dir / "labels.csv")
        selectors = load_selectors()
        local_solver = LocalColorOCRSolver()
        voter: Optional[PoolVoter] = None
        is_async = self.label_mode == "pool_auto"
        n_consumers = self.ASYNC_VOTE_WORKERS if is_async else 1

        if self.label_mode in ("pool_auto", "pool_confirm"):
            solvers = build_pool_solvers(
                self.model_pool,
                latency_hints=self.latency_hints,
                log_cb=self.log_message.emit,
            )
            if not solvers:
                self.fatal_error.emit(
                    "模型池中没有可用的已启用模型！\n"
                    "请确保至少勾选 1 个模型，并填好它的 Base URL、模型 ID 和 API Key。"
                )
                return

            if len(solvers) < self.min_votes:
                self.fatal_error.emit(
                    f"当前可用模型数为 {len(solvers)} 个，小于「最少一致票数」({self.min_votes})，请先补充模型或调低票数。"
                )
                return

            voter = PoolVoter(
                solvers=solvers,
                min_votes=self.min_votes,
                cascade=self.cascade_vote,
                log_cb=self.log_message.emit,
                max_parallel_votes=n_consumers,
            )
            names = " + ".join(f"{n}{'[滤]' if uf else '[原]'}" for n, _, uf, _ in solvers)
            mode_txt = "级联省流" if self.cascade_vote else "全并发全调"
            self.log_message.emit(
                f"动态模型池已就绪（{len(solvers)} 个）：{names} | 策略：{mode_txt} + 方案A（唯一最高票且 >= {self.min_votes} 票）"
            )
            if is_async:
                self.log_message.emit(
                    f"已启用异步解耦流水线（后台并发投票 {n_consumers} 路，未过票自动存 pending/，冷却期持续清队列）。"
                )

        target_url = self.config.get(
            "target_url",
            "https://inv-veri.chinatax.gov.cn/fpcygzfw/national-invoice-check",
        )
        browser_cfg = self.config.get("browser", {})
        timeout_ms = int(browser_cfg.get("timeout_ms", 20000))

        seen_hashes: set[str] = set()
        task_q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue(maxsize=self.MAX_QUEUE_SIZE)
        consumers: List[threading.Thread] = []
        run_t0 = time.monotonic()

        if is_async and voter is not None:
            for i in range(n_consumers):
                t = threading.Thread(target=self._consume_task_loop, args=(task_q, voter), daemon=True, name=f"vote-worker-{i}")
                t.start()
                consumers.append(t)

        try:
            with sync_playwright() as p:
                browser = _launch_browser(
                    p, headless=False, slow_mo_ms=60, window_mode="minimized", log_cb=self.log_message.emit
                )
                context = browser.new_context(ignore_https_errors=True, viewport={"width": 1366, "height": 900})
                page = context.new_page()
                page.set_default_timeout(timeout_ms)

                self.log_message.emit(f"正在打开国税查验页面: {target_url}")
                page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                _wait_first_visible(page, selectors.get("invoice_number_input", []), timeout_ms=25000)
                page.wait_for_timeout(600)

                self._activate_captcha_with_invoice(page, selectors)

                prev_hash = ""
                prev_src = ""
                while not self._stop_event.is_set():
                    with self._state_lock:
                        done_fetch = self._saved_count + self._pending_count + self._in_flight >= self.target_count
                        api_paused = self._api_paused_reason
                    if done_fetch:
                        if is_async:
                            self.log_message.emit(
                                f"已达到本轮目标抓取数（{self.target_count} 张），停止抓图并等待后台队列消化完毕..."
                            )
                        break
                    if api_paused:
                        break

                    if self._handle_rate_limit_if_needed(page):
                        continue

                    t_cap = time.perf_counter()
                    try:
                        raw_bytes, prompt_text, cur_hash, cur_src = self._capture_captcha(page, selectors)
                    except Exception as exc:
                        self.log_message.emit(f"  -> 截图重试中: {exc}")
                        if self._handle_rate_limit_if_needed(page):
                            continue
                        self._sleep_interruptible(2.0)
                        continue
                    cap_ms = int((time.perf_counter() - t_cap) * 1000)

                    if cur_hash in seen_hashes:
                        self.log_message.emit("  -> 检测到重复验证码图，自动刷新下一张...")
                        self._refresh_and_wait_new(page, selectors, cur_hash, cur_src)
                        continue
                    seen_hashes.add(cur_hash)

                    t_prep = time.perf_counter()
                    target_color = detect_target_color(prompt_text)
                    proc_bytes = filter_captcha_by_color(raw_bytes, target_color)
                    try:
                        local_pred = local_solver.solve(raw_bytes, prompt_text)
                    except Exception:
                        local_pred = ""
                    prep_ms = int((time.perf_counter() - t_prep) * 1000)

                    with self._state_lock:
                        self._capture_ms_sum += cap_ms
                        self._capture_ms_cnt += 1

                    if is_async:
                        task = {
                            "raw_bytes": raw_bytes,
                            "proc_bytes": proc_bytes,
                            "prompt_text": prompt_text,
                            "local_pred": local_pred,
                            "hash": cur_hash,
                        }
                        with self._state_lock:
                            self._fetched_count += 1
                            self._in_flight += 1
                            fetch_no = self._fetched_count
                        enqueued = False
                        while not self._stop_event.is_set():
                            with self._state_lock:
                                if self._api_paused_reason:
                                    break
                            try:
                                task_q.put(task, timeout=0.5)
                                enqueued = True
                                break
                            except queue.Full:
                                continue
                        if not enqueued:
                            self._save_to_pending(
                                raw_bytes, proc_bytes, prompt_text, local_pred, "", "停止或暂停前未入队", cur_hash
                            )
                            break
                        self._emit_stats()

                        prev_hash, prev_src = cur_hash, cur_src
                        with self._state_lock:
                            need_more = self._saved_count + self._pending_count + self._in_flight < self.target_count
                            paused = bool(self._api_paused_reason)
                        if not need_more or paused or self._stop_event.is_set():
                            if not need_more:
                                self.log_message.emit(
                                    f"已达到本轮目标抓取数（{self.target_count} 张），停止抓图并等待后台队列消化完毕..."
                                )
                            continue

                        t_ref = time.perf_counter()
                        self._refresh_and_wait_new(page, selectors, prev_hash, prev_src)
                        ref_ms = int((time.perf_counter() - t_ref) * 1000)
                        jitter = random.uniform(self.interval_sec, self.interval_sec + 1.5)
                        with self._state_lock:
                            self._refresh_ms_sum += ref_ms
                            self._refresh_ms_cnt += 1
                        self.log_message.emit(
                            f"  [抓取 #{fetch_no}] 截图 {cap_ms}ms | 过滤+OCR {prep_ms}ms | 队内 {task_q.qsize()} | "
                            f"刷新 {ref_ms}ms | 间隔等待 {jitter:.2f}s"
                        )
                        if self._sleep_interruptible(jitter):
                            break
                    else:
                        with self._state_lock:
                            self._fetched_count += 1
                            self._in_flight += 1

                        display_str = ""
                        final_label = ""
                        vote_ms = 0
                        if self.label_mode == "pool_confirm" and voter is not None:
                            display_str, winner, is_ok, reason, vote_ms, _ = voter.vote(raw_bytes, proc_bytes, prompt_text)
                            with self._state_lock:
                                self._vote_ms_sum += vote_ms
                                self._vote_ms_cnt += 1
                            self.sample_preview.emit(raw_bytes, proc_bytes, prompt_text, local_pred, display_str)
                            self._confirm_event.clear()
                            self._confirm_action = "skip"
                            self._confirm_label = ""
                            self.await_human_confirm.emit(
                                raw_bytes, proc_bytes, prompt_text, local_pred, winner if is_ok else ""
                            )
                            self._confirm_event.wait()
                            if self._stop_event.is_set() or self._confirm_action == "stop":
                                with self._state_lock:
                                    if self._in_flight > 0:
                                        self._in_flight -= 1
                                break
                            if self._confirm_action == "save":
                                final_label = _sanitize_label(self._confirm_label)
                        else:
                            self.sample_preview.emit(raw_bytes, proc_bytes, prompt_text, local_pred, "-")
                            self._confirm_event.clear()
                            self._confirm_action = "skip"
                            self._confirm_label = ""
                            self.await_human_confirm.emit(raw_bytes, proc_bytes, prompt_text, local_pred, "")
                            self._confirm_event.wait()
                            if self._stop_event.is_set() or self._confirm_action == "stop":
                                with self._state_lock:
                                    if self._in_flight > 0:
                                        self._in_flight -= 1
                                break
                            if self._confirm_action == "save":
                                final_label = _sanitize_label(self._confirm_label)

                        if final_label:
                            self._save_to_verified(
                                raw_bytes, proc_bytes, final_label, prompt_text, local_pred, display_str, vote_ms=vote_ms
                            )
                        else:
                            self._save_to_pending(
                                raw_bytes, proc_bytes, prompt_text, local_pred, display_str, "人工跳过未标", cur_hash, vote_ms=vote_ms
                            )

                        prev_hash, prev_src = cur_hash, cur_src
                        with self._state_lock:
                            need_more = self._saved_count + self._pending_count + self._in_flight < self.target_count
                        if need_more and not self._stop_event.is_set():
                            t_ref = time.perf_counter()
                            self._refresh_and_wait_new(page, selectors, prev_hash, prev_src)
                            ref_ms = int((time.perf_counter() - t_ref) * 1000)
                            with self._state_lock:
                                self._refresh_ms_sum += ref_ms
                                self._refresh_ms_cnt += 1

                browser.close()
        except Exception as exc:
            self.fatal_error.emit(f"采集运行异常: {exc}")
            return
        finally:
            if consumers:
                for _ in consumers:
                    task_q.put(None)
                for t in consumers:
                    t.join()
            if voter is not None:
                voter.close()

        self._emit_run_summary(run_t0)
        self.finished_collect.emit(str(self.output_dir))


class PendingRevoteWorker(QThread):
    """离线重投 pending/ 目录中的待复核样本（不启动浏览器、不占国税请求配额）。"""

    log_message = Signal(str)
    sample_preview = Signal(bytes, bytes, str, str, str)
    progress_updated = Signal(int, int, int, int)  # done, total, promoted, still_pending
    finished_revote = Signal(int, int)  # promoted, still_pending
    fatal_error = Signal(str)

    def __init__(
        self,
        output_dir: Path,
        model_pool: List[Dict[str, Any]],
        min_votes: int = 2,
        cascade_vote: bool = True,
        latency_hints: Optional[Dict[str, int]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.output_dir = Path(output_dir)
        self.model_pool = model_pool
        self.min_votes = max(1, int(min_votes))
        self.cascade_vote = bool(cascade_vote)
        self.latency_hints = latency_hints or {}
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        items = load_pending_samples(self.output_dir)
        if not items:
            self.log_message.emit("pending/ 目录为空，无需重投。")
            self.finished_revote.emit(0, 0)
            return

        solvers = build_pool_solvers(
            self.model_pool,
            latency_hints=self.latency_hints,
            log_cb=self.log_message.emit,
        )
        if not solvers:
            self.fatal_error.emit("模型池中没有可用的已启用模型。")
            return
        if len(solvers) < self.min_votes:
            self.fatal_error.emit(f"当前可用模型数为 {len(solvers)} 个，小于「最少一致票数」({self.min_votes})。")
            return

        voter = PoolVoter(
            solvers=solvers,
            min_votes=self.min_votes,
            cascade=self.cascade_vote,
            log_cb=self.log_message.emit,
            max_parallel_votes=1,
        )
        promoted = 0
        still_pending = 0
        total = len(items)
        self.log_message.emit(
            f"开始离线重投 pending/：共 {total} 张 | 使用 {len(solvers)} 个启用模型 | 最少一致票数 {self.min_votes}"
        )
        try:
            for idx, row in enumerate(items, 1):
                if self._stop_event.is_set():
                    self.log_message.emit("已手动停止离线重投，剩余样本仍保留在 pending/。")
                    break
                fname = (row.get("filename") or "").strip()
                proc_path, raw_path = pending_image_paths(self.output_dir, fname)
                if not raw_path.is_file() and not proc_path.is_file():
                    continue
                raw_bytes = raw_path.read_bytes() if raw_path.is_file() else proc_path.read_bytes()
                proc_bytes = proc_path.read_bytes() if proc_path.is_file() else raw_bytes
                prompt_text = row.get("prompt", "")
                local_pred = row.get("local_pred", "")

                display_str, winner, is_ok, reason, vote_ms, _ = voter.vote(raw_bytes, proc_bytes, prompt_text)
                self.sample_preview.emit(raw_bytes, proc_bytes, f"[重投 {idx}/{total}] {prompt_text}", local_pred, display_str)

                final_label = _sanitize_label(winner) if is_ok else ""
                if final_label:
                    promote_pending_sample(self.output_dir, fname, final_label, llm_pred=display_str)
                    promoted += 1
                    self.log_message.emit(f"  [重投转正 {idx}/{total}] ✓ {final_label.upper()} | {vote_ms}ms | {display_str}")
                else:
                    update_pending_vote(self.output_dir, fname, llm_pred=display_str, reason=f"重投未过:{reason}")
                    still_pending += 1
                    self.log_message.emit(f"  [重投保留 {idx}/{total}] {reason} | {vote_ms}ms | {display_str}")
                self.progress_updated.emit(idx, total, promoted, still_pending)
        finally:
            voter.close()

        self.log_message.emit(f"离线重投完成：转正入库 {promoted} 张 | 仍待复核 {still_pending} 张。")
        self.finished_revote.emit(promoted, still_pending)


class _PoolApiTestWorker(QThread):
    finished_pool_test = Signal(list)  # [(row_idx, ok, ms, msg)]

    def __init__(self, targets: List[Tuple[int, Dict[str, Any]]], parent=None) -> None:
        super().__init__(parent)
        self.targets = targets

    def run(self) -> None:
        def _test_one(entry: Tuple[int, Dict[str, Any]]) -> Tuple[int, bool, int, str]:
            row_idx, cfg = entry
            try:
                ok, ms, msg = test_vision_api_connection(
                    provider=str(cfg.get("provider") or "openai_compatible"),
                    base_url=str(cfg.get("base_url") or ""),
                    api_key=str(cfg.get("api_key") or ""),
                    model=str(cfg.get("model") or ""),
                )
                return row_idx, ok, ms, msg
            except Exception as exc:
                return row_idx, False, 0, str(exc)

        results: List[Tuple[int, bool, int, str]] = []
        with ThreadPoolExecutor(max_workers=max(1, len(self.targets))) as pool:
            for res in pool.map(_test_one, self.targets):
                results.append(res)
        self.finished_pool_test.emit(results)


class TrainerWindow(QMainWindow):
    COL_ENABLED = 0
    COL_USE_FILTERED = 1
    COL_NAME = 2
    COL_PROVIDER = 3
    COL_BASE_URL = 4
    COL_MODEL = 5
    COL_API_KEY = 6
    COL_STATUS = 7

    def _format_prompt_html(self, prompt: str) -> str:
        text = (prompt or "请输入全部文字").strip()
        badge = ""
        rest = text

        # 拆出方括号前缀，如 [疑点 3/1528 | HIGH 本地与大模型不一致]
        m = re.match(r"^(\[[^\]]+\])\s*(.*)$", text)
        if m:
            badge_txt = m.group(1).strip("[]")
            rest = m.group(2).strip()
            parts = [p.strip() for p in badge_txt.split("|") if p.strip()]
            badge_html = []
            for p in parts:
                if "HIGH" in p:
                    badge_html.append(
                        f"<span style='background:#FEE2E2;color:#B91C1C;padding:2px 8px;border-radius:4px;font-weight:600;margin-right:6px;'>{p}</span>"
                    )
                elif "疑点" in p or "Pending" in p:
                    badge_html.append(
                        f"<span style='background:#E0F2FE;color:#0369A1;padding:2px 8px;border-radius:4px;font-weight:600;margin-right:6px;'>{p}</span>"
                    )
                else:
                    badge_html.append(
                        f"<span style='background:#F1F5F9;color:#334155;padding:2px 8px;border-radius:4px;margin-right:6px;'>{p}</span>"
                    )
            badge = "".join(badge_html)

        # 去掉重复的 | 本地=xxx vs 当前=xxx 尾巴
        rest = rest.split("|")[0].strip()

        # 高亮目标颜色词
        color_map = {
            "红色文字": ("#DC2626", "#FEE2E2"),
            "蓝色文字": ("#2563EB", "#DBEAFE"),
            "黄色文字": ("#B45309", "#FEF3C7"),
        }
        for key, (fg, bg) in color_map.items():
            if key in rest:
                rest = rest.replace(
                    key,
                    f"<span style='color:{fg};background:{bg};padding:2px 8px;border-radius:4px;font-size:17px;font-weight:800;'>{key}</span>",
                )
                break

        return f"<div style='font-size:14px;line-height:1.8;'>{badge}  <b>{rest}</b></div>"

    def _format_preds_html(self, local_p: str, llm_p: str) -> str:
        # 顶排：核心对比项
        local_html = (
            f"<span style='background:#F1F5F9;color:#0F172A;padding:3px 10px;border-radius:4px;margin-right:8px;'>"
            f"本地 <b style='font-size:15px;'>{local_p or '-'}</b></span>"
        )

        chips = [local_html]
        model_chips = []
        raw_parts = [p.strip() for p in (llm_p or "").split("|") if p.strip()]
        for p in raw_parts:
            if p.startswith("原:"):
                val = p[2:].strip() or "-"
                chips.append(
                    f"<span style='background:#EFF6FF;color:#1D4ED8;padding:3px 10px;border-radius:4px;margin-right:8px;'>"
                    f"原标 <b style='font-size:15px;'>{val}</b></span>"
                )
            elif p.startswith("建议:"):
                val = p[3:].strip() or "-"
                if val != "-":
                    chips.append(
                        f"<span style='background:#DCFCE7;color:#15803D;padding:3px 10px;border-radius:4px;margin-right:8px;'>"
                        f"建议 <b style='font-size:15px;'>{val}</b></span>"
                    )
            else:
                # 拆分模型投票，例如 Qwen4-Max[原]:23UK(1415ms)
                mm = re.match(r"^([^:]+):([^\(]+)(?:\((\d+ms)\))?$", p)
                if mm:
                    mname, mval, mms = mm.group(1).strip(), mm.group(2).strip(), mm.group(3) or ""
                    ms_tag = f" <span style='color:#94A3B8;font-size:11px;'>{mms}</span>" if mms else ""
                    model_chips.append(
                        f"<span style='display:inline-block;background:#FFFFFF;border:1px solid #CBD5E1;"
                        f"color:#334155;padding:2px 8px;border-radius:4px;margin-right:6px;margin-top:4px;'>"
                        f"{mname}: <b style='color:#0F172A;font-size:14px;'>{mval}</b>{ms_tag}</span>"
                    )
                else:
                    model_chips.append(
                        f"<span style='color:#475569;margin-right:8px;'>{p}</span>"
                    )

        line1 = "".join(chips)
        line2 = "".join(model_chips)
        if line2:
            return (
                f"<div style='font-size:13px;line-height:1.9;'>"
                f"<div>{line1}</div>"
                f"<div style='margin-top:6px;'>{line2}</div>"
                f"</div>"
            )
        return f"<div style='font-size:13px;line-height:1.9;'>{line1}</div>"

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("国税验证码采集与 ONNX 训练助手 v1.6.1（专注复核 · 快捷键盲操 · Pending闭环）")
        self.resize(1180, 890)
        self.config = load_config()
        self.worker: Optional[CaptchaCollectorWorker] = None
        self.revote_worker: Optional[PendingRevoteWorker] = None
        self.pool_test_worker: Optional[_PoolApiTestWorker] = None
        self.samples_dir = BASE_DIR / "captcha_samples"
        self._model_ping_ms: Dict[str, int] = {}
        self._review_mode: str = ""  # "" | "pending" | "flags"
        self._review_queue: List[Dict[str, str]] = []
        self._review_index = 0
        self._review_promoted = 0
        self._review_deleted = 0

        self._build_ui()
        self._load_model_pool()
        self._refresh_pending_buttons()

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("CentralWidget")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 12, 16, 12)

        # 顶部说明卡片
        head_card = QFrame()
        head_card.setObjectName("HeaderBar")
        head_layout = QHBoxLayout(head_card)
        head_layout.setContentsMargins(16, 10, 16, 10)
        title_col = QVBoxLayout()
        lbl_t = QLabel("国税验证码采集与专属 ONNX 训练助手")
        lbl_t.setObjectName("AppTitle")
        lbl_s = QLabel("支持动态增删模型、自定义 URL/Key/模型 ID | 方案A防平票多数决 | 自动冷却防限流")
        lbl_s.setObjectName("AppSubtitle")
        title_col.addWidget(lbl_t)
        title_col.addWidget(lbl_s)
        head_layout.addLayout(title_col, stretch=1)

        btn_open_dir = QPushButton("打开样本目录")
        btn_open_dir.clicked.connect(self._open_samples_dir)
        btn_gen_train = QPushButton("生成训练命令")
        btn_gen_train.clicked.connect(self._show_train_guide)
        head_layout.addWidget(btn_open_dir)
        head_layout.addWidget(btn_gen_train)
        layout.addWidget(head_card)

        # 采集参数区（复核模式自动折叠）
        self.cfg_card = QFrame()
        self.cfg_card.setObjectName("Card")
        cfg_v = QVBoxLayout(self.cfg_card)
        cfg_v.setContentsMargins(14, 10, 14, 10)
        cfg_v.setSpacing(8)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("触发用发票 PDF："))
        self.edit_invoice = QLineEdit()
        self.edit_invoice.setPlaceholderText("选择任意 1 张正常电子发票 PDF（仅用于让国税页显示验证码，绝不提交查验）...")
        btn_pick_inv = QPushButton("选择发票...")
        btn_pick_inv.clicked.connect(self._choose_invoice)
        r1.addWidget(self.edit_invoice, stretch=1)
        r1.addWidget(btn_pick_inv)
        cfg_v.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("标注模式："))
        self.combo_mode = QComboBox()
        self.combo_mode.addItem("模型池自动投票（方案A：唯一最高票且达标即入库）", "pool_auto")
        self.combo_mode.addItem("模型池预填 + 人工回车核对", "pool_confirm")
        self.combo_mode.addItem("纯人工输入标注（不消耗 API）", "manual_only")
        r2.addWidget(self.combo_mode, stretch=2)

        r2.addWidget(QLabel("最少一致票数："))
        self.spin_min_votes = QSpinBox()
        self.spin_min_votes.setRange(1, 10)
        self.spin_min_votes.setValue(int(self.config.get("trainer_min_votes", 2)))
        r2.addWidget(self.spin_min_votes)

        r2.addWidget(QLabel("目标张数："))
        self.spin_count = QSpinBox()
        self.spin_count.setRange(10, 5000)
        self.spin_count.setValue(800)
        r2.addWidget(self.spin_count)

        r2.addWidget(QLabel("基础间隔(秒)："))
        self.spin_interval = QDoubleSpinBox()
        self.spin_interval.setRange(0.5, 10.0)
        self.spin_interval.setSingleStep(0.5)
        self.spin_interval.setValue(2.5)
        r2.addWidget(self.spin_interval)

        self.chk_cascade = QCheckBox("级联省流")
        self.chk_cascade.setChecked(bool(self.config.get("trainer_cascade_vote", True)))
        self.chk_cascade.setToolTip(
            "开启后先并发调最快的 min_votes 个模型；若已达唯一且不可逆票数直接入库，否则补调其余模型（3选2结果与全调100%等价）"
        )
        r2.addWidget(self.chk_cascade)

        self.btn_start = QPushButton("开始刷验证码采集")
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_start.clicked.connect(self._start_collect)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("StopBtn")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_collect)
        r2.addWidget(self.btn_start)
        r2.addWidget(self.btn_stop)
        cfg_v.addLayout(r2)
        layout.addWidget(self.cfg_card)

        # 动态模型池卡片（复核模式自动折叠）
        self.pool_card = QFrame()
        self.pool_card.setObjectName("Card")
        pool_v = QVBoxLayout(self.pool_card)
        pool_v.setContentsMargins(14, 10, 14, 10)
        pool_v.setSpacing(8)

        bar = QHBoxLayout()
        lbl_pool = QLabel("动态多模态模型池（可直接双击单元格修改 URL / 模型 ID / API Key，自动保存）：")
        lbl_pool.setStyleSheet("font-weight: 600; color: #1E293B;")
        bar.addWidget(lbl_pool)
        bar.addStretch()

        btn_add = QPushButton("+ 添加模型")
        btn_add.clicked.connect(self._add_model_row)
        btn_del = QPushButton("删除选中")
        btn_del.clicked.connect(self._delete_selected_row)
        btn_bailian = QPushButton("填入百炼4模型模板")
        btn_bailian.clicked.connect(self._reset_bailian_4_models)
        btn_sync_key = QPushButton("同步选中行Key到全部")
        btn_sync_key.clicked.connect(self._sync_selected_key_to_all)
        self.btn_test_pool = QPushButton("一键测试所有启用模型")
        self.btn_test_pool.setObjectName("PrimaryBtn")
        self.btn_test_pool.clicked.connect(self._test_pool_connections)
        self.btn_revote_pending = QPushButton("重投 Pending (0)")
        self.btn_revote_pending.setToolTip("离线使用当前勾选的模型池重新投票 pending/ 目录中的未过票图片（不占国税配额）")
        self.btn_revote_pending.clicked.connect(self._start_revote_pending)
        self.btn_review_pending = QPushButton("复核 Pending (0)")
        self.btn_review_pending.setToolTip("叠加 pending_flags.csv 按档位筛选/预填建议答案，支持回车转正与移入回收站")
        self.btn_review_pending.clicked.connect(self._start_review_pending)
        self.btn_review_flags = QPushButton("复核疑点 (0)")
        self.btn_review_flags.setToolTip("加载 review_flags.csv 非破坏性复核正式库疑点：回车覆盖，跳过保留，删除废图移入 _trash/")
        self.btn_review_flags.clicked.connect(self._start_review_flags)

        bar.addWidget(btn_add)
        bar.addWidget(btn_del)
        bar.addWidget(btn_bailian)
        bar.addWidget(btn_sync_key)
        bar.addWidget(self.btn_revote_pending)
        bar.addWidget(self.btn_review_pending)
        bar.addWidget(self.btn_review_flags)
        bar.addWidget(self.btn_test_pool)
        pool_v.addLayout(bar)

        self.tbl_pool = QTableWidget(0, 8)
        self.tbl_pool.setHorizontalHeaderLabels(
            ["启用", "看过滤图", "名称", "协议", "Base URL", "模型 ID", "API Key", "测通状态"]
        )
        self.tbl_pool.setMinimumHeight(180)
        self.tbl_pool.setMaximumHeight(240)
        self.tbl_pool.verticalHeader().setVisible(False)
        hdr = self.tbl_pool.horizontalHeader()
        hdr.setSectionResizeMode(self.COL_ENABLED, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_USE_FILTERED, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_NAME, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_PROVIDER, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_BASE_URL, QHeaderView.Stretch)
        hdr.setSectionResizeMode(self.COL_MODEL, QHeaderView.Interactive)
        hdr.setSectionResizeMode(self.COL_API_KEY, QHeaderView.Stretch)
        hdr.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeToContents)
        self.tbl_pool.setColumnWidth(self.COL_MODEL, 180)
        pool_v.addWidget(self.tbl_pool)
        layout.addWidget(self.pool_card)

        # 实时预览 + 人工核对区
        prev_card = QFrame()
        prev_card.setObjectName("Card")
        prev_v = QVBoxLayout(prev_card)
        prev_v.setContentsMargins(14, 10, 14, 10)
        prev_v.setSpacing(8)

        self.lbl_prompt = QLabel("等待开始...")
        self.lbl_prompt.setObjectName("LlmTipBanner")
        self.lbl_prompt.setWordWrap(True)
        self.lbl_prompt.setTextFormat(Qt.RichText)
        self.lbl_prompt.setStyleSheet("padding: 8px 12px;")
        prev_v.addWidget(self.lbl_prompt)

        img_row = QHBoxLayout()
        self.lbl_raw_img = QLabel("验证码原图")
        self.lbl_raw_img.setAlignment(Qt.AlignCenter)
        self.lbl_raw_img.setMinimumSize(320, 120)
        self.lbl_raw_img.setStyleSheet("border: 1px dashed #CBD5E1; border-radius: 8px; background: #F8FAFC;")

        self.lbl_proc_img = QLabel("颜色过滤后训练图")
        self.lbl_proc_img.setAlignment(Qt.AlignCenter)
        self.lbl_proc_img.setMinimumSize(320, 120)
        self.lbl_proc_img.setStyleSheet("border: 1px dashed #CBD5E1; border-radius: 8px; background: #FFFFFF;")

        img_row.addWidget(self.lbl_raw_img, stretch=1)
        img_row.addWidget(self.lbl_proc_img, stretch=1)
        prev_v.addLayout(img_row)

        # 独立一行显示投票详情，避免与输入框挤在一起
        self.lbl_preds = QLabel("本地预测：-   |   投票结果：-")
        self.lbl_preds.setObjectName("MutedHint")
        self.lbl_preds.setWordWrap(True)
        self.lbl_preds.setTextFormat(Qt.RichText)
        self.lbl_preds.setStyleSheet("padding: 4px 2px;")
        prev_v.addWidget(self.lbl_preds)

        # 快捷采纳与回退行
        quick_row = QHBoxLayout()
        self.btn_pick_local = QPushButton("采纳本地 (F1)")
        self.btn_pick_local.setEnabled(False)
        self.btn_pick_local.clicked.connect(lambda: self._quick_accept("local"))

        self.btn_pick_sug = QPushButton("采纳建议/原标 (F2)")
        self.btn_pick_sug.setEnabled(False)
        self.btn_pick_sug.clicked.connect(lambda: self._quick_accept("sug"))

        self.btn_review_prev = QPushButton("上一张")
        self.btn_review_prev.setEnabled(False)
        self.btn_review_prev.clicked.connect(self._on_review_prev)

        self.btn_exit_review = QPushButton("退出复核并展开界面")
        self.btn_exit_review.setVisible(False)
        self.btn_exit_review.clicked.connect(self._stop_collect)

        quick_row.addWidget(self.btn_pick_local)
        quick_row.addWidget(self.btn_pick_sug)
        quick_row.addWidget(self.btn_review_prev)
        quick_row.addStretch()
        quick_row.addWidget(self.btn_exit_review)
        prev_v.addLayout(quick_row)

        confirm_row = QHBoxLayout()
        self.edit_confirm = QLineEdit()
        self.edit_confirm.setPlaceholderText("输入正确答案后按 Enter 保存 | Esc 跳过 | Del 直接删废图...")
        self.edit_confirm.setStyleSheet("font-size: 16px; font-weight: 700; padding: 6px 10px;")
        self.edit_confirm.setEnabled(False)
        self.edit_confirm.returnPressed.connect(self._on_confirm_save)

        self.btn_confirm_save = QPushButton("保存并下一张 (Enter)")
        self.btn_confirm_save.setObjectName("PrimaryBtn")
        self.btn_confirm_save.setEnabled(False)
        self.btn_confirm_save.clicked.connect(self._on_confirm_save)

        self.btn_confirm_skip = QPushButton("跳过 (Esc)")
        self.btn_confirm_skip.setEnabled(False)
        self.btn_confirm_skip.clicked.connect(self._on_confirm_skip)

        self.btn_review_delete = QPushButton("删废图 (Del)")
        self.btn_review_delete.setObjectName("StopBtn")
        self.btn_review_delete.setEnabled(False)
        self.btn_review_delete.clicked.connect(lambda: self._on_review_delete(confirm=False))

        confirm_row.addWidget(self.edit_confirm, stretch=2)
        confirm_row.addWidget(self.btn_confirm_save)
        confirm_row.addWidget(self.btn_confirm_skip)
        confirm_row.addWidget(self.btn_review_delete)
        prev_v.addLayout(confirm_row)
        layout.addWidget(prev_card, stretch=1)

        # 全局快捷键（仅复核模式生效）
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self._shortcut_skip)
        QShortcut(QKeySequence(Qt.Key_Delete), self, activated=self._shortcut_delete)
        QShortcut(QKeySequence(Qt.Key_F1), self, activated=lambda: self._quick_accept("local"))
        QShortcut(QKeySequence(Qt.Key_F2), self, activated=lambda: self._quick_accept("sug"))

        # 进度与准确率
        stat_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.lbl_stats = QLabel("已抓: 0/800 | 入库: 0 | 待复核: 0 | 队列: 0 | 本地准确率: --%")
        self.lbl_stats.setStyleSheet("font-weight: 600; color: #334155;")
        stat_row.addWidget(self.progress, stretch=1)
        stat_row.addWidget(self.lbl_stats)
        layout.addLayout(stat_row)

        # 日志区
        self.log_box = QPlainTextEdit()
        self.log_box.setObjectName("LogConsole")
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(150)
        layout.addWidget(self.log_box)

    def _set_review_focus_mode(self, active: bool) -> None:
        """进入复核模式时自动收起模型池和采集参数，放大图片区域。"""
        self.cfg_card.setVisible(not active)
        self.pool_card.setVisible(not active)
        self.btn_exit_review.setVisible(active)
        self.btn_pick_local.setEnabled(active)
        self.btn_pick_sug.setEnabled(active)
        self.btn_review_prev.setEnabled(active and self._review_index > 0)
        if active:
            self.lbl_raw_img.setMinimumSize(380, 260)
            self.lbl_proc_img.setMinimumSize(380, 260)
            self.log_box.setMaximumHeight(90)
        else:
            self.lbl_raw_img.setMinimumSize(320, 120)
            self.lbl_proc_img.setMinimumSize(320, 120)
            self.log_box.setMaximumHeight(150)

    def _quick_accept(self, source: str) -> None:
        if not self._review_mode or self._review_index >= len(self._review_queue):
            return
        row = self._review_queue[self._review_index]
        if source == "local":
            val = (row.get("local_pred") or "").strip()
        else:
            val = (
                row.get("suggested_label")
                or row.get("_suggested_label")
                or row.get("current_label")
                or ""
            ).strip()
        if not val:
            return
        self.edit_confirm.setText(val)
        self._on_confirm_save()

    def _shortcut_skip(self) -> None:
        if self._review_mode and self.btn_confirm_skip.isEnabled():
            self._on_confirm_skip()

    def _shortcut_delete(self) -> None:
        if self._review_mode and self.btn_review_delete.isEnabled():
            self._on_review_delete(confirm=False)

    def _on_review_prev(self) -> None:
        if self._review_mode and self._review_index > 0:
            self._review_index -= 1
            self._show_next_review_item()

    def _insert_pool_row(self, item: Dict[str, Any]) -> None:
        row = self.tbl_pool.rowCount()
        self.tbl_pool.insertRow(row)

        chk_item = QTableWidgetItem("")
        chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        chk_item.setCheckState(Qt.Checked if item.get("enabled", True) else Qt.Unchecked)
        self.tbl_pool.setItem(row, self.COL_ENABLED, chk_item)

        if "use_filtered" in item:
            use_filtered = bool(item.get("use_filtered"))
        else:
            tag = f"{item.get('name', '')} {item.get('model', '')}".lower()
            use_filtered = ("glm" in tag) or ("kimi" in tag)
        flt_item = QTableWidgetItem("")
        flt_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        flt_item.setCheckState(Qt.Checked if use_filtered else Qt.Unchecked)
        flt_item.setToolTip("勾选：喂颜色过滤后的黑白图（不带颜色提示）；不勾选：喂原图（带颜色提示）")
        self.tbl_pool.setItem(row, self.COL_USE_FILTERED, flt_item)

        self.tbl_pool.setItem(row, self.COL_NAME, QTableWidgetItem(str(item.get("name") or "")))

        combo = QComboBox()
        combo.addItem("OpenAI兼容", "openai_compatible")
        combo.addItem("Google Gemini", "gemini")
        combo.addItem("Anthropic", "anthropic")
        idx = combo.findData(str(item.get("provider") or "openai_compatible"))
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.tbl_pool.setCellWidget(row, self.COL_PROVIDER, combo)

        self.tbl_pool.setItem(row, self.COL_BASE_URL, QTableWidgetItem(str(item.get("base_url") or "")))
        self.tbl_pool.setItem(row, self.COL_MODEL, QTableWidgetItem(str(item.get("model") or "")))
        self.tbl_pool.setItem(row, self.COL_API_KEY, QTableWidgetItem(str(item.get("api_key") or "")))

        st_item = QTableWidgetItem("未测试")
        st_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        self.tbl_pool.setItem(row, self.COL_STATUS, st_item)

    def _load_model_pool(self) -> None:
        pool = self.config.get("trainer_model_pool")
        if not isinstance(pool, list) or not pool:
            pool = DEFAULT_MODEL_POOL
        self.tbl_pool.setRowCount(0)
        for item in pool:
            if isinstance(item, dict):
                self._insert_pool_row(item)

    def _collect_model_pool(self) -> List[Dict[str, Any]]:
        pool: List[Dict[str, Any]] = []
        for row in range(self.tbl_pool.rowCount()):
            chk = self.tbl_pool.item(row, self.COL_ENABLED)
            flt = self.tbl_pool.item(row, self.COL_USE_FILTERED)
            name = self.tbl_pool.item(row, self.COL_NAME)
            combo = self.tbl_pool.cellWidget(row, self.COL_PROVIDER)
            base_url = self.tbl_pool.item(row, self.COL_BASE_URL)
            model = self.tbl_pool.item(row, self.COL_MODEL)
            api_key = self.tbl_pool.item(row, self.COL_API_KEY)
            pool.append(
                {
                    "enabled": bool(chk and chk.checkState() == Qt.Checked),
                    "use_filtered": bool(flt and flt.checkState() == Qt.Checked),
                    "name": (name.text().strip() if name else ""),
                    "provider": (str(combo.currentData()) if isinstance(combo, QComboBox) else "openai_compatible"),
                    "base_url": (base_url.text().strip() if base_url else ""),
                    "model": (model.text().strip() if model else ""),
                    "api_key": (api_key.text().strip() if api_key else ""),
                }
            )
        return pool

    def _save_model_pool(self) -> List[Dict[str, Any]]:
        pool = self._collect_model_pool()
        self.config = load_config()
        self.config["trainer_model_pool"] = pool
        self.config["trainer_min_votes"] = self.spin_min_votes.value()
        self.config["trainer_cascade_vote"] = self.chk_cascade.isChecked()
        save_config(self.config)
        return pool

    def _add_model_row(self) -> None:
        self._insert_pool_row(
            {
                "enabled": True,
                "name": f"新模型{self.tbl_pool.rowCount() + 1}",
                "provider": "openai_compatible",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "model": "",
                "api_key": "",
            }
        )

    def _delete_selected_row(self) -> None:
        row = self.tbl_pool.currentRow()
        if row >= 0:
            self.tbl_pool.removeRow(row)

    def _reset_bailian_4_models(self) -> None:
        self.tbl_pool.setRowCount(0)
        for item in DEFAULT_MODEL_POOL:
            self._insert_pool_row(item)
        self.spin_min_votes.setValue(2)
        self.log_box.appendPlainText("已填入百炼 4 模型模板：qwen4-max / glm-5.4 / kimi-k3.1-pro / deepseek-v4.1-flash-1214，请在任意一行填入百炼 Key 后点「同步选中行Key到全部」。")

    def _sync_selected_key_to_all(self) -> None:
        row = self.tbl_pool.currentRow()
        if row < 0:
            row = 0
        if row >= self.tbl_pool.rowCount():
            return
        src_item = self.tbl_pool.item(row, self.COL_API_KEY)
        src_key = src_item.text().strip() if src_item else ""
        if not src_key:
            QMessageBox.information(self, "提示", "请先在当前选中行的「API Key」列填入密钥，再点同步。")
            return
        for r in range(self.tbl_pool.rowCount()):
            self.tbl_pool.setItem(r, self.COL_API_KEY, QTableWidgetItem(src_key))
        self.log_box.appendPlainText("已将选中行的 API Key 同步填入表格所有行。")

    def _test_pool_connections(self) -> None:
        pool = self._save_model_pool()
        targets: List[Tuple[int, Dict[str, Any]]] = []
        for idx, cfg in enumerate(pool):
            st = self.tbl_pool.item(idx, self.COL_STATUS)
            if not cfg.get("enabled"):
                if st:
                    st.setText("已禁用")
                continue
            if st:
                st.setText("测试中...")
            targets.append((idx, cfg))

        if not targets:
            QMessageBox.warning(self, "提示", "请至少勾选启用 1 个模型。")
            return

        self.btn_test_pool.setEnabled(False)
        self.btn_test_pool.setText("并发测试中...")
        self.pool_test_worker = _PoolApiTestWorker(targets, parent=self)
        self.pool_test_worker.finished_pool_test.connect(self._on_pool_test_done)
        self.pool_test_worker.start()

    def _on_pool_test_done(self, results: List[Tuple[int, bool, int, str]]) -> None:
        self.btn_test_pool.setEnabled(True)
        self.btn_test_pool.setText("一键测试所有启用模型")
        ok_cnt = 0
        pool = self._collect_model_pool()
        for row_idx, ok, ms, msg in results:
            st = self.tbl_pool.item(row_idx, self.COL_STATUS)
            name_item = self.tbl_pool.item(row_idx, self.COL_NAME)
            name = name_item.text() if name_item else f"行{row_idx + 1}"
            if ok:
                ok_cnt += 1
                if 0 <= row_idx < len(pool) and ms > 0:
                    self._model_ping_ms[model_cache_key(pool[row_idx])] = int(ms)
                if st:
                    st.setText(f"✓ {ms}ms")
                    st.setForeground(Qt.darkGreen)
            else:
                if st:
                    st.setText("✗ 失败")
                    st.setForeground(Qt.red)
                self.log_box.appendPlainText(f"  [测通失败] {name}: {msg}")
        self.log_box.appendPlainText(f"测通完成：{ok_cnt}/{len(results)} 个启用模型连接正常。")

    def _choose_invoice(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择任意一张电子发票 PDF", "", "发票文件 (*.pdf *.ofd *.xml)")
        if path:
            self.edit_invoice.setText(path)

    def _refresh_pending_buttons(self) -> None:
        try:
            cnt = count_pending_samples(self.samples_dir)
        except Exception:
            cnt = 0
        try:
            flag_cnt = count_review_flags(self.samples_dir)
        except Exception:
            flag_cnt = 0
        self.btn_revote_pending.setText(f"重投 Pending ({cnt})")
        self.btn_review_pending.setText(f"复核 Pending ({cnt})")
        self.btn_review_flags.setText(f"复核疑点 ({flag_cnt})")

    def _set_busy_ui(self, busy: bool) -> None:
        self.btn_start.setEnabled(not busy)
        self.btn_stop.setEnabled(busy)
        self.combo_mode.setEnabled(not busy)
        self.btn_revote_pending.setEnabled(not busy)
        self.btn_review_pending.setEnabled(not busy)
        self.btn_review_flags.setEnabled(not busy)
        if not busy:
            self.edit_confirm.setEnabled(False)
            self.btn_confirm_save.setEnabled(False)
            self.btn_confirm_skip.setEnabled(False)
            self.btn_review_delete.setEnabled(False)
            self._set_review_focus_mode(False)
            self._refresh_pending_buttons()

    def _start_collect(self) -> None:
        inv = self.edit_invoice.text().strip()
        if not inv or not Path(inv).exists():
            QMessageBox.warning(self, "提示", "请先选择 1 张有效的电子发票 PDF（用于触发国税页面显示验证码）。")
            return

        label_mode = str(self.combo_mode.currentData() or "pool_auto")
        pool = self._save_model_pool()
        min_votes = self.spin_min_votes.value()

        if label_mode in ("pool_auto", "pool_confirm"):
            valid_cnt = sum(
                1 for m in pool if m.get("enabled") and m.get("base_url") and m.get("model") and m.get("api_key")
            )
            if valid_cnt < min_votes:
                QMessageBox.warning(
                    self,
                    "可用模型不足",
                    f"当前已启用且填写完整的模型仅有 {valid_cnt} 个，小于「最少一致票数」({min_votes})。",
                )
                return

        self.progress.setValue(0)
        self._set_busy_ui(True)

        self.worker = CaptchaCollectorWorker(
            invoice_file=inv,
            output_dir=self.samples_dir,
            config=self.config,
            target_count=self.spin_count.value(),
            interval_sec=self.spin_interval.value(),
            label_mode=label_mode,
            model_pool=pool,
            min_votes=min_votes,
            cascade_vote=self.chk_cascade.isChecked(),
            latency_hints=dict(self._model_ping_ms),
            parent=self,
        )
        self.worker.log_message.connect(self.log_box.appendPlainText)
        self.worker.sample_preview.connect(self._on_preview)
        self.worker.await_human_confirm.connect(self._on_await_confirm)
        self.worker.stats_updated.connect(self._on_stats)
        self.worker.finished_collect.connect(self._on_finished)
        self.worker.fatal_error.connect(self._on_error)
        self.worker.start()

    def _start_revote_pending(self) -> None:
        cnt = count_pending_samples(self.samples_dir)
        if cnt == 0:
            QMessageBox.information(self, "提示", "当前 pending/ 目录没有待复核图片。")
            self._refresh_pending_buttons()
            return

        pool = self._save_model_pool()
        min_votes = self.spin_min_votes.value()
        valid_cnt = sum(
            1 for m in pool if m.get("enabled") and m.get("base_url") and m.get("model") and m.get("api_key")
        )
        if valid_cnt < min_votes:
            QMessageBox.warning(
                self,
                "可用模型不足",
                f"当前已启用且填写完整的模型仅有 {valid_cnt} 个，小于「最少一致票数」({min_votes})。",
            )
            return

        self.progress.setValue(0)
        self._set_busy_ui(True)
        self.revote_worker = PendingRevoteWorker(
            output_dir=self.samples_dir,
            model_pool=pool,
            min_votes=min_votes,
            cascade_vote=self.chk_cascade.isChecked(),
            latency_hints=dict(self._model_ping_ms),
            parent=self,
        )
        self.revote_worker.log_message.connect(self.log_box.appendPlainText)
        self.revote_worker.sample_preview.connect(self._on_preview)
        self.revote_worker.progress_updated.connect(self._on_revote_progress)
        self.revote_worker.finished_revote.connect(self._on_revote_finished)
        self.revote_worker.fatal_error.connect(self._on_error)
        self.revote_worker.start()

    def _on_revote_progress(self, done: int, total: int, promoted: int, still_pending: int) -> None:
        self.progress.setValue(int(done * 100 / max(1, total)))
        self.lbl_stats.setText(f"重投进度: {done}/{total} | 转正入库: {promoted} | 仍待复核: {still_pending}")

    def _on_revote_finished(self, promoted: int, still_pending: int) -> None:
        self._set_busy_ui(False)
        QMessageBox.information(
            self,
            "重投完成",
            f"pending/ 离线重投已结束：\n\n转正入库：{promoted} 张\n仍保留在 pending/：{still_pending} 张",
        )

    def _start_review_pending(self) -> None:
        items = load_pending_samples(self.samples_dir)
        if not items:
            QMessageBox.information(self, "提示", "当前 pending/ 目录没有待复核图片。")
            self._refresh_pending_buttons()
            return
        flag_rows = load_pending_flags(self.samples_dir)
        flag_map = {
            (r.get("filename") or "").strip().lower(): r
            for r in flag_rows
            if (r.get("filename") or "").strip()
        }
        tier_rank = {"trash": 0, "suspect": 1, "suggested": 2, "": 3}
        sev_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "": 3}
        merged: List[Dict[str, str]] = []
        tier_counts = Counter()
        for row in items:
            fn_l = (row.get("filename") or "").strip().lower()
            fl = flag_map.get(fn_l, {})
            tier = (fl.get("tier") or "").strip().lower()
            item = dict(row)
            item["_flag_tier"] = tier
            item["_suggested_label"] = (fl.get("suggested_label") or "").strip()
            item["_severity"] = (fl.get("severity") or "").strip()
            item["_issue_type"] = (fl.get("issue_type") or "").strip()
            item["_flag_reason"] = (fl.get("reason") or "").strip()
            tier_counts[tier] += 1
            merged.append(item)

        merged.sort(
            key=lambda r: (
                tier_rank.get(r.get("_flag_tier", ""), 3),
                sev_rank.get(r.get("_severity", ""), 3),
                (r.get("filename") or "").lower(),
            )
        )

        selected_items = merged
        selected_label = "全部"
        if flag_map:
            options: List[Tuple[str, str]] = [(f"全部 ({len(merged)})", "all")]
            for key, title in (
                ("trash", "仅建议废图"),
                ("suspect", "仅疑点"),
                ("suggested", "仅高把握建议"),
                ("", "仅未预筛"),
            ):
                if tier_counts.get(key, 0) > 0:
                    options.append((f"{title} ({tier_counts[key]})", key))
            labels = [lbl for lbl, _ in options]
            chosen, ok = QInputDialog.getItem(
                self,
                "选择 Pending 复核范围",
                "检测到 pending_flags.csv 预筛分档，请选择本轮要复核的档位：",
                labels,
                0,
                False,
            )
            if not ok:
                return
            chosen_key = dict(options).get(chosen, "all")
            selected_label = chosen
            if chosen_key != "all":
                selected_items = [r for r in merged if r.get("_flag_tier", "") == chosen_key]

        self._review_mode = "pending"
        self._review_queue = selected_items
        self._review_index = 0
        self._review_promoted = 0
        self._review_deleted = 0
        self.progress.setValue(0)
        self._set_busy_ui(True)
        self._set_review_focus_mode(True)
        self.log_box.appendPlainText(
            f"进入 pending/ 人工复核模式 [{selected_label}]：共 {len(selected_items)} 张（Enter入库，Esc跳过，Del删废图，F1采纳本地，F2采纳建议）。"
        )
        self._show_next_review_item()

    def _start_review_flags(self) -> None:
        items = load_review_flags(self.samples_dir)
        if not items:
            QMessageBox.information(self, "提示", "当前没有待处理的疑点清单（review_flags.csv 为空或不存在）。")
            self._refresh_pending_buttons()
            return
        self._review_mode = "flags"
        self._review_queue = items
        self._review_index = 0
        self._review_promoted = 0
        self._review_deleted = 0
        self.progress.setValue(0)
        self._set_busy_ui(True)
        self._set_review_focus_mode(True)
        self.log_box.appendPlainText(
            f"进入疑点复核模式（review_flags.csv）：共 {len(items)} 张（Enter覆盖，Esc跳过，Del删废图，F1采纳本地，F2采纳建议/原标）。"
        )
        self._show_next_review_item()

    def _show_next_review_item(self) -> None:
        total = len(self._review_queue)
        if self._review_index >= total:
            mode = self._review_mode
            promoted = self._review_promoted
            deleted = self._review_deleted
            self._review_mode = ""
            self._review_queue = []
            self._set_busy_ui(False)
            if mode == "flags":
                remain = count_review_flags(self.samples_dir)
                self.lbl_stats.setText(f"疑点复核结束 | 已更新: {promoted} | 已删除: {deleted} | 剩余疑点: {remain}")
                QMessageBox.information(
                    self,
                    "疑点复核完成",
                    f"本轮疑点复核结束：\n更新/确认：{promoted} 张\n删除废图：{deleted} 张\n剩余未处理疑点：{remain} 张",
                )
            else:
                self.lbl_stats.setText(
                    f"复核结束 | 本次转正: {promoted} 张 | 已移入回收站: {deleted} 张 | 剩余 pending: {count_pending_samples(self.samples_dir)}"
                )
                QMessageBox.information(
                    self,
                    "复核完成",
                    f"本轮人工复核完成：\n转正入库：{promoted} 张\n移入回收站：{deleted} 张\n剩余 pending：{count_pending_samples(self.samples_dir)} 张",
                )
            return

        row = self._review_queue[self._review_index]
        fname = (row.get("filename") or "").strip()
        if self._review_mode == "flags":
            proc_path, raw_path = verified_image_paths(self.samples_dir, fname)
            raw_b = raw_path.read_bytes() if (raw_path and raw_path.is_file()) else (
                proc_path.read_bytes() if (proc_path and proc_path.is_file()) else b""
            )
            proc_b = proc_path.read_bytes() if (proc_path and proc_path.is_file()) else raw_b
            cur_lbl = (row.get("current_label") or "").strip()
            sug_lbl = (row.get("suggested_label") or "").strip()
            sev = (row.get("severity") or "").strip()
            itype = (row.get("issue_type") or "").strip()
            prompt = row.get("prompt", "")
            reason = row.get("reason", "")
            local_p = row.get("local_pred", "")
            llm_p = f"原:{cur_lbl} | 建议:{sug_lbl or '-'} | {row.get('llm_pred', '')}"
            self._on_preview(
                raw_b,
                proc_b,
                f"[疑点 {self._review_index + 1}/{total} | {sev} {itype}] {prompt or '请输入全部文字'} | {reason}",
                local_p,
                llm_p,
            )
            self.progress.setValue(int(self._review_index * 100 / max(1, total)))
            self.lbl_stats.setText(
                f"疑点复核: {self._review_index + 1}/{total} | 已更新: {self._review_promoted} | 已删除: {self._review_deleted}"
            )
            self.edit_confirm.setText(sug_lbl or cur_lbl)
            self.btn_review_delete.setEnabled(True)
        else:
            proc_path, raw_path = pending_image_paths(self.samples_dir, fname)
            raw_b = raw_path.read_bytes() if raw_path.is_file() else (proc_path.read_bytes() if proc_path.is_file() else b"")
            proc_b = proc_path.read_bytes() if proc_path.is_file() else raw_b
            prompt = row.get("prompt", "")
            local_p = row.get("local_pred", "")
            llm_p = row.get("llm_pred", "")
            reason = row.get("_flag_reason") or row.get("reason", "")
            tier = row.get("_flag_tier", "")
            tier_zh = {"trash": "建议废图", "suspect": "疑点", "suggested": "高把握建议"}.get(tier, "未预筛")
            itype = row.get("_issue_type", "")
            sug_lbl = row.get("_suggested_label", "")
            tag = f"{tier_zh} {itype}".strip()
            disp_llm = f"建议:{sug_lbl or '-'} | {llm_p}" if sug_lbl else llm_p
            self._on_preview(
                raw_b,
                proc_b,
                f"[Pending {self._review_index + 1}/{total} | {tag}] {prompt or '请输入全部文字'} | {reason}",
                local_p,
                disp_llm,
            )
            self.progress.setValue(int(self._review_index * 100 / max(1, total)))
            self.lbl_stats.setText(
                f"人工复核: {self._review_index + 1}/{total} | 转正: {self._review_promoted} | 已移回收站: {self._review_deleted}"
            )
            self.edit_confirm.setText(sug_lbl or local_p)
            self.btn_review_delete.setEnabled(True)

        self.btn_review_prev.setEnabled(self._review_index > 0)
        self.edit_confirm.setEnabled(True)
        self.btn_confirm_save.setEnabled(True)
        self.btn_confirm_skip.setEnabled(True)
        self.edit_confirm.setFocus()
        self.edit_confirm.selectAll()

    def _stop_collect(self) -> None:
        if self._review_mode:
            mode = self._review_mode
            promoted = self._review_promoted
            deleted = self._review_deleted
            self._review_mode = ""
            self._review_queue = []
            self._set_busy_ui(False)
            if mode == "flags":
                self.log_box.appendPlainText(f"已退出疑点复核（已更新 {promoted} 张，已移入回收站 {deleted} 张）。")
            else:
                self.log_box.appendPlainText(f"已退出 pending/ 人工复核（本次转正 {promoted} 张，已移入回收站 {deleted} 张）。")
            return
        if self.revote_worker and self.revote_worker.isRunning():
            self.log_box.appendPlainText("正在停止离线重投...")
            self.revote_worker.request_stop()
            return
        if self.worker and self.worker.isRunning():
            self.log_box.appendPlainText("正在停止采集（队内未及投票的图将自动存 pending/）...")
            self.worker.request_stop()

    def _render_bytes(self, lbl: QLabel, data: bytes) -> None:
        pix = QPixmap()
        if pix.loadFromData(data):
            lbl.setPixmap(pix.scaled(max(1, lbl.width() - 12), max(1, lbl.height() - 12), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _on_preview(self, raw_b: bytes, proc_b: bytes, prompt: str, local_p: str, llm_p: str) -> None:
        self.lbl_prompt.setText(self._format_prompt_html(prompt))
        self._render_bytes(self.lbl_raw_img, raw_b)
        self._render_bytes(self.lbl_proc_img, proc_b)
        self.lbl_preds.setText(self._format_preds_html(local_p, llm_p))

    def _on_await_confirm(self, raw_b: bytes, proc_b: bytes, prompt: str, local_p: str, llm_p: str) -> None:
        self._on_preview(raw_b, proc_b, prompt, local_p, llm_p)
        self.edit_confirm.setText(llm_p or local_p)
        self.edit_confirm.setEnabled(True)
        self.btn_confirm_save.setEnabled(True)
        self.btn_confirm_skip.setEnabled(True)
        self.btn_review_delete.setEnabled(False)
        self.edit_confirm.setFocus()
        self.edit_confirm.selectAll()

    def _on_confirm_save(self) -> None:
        val = self.edit_confirm.text().strip()
        if not val:
            return
        self.edit_confirm.setEnabled(False)
        self.btn_confirm_save.setEnabled(False)
        self.btn_confirm_skip.setEnabled(False)
        self.btn_review_delete.setEnabled(False)
        if self._review_mode == "flags":
            row = self._review_queue[self._review_index]
            fname = (row.get("filename") or "").strip()
            try:
                old_fn, new_fn = update_verified_sample_label(self.samples_dir, fname, val, note="人工疑点复核")
                self._review_promoted += 1
                self.log_box.appendPlainText(f"  [疑点更新] {old_fn} -> {new_fn}")
            except Exception as exc:
                self.log_box.appendPlainText(f"  [疑点更新错误] {fname}: {exc}")
            self._review_index += 1
            self._show_next_review_item()
            return
        if self._review_mode == "pending":
            row = self._review_queue[self._review_index]
            fname = (row.get("filename") or "").strip()
            try:
                promote_pending_sample(self.samples_dir, fname, val)
                self._review_promoted += 1
                self.log_box.appendPlainText(f"  [复核转正] {fname} -> {val.upper()}")
            except Exception as exc:
                self.log_box.appendPlainText(f"  [复核错误] {fname}: {exc}")
            self._review_index += 1
            self._show_next_review_item()
            return
        if self.worker:
            self.worker.submit_human_confirm("save", val)

    def _on_confirm_skip(self) -> None:
        self.edit_confirm.setEnabled(False)
        self.btn_confirm_save.setEnabled(False)
        self.btn_confirm_skip.setEnabled(False)
        self.btn_review_delete.setEnabled(False)
        if self._review_mode:
            if self._review_mode == "flags":
                row = self._review_queue[self._review_index]
                self.log_box.appendPlainText(f"  [跳过保留] {(row.get('filename') or '').strip()}（保留原标签与疑点标记）")
            self._review_index += 1
            self._show_next_review_item()
            return
        if self.worker:
            self.worker.submit_human_confirm("skip", "")

    def _on_review_delete(self, confirm: bool = True) -> None:
        if self._review_mode not in ("flags", "pending"):
            return
        row = self._review_queue[self._review_index]
        fname = (row.get("filename") or "").strip()
        is_pending = self._review_mode == "pending"
        target_pool = "pending" if is_pending else "verified"
        if confirm:
            csv_note = "pending.csv 与 pending_flags.csv" if is_pending else "labels.csv（首次操作自动备份 labels.csv.review_bak）"
            ans = QMessageBox.question(
                self,
                "确认移入回收站",
                f"确定移除该样本并移入可回退目录 captcha_samples/_trash/{target_pool}/（同时从 {csv_note} 移除并记录 deleted_log.csv）？\n\n{fname}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
        self.edit_confirm.setEnabled(False)
        self.btn_confirm_save.setEnabled(False)
        self.btn_confirm_skip.setEnabled(False)
        self.btn_review_delete.setEnabled(False)
        try:
            if is_pending:
                delete_pending_sample(self.samples_dir, fname)
            else:
                delete_verified_sample(self.samples_dir, fname)
            self._review_deleted += 1
            self.log_box.appendPlainText(f"  [已移入回收站:{target_pool}] {fname}")
        except Exception as exc:
            self.log_box.appendPlainText(f"  [删图错误] {fname}: {exc}")
        self._review_index += 1
        self._show_next_review_item()

    def _on_stats(self, saved: int, pending: int, in_flight: int, target: int, hits: int, evaluated: int) -> None:
        fetched = saved + pending + in_flight
        pct = int(fetched * 100 / max(1, target))
        self.progress.setValue(min(100, pct))
        acc = (hits * 100.0 / evaluated) if evaluated else 0.0
        acc_str = f"{acc:.1f}% ({hits}/{evaluated})" if evaluated else "--%"
        self.lbl_stats.setText(
            f"已抓: {fetched}/{target} | 入库: {saved} | 待复核: {pending} | 队列: {in_flight} | 本地准确率: {acc_str}"
        )
        self._refresh_pending_buttons()

    def _on_finished(self, out_dir: str) -> None:
        self._set_busy_ui(False)
        pend_total = count_pending_samples(self.samples_dir)
        QMessageBox.information(
            self,
            "采集结束",
            f"验证码样本已保存到：\n{out_dir}\\processed\n\n"
            f"当前 pending/ 待复核：{pend_total} 张（可点「重投 Pending」或「复核 Pending」继续消化）。\n"
            "点击右上角「生成训练命令」即可用 dddd_trainer 微调导出专属 ONNX 模型。",
        )

    def _on_error(self, msg: str) -> None:
        self._set_busy_ui(False)
        self.log_box.appendPlainText(f"[错误] {msg}")
        QMessageBox.critical(self, "采集出错", msg)

    def _open_samples_dir(self) -> None:
        self.samples_dir.mkdir(parents=True, exist_ok=True)
        path = str(self.samples_dir)
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])

    def _show_train_guide(self) -> None:
        proc_dir = str((self.samples_dir / "processed").resolve())
        models_dir = str((BASE_DIR / "models").resolve())
        guide = (
            "1. 克隆并安装 dddd_trainer：\n"
            "   git clone https://github.com/sml2h3/dddd_trainer.git\n"
            "   cd dddd_trainer && pip install -r requirements.txt\n\n"
            "2. 创建项目并导入刚才采集的预处理样本：\n"
            "   python app.py create chinatax_ocr\n"
            f'   python app.py cache chinatax_ocr "{proc_dir}"\n\n'
            "3. 开始微调训练（验证集准确率到 90%+ 后按 Ctrl+C 停止）：\n"
            "   python app.py train chinatax_ocr\n\n"
            "4. 把 projects/chinatax_ocr/models/ 下生成的 .onnx 重命名为 chinatax_ocr.onnx，\n"
            f"   连同 charsets.json 一起复制到：\n   {models_dir}\n\n"
            "主程序下次启动本地离线识别时，会自动优先加载你的专属 ONNX 模型！"
        )
        QMessageBox.information(self, "dddd_trainer 微调与部署步骤", guide)


def main() -> int:
    app = QApplication(sys.argv)
    apply_fluent_theme(app)
    win = TrainerWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())