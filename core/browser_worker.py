from __future__ import annotations

import hashlib
import random
import re
import shutil
import threading
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image
from PySide6.QtCore import QThread, Signal

from core.archive_manager import (
    ARCHIVE_ROOT_NAME,
    RESULT_PDF_DIR_NAME,
    STAGING_RESULTS_DIR_NAME,
    archive_verified_invoices,
)
from core.captcha_solver import create_captcha_solver
from core.config_manager import load_selectors
from core.excel_exporter import StateManager, export_to_excel
from core.models import (
    FAILED_STATUSES,
    InvoiceRecord,
    InvoiceType,
    RETRYABLE_STATUSES,
    TERMINAL_SUCCESS_STATUSES,
    VerifyStatus,
    format_total_time,
)

# 查验结果页出现的强特征关键词（即便结果不放在特定 dialog 里，也能精准识别已出结果）
RESULT_TEXT_SIGNALS = (
    "当日查验次数",
    "查验时间",
    "查验次数",
    "发票查验明细",
    "购买方信息",
    "销售方信息",
    "价税合计",
    "查无此票",
)

# 网页繁忙 / 限流 / 网关异常关键词
WEB_BUSY_TEXT_KEYWORDS = (
    "访问过于频繁",
    "请稍后再试",
    "系统繁忙",
    "服务器繁忙",
    "操作频繁",
    "网络异常",
    "当前查验人数较多",
)
WEB_BUSY_GATEWAY_PATTERN = re.compile(
    r"(?:502\s*Bad\s*Gateway|503\s*Service\s*Unavailable|504\s*Gateway\s*Time-?out|"
    r"Bad\s*Gateway|Service\s*Unavailable|Gateway\s*Time-?out)",
    re.IGNORECASE,
)
WEB_BUSY_CODE_PATTERN = re.compile(r"(?<![\d.])(502|503|504)(?![\d.])")
BUSY_WAIT_SECONDS = 90
BUSY_MAX_RETRIES = 3


class WebBusyError(RuntimeError):
    """检测到网页繁忙 / 限流时抛出，由主循环统一进入 90 秒可中断等待并重试。"""


def match_web_busy_keyword(text: str) -> str:
    """在页面/弹窗文本中匹配网页繁忙关键词，命中返回关键词，否则返回空字符串。"""
    if not text:
        return ""
    for kw in WEB_BUSY_TEXT_KEYWORDS:
        if kw in text:
            return kw
    if WEB_BUSY_GATEWAY_PATTERN.search(text):
        m = WEB_BUSY_CODE_PATTERN.search(text)
        return m.group(1) if m else "网关错误"
    # 纯数字 502/503/504 仅在短文本（错误页/弹窗）中匹配，避免误伤发票号码与金额
    if len(text) <= 600:
        m = WEB_BUSY_CODE_PATTERN.search(text)
        if m:
            return m.group(1)
    return ""


def _safe_filename(name: str, max_len: int = 80) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", name).strip()
    return cleaned[:max_len] if len(cleaned) > max_len else cleaned


def _bytes_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _launch_browser(p, headless: bool, slow_mo_ms: int, window_mode: str = "normal", log_cb=None):
    """
    优先复用系统自带的 Microsoft Edge 或 Google Chrome，
    避免发给别人使用时还要额外下载 150MB 的 Playwright Chromium。
    """
    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
    ]
    if not headless and window_mode == "minimized":
        args.append("--start-minimized")
    for channel, label in (("msedge", "Microsoft Edge"), ("chrome", "Google Chrome")):
        try:
            browser = p.chromium.launch(
                channel=channel,
                headless=headless,
                slow_mo=slow_mo_ms,
                args=args,
            )
            if log_cb:
                log_cb(f"已调用系统自带浏览器: {label}")
            return browser
        except Exception:
            continue

    if log_cb:
        log_cb("未检测到系统 Edge/Chrome，回退使用 Playwright 内置 Chromium...")
    return p.chromium.launch(
        headless=headless,
        slow_mo=slow_mo_ms,
        args=args,
    )


def _normalize_selectors(selectors: Any) -> List[str]:
    if isinstance(selectors, str):
        return [selectors] if selectors.strip() else []
    if isinstance(selectors, list):
        return [s for s in selectors if isinstance(s, str) and s.strip()]
    return []


def _find_visible_now(page, selectors: Any):
    """立即检查候选选择器列表中是否有当前已可见元素（不阻塞）。"""
    for sel in _normalize_selectors(selectors):
        try:
            loc = page.locator(sel).first
            if loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def _wait_first_visible(page, selectors: Any, timeout_ms: int = 10000):
    """
    真正轮询等待任意一个候选选择器变为可见状态（修复 Playwright is_visible 不等待的问题）。
    """
    candidates = _normalize_selectors(selectors)
    if not candidates:
        return None
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while True:
        loc = _find_visible_now(page, candidates)
        if loc is not None:
            return loc
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def _read_visible_text_now(page, selectors: Any) -> str:
    loc = _find_visible_now(page, selectors)
    if loc is None:
        return ""
    try:
        return (loc.inner_text() or "").strip()
    except Exception:
        return ""


def _is_image_loaded(img_loc) -> bool:
    """确认验证码 <img> 已真正加载完成且尺寸正常，避免截到空白图或未刷新完的旧图。"""
    try:
        return bool(
            img_loc.evaluate(
                "el => el.tagName !== 'IMG' || (el.complete && el.naturalWidth > 20 && el.naturalHeight > 10)"
            )
        )
    except Exception:
        return True


def _get_image_src(img_loc) -> str:
    try:
        return str(img_loc.get_attribute("src") or "")
    except Exception:
        return ""


def _wait_element_animation_settled(page, loc, max_wait_sec: float = 2.5) -> None:
    """
    等待 TDesign / Element 弹窗的缩放与淡入动画彻底结束（opacity >= 0.98 且位置尺寸连续稳定），
    防止在弹窗半透明缩放过渡帧截图导致结果 PDF 模糊、半透明叠底或回退成整页截图。
    """
    if loc is None:
        try:
            page.wait_for_timeout(700)
        except Exception:
            pass
        return

    deadline = time.monotonic() + max_wait_sec
    last_box = None
    stable_hits = 0

    while time.monotonic() < deadline:
        try:
            if not loc.is_visible():
                time.sleep(0.15)
                continue
            opacity = float(
                loc.evaluate(
                    """el => {
                        let cur = el;
                        let minOp = 1.0;
                        while (cur && cur.nodeType === 1) {
                            const op = parseFloat(window.getComputedStyle(cur).opacity || '1');
                            if (!isNaN(op) && op < minOp) minOp = op;
                            cur = cur.parentElement;
                        }
                        return minOp;
                    }"""
                )
            )
            box = loc.bounding_box()
            if opacity >= 0.98 and box and box.get("width", 0) >= 360 and box.get("height", 0) >= 240:
                rounded = (
                    round(box["x"]),
                    round(box["y"]),
                    round(box["width"]),
                    round(box["height"]),
                )
                if rounded == last_box:
                    stable_hits += 1
                    if stable_hits >= 2:
                        break
                else:
                    last_box = rounded
                    stable_hits = 0
        except Exception:
            break
        time.sleep(0.15)

    # 动画稳定后再给图片/二维码/字体留 350ms 渲染缓冲
    try:
        page.wait_for_timeout(350)
    except Exception:
        pass


def _save_page_as_pdf(page, result_loc, pdf_path: Path) -> None:
    """
    将查验结果保存为 PDF：
    1. 先等待结果弹窗缩放/淡入动画彻底完成（opacity=1 且尺寸稳定）；
    2. 优先高清截取完整的查验结果弹窗容器（animations="disabled"，不带背后查询表单）；
    3. 否则尝试原生 page.pdf() 或整页截图封装为 PDF。
    """
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    # 优先锁定最完整的弹窗外框（含查验时间/次数标题栏与明细主体）
    capture_loc = result_loc
    try:
        dialog_loc = _find_visible_now(page, [".t-dialog", ".t-dialog__body", ".el-dialog", ".ant-modal-content"])
        if dialog_loc is not None:
            capture_loc = dialog_loc
    except Exception:
        pass

    _wait_element_animation_settled(page, capture_loc, max_wait_sec=2.5)

    # 1. 优先截取清晰的结果弹窗区域
    if capture_loc is not None:
        try:
            if capture_loc.is_visible():
                img_bytes = capture_loc.screenshot(type="png", animations="disabled")
                image = Image.open(BytesIO(img_bytes)).convert("RGB")
                image.save(str(pdf_path), "PDF", resolution=150.0)
                return
        except Exception:
            pass

    # 2. 其次尝试浏览器原生打印 PDF（无头模式下生效）
    try:
        page.pdf(
            path=str(pdf_path),
            format="A4",
            print_background=True,
            margin={"top": "10mm", "bottom": "10mm", "left": "10mm", "right": "10mm"},
        )
        return
    except Exception:
        pass

    # 3. 最终保底：整页高清截图封装为 PDF
    img_bytes = page.screenshot(full_page=True, type="png", animations="disabled")
    image = Image.open(BytesIO(img_bytes)).convert("RGB")
    image.save(str(pdf_path), "PDF", resolution=150.0)


class VerifyWorker(QThread):
    """后台 Playwright 查验工作线程，通过信号槽与 PySide6 主界面安全通信。"""

    log_message = Signal(str)
    record_updated = Signal(int, object)
    progress_updated = Signal(int, int)
    captcha_required = Signal(bytes, str, str)
    finished_all = Signal(str)
    fatal_error = Signal(str)
    busy_state_changed = Signal(int, int)  # (行号, 剩余秒数；0 表示繁忙等待结束/清除)

    def __init__(
        self,
        records: List[InvoiceRecord],
        output_dir: str | Path,
        config: Dict[str, Any],
        retry_failed_only: bool = False,
        source_root: str | Path | None = None,
        archive_enabled: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.records = records
        self.output_dir = Path(output_dir)
        self.config = config
        self.retry_failed_only = retry_failed_only
        self.source_root = str(source_root) if source_root else ""
        self.archive_enabled = bool(archive_enabled)

        self._stop_event = threading.Event()
        self._manual_event = threading.Event()
        self._manual_action: str = "skip"
        self._manual_code: str = ""

    def request_stop(self) -> None:
        self._stop_event.set()
        self._manual_action = "skip"
        self._manual_event.set()

    def provide_manual_captcha(self, action: str, code: str = "") -> None:
        self._manual_action = action
        self._manual_code = code.strip()
        self._manual_event.set()

    def _wait_manual_captcha(self, img_bytes: bytes, prompt_text: str, file_name: str) -> Tuple[str, str]:
        self._manual_event.clear()
        self._manual_action = "skip"
        self._manual_code = ""
        self.captcha_required.emit(img_bytes, prompt_text, file_name)
        self._manual_event.wait()
        return self._manual_action, self._manual_code

    def run(self) -> None:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError:
            self.fatal_error.emit("缺少 Playwright 运行组件，请检查安装包完整性。")
            return

        try:
            selectors = load_selectors()
        except Exception as exc:
            self.fatal_error.emit(f"加载 selectors.yaml 失败: {exc}")
            return

        solver = create_captcha_solver(self.config)
        state_mgr = StateManager(self.output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        target_url = self.config.get(
            "target_url",
            "https://inv-veri.chinatax.gov.cn/fpcygzfw/national-invoice-check",
        )
        browser_cfg = self.config.get("browser", {})
        window_mode = str(browser_cfg.get("window_mode", "normal") or "normal")
        headless = bool(browser_cfg.get("headless", False)) or (window_mode == "headless")
        prefer_platform_import = bool(browser_cfg.get("prefer_platform_import", True))
        timeout_ms = int(browser_cfg.get("timeout_ms", 20000))
        slow_mo_ms = int(browser_cfg.get("slow_mo_ms", 80))
        delay_min = float(browser_cfg.get("delay_min_sec", 3.0))
        delay_max = float(browser_cfg.get("delay_max_sec", 6.0))

        captcha_cfg = self.config.get("captcha", {})
        captcha_mode = captcha_cfg.get("mode", "local_ocr")
        max_auto_retries = 0 if captcha_mode == "manual_only" else int(captcha_cfg.get("max_auto_retries", 3))

        queue_indices: List[int] = []
        for idx, rec in enumerate(self.records):
            if rec.status in TERMINAL_SUCCESS_STATUSES:
                continue
            suffix = Path(rec.file_path).suffix.lower()
            can_try_import = prefer_platform_import and suffix in (".pdf", ".ofd", ".xml")
            if rec.status == VerifyStatus.SKIPPED_SCANNED and not can_try_import:
                continue
            if rec.status == VerifyStatus.FAILED_PARSE and not can_try_import:
                continue
            if self.retry_failed_only and rec.status not in RETRYABLE_STATUSES:
                continue
            if rec.is_verify_ready() or can_try_import:
                queue_indices.append(idx)

        total_tasks = len(queue_indices)
        # 输出分层：勾选归档时结果先写暂存子目录，收尾归档后删除；未勾选时统一存放 查验结果PDF/<相对路径>/
        result_root = self.output_dir / (
            STAGING_RESULTS_DIR_NAME if self.archive_enabled else RESULT_PDF_DIR_NAME
        )
        if total_tasks == 0:
            self.log_message.emit("没有待查验的发票，直接导出当前台账。")
            self._finalize_and_emit()
            return

        self.log_message.emit(f"启动浏览器，待查验队列共 {total_tasks} 张发票...")

        completed = 0
        try:
            with sync_playwright() as p:
                browser = _launch_browser(
                    p,
                    headless=headless,
                    slow_mo_ms=slow_mo_ms,
                    window_mode=window_mode,
                    log_cb=self.log_message.emit,
                )
                context = browser.new_context(
                    ignore_https_errors=True,
                    viewport={"width": 1366, "height": 900},
                )
                page = context.new_page()
                page.set_default_timeout(timeout_ms)

                # 默认以前台正常窗口打开；仅当用户显式选择「最小化至任务栏运行」时才最小化
                if not headless and window_mode == "minimized":
                    try:
                        cdp = context.new_cdp_session(page)
                        win_info = cdp.send("Browser.getWindowForTarget")
                        win_id = win_info.get("windowId")
                        if win_id is not None:
                            cdp.send(
                                "Browser.setWindowBounds",
                                {"windowId": win_id, "bounds": {"windowState": "minimized"}},
                            )
                        self.log_message.emit("浏览器已最小化至任务栏运行（随时可点击任务栏图标查看）。")
                    except Exception:
                        pass
                elif headless:
                    self.log_message.emit("浏览器正以无窗口静默模式在后台运行。")
                else:
                    self.log_message.emit("浏览器以前台窗口运行。")

                self.log_message.emit(f"正在打开查验平台并等待页面渲染完成: {target_url}")
                page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)

                # 真正等待 SPA 表单渲染完成，避免第 1 张发票过早开始查验
                ready_loc = _wait_first_visible(
                    page,
                    selectors.get("invoice_number_input", []),
                    timeout_ms=max(timeout_ms, 25000),
                )
                if ready_loc is None:
                    self.log_message.emit("警告：页面首次加载较慢，仍在尝试继续...")
                else:
                    page.wait_for_timeout(800)
                    self.log_message.emit("查验页面已就绪，开始逐张查验。")

                for step_num, idx in enumerate(queue_indices):
                    if self._stop_event.is_set():
                        self.log_message.emit("已收到停止指令，中断后续查验。")
                        break

                    rec = self.records[idx]
                    rec.status = VerifyStatus.RUNNING
                    rec.extra["busy_waiting"] = False
                    rec.message = "正在准备平台导入..." if prefer_platform_import else "正在填写发票信息..."
                    self.record_updated.emit(idx, rec)
                    self.log_message.emit(f"[{step_num + 1}/{total_tasks}] 开始查验: {rec.file_name} ({rec.invoice_type.value})")

                    busy_retries = 0
                    stopped_while_waiting = False
                    file_start_ts = time.perf_counter()
                    while not self._stop_event.is_set():
                        try:
                            self._verify_single_invoice(
                                idx=idx,
                                context=context,
                                page=page,
                                rec=rec,
                                selectors=selectors,
                                solver=solver,
                                max_auto_retries=max_auto_retries,
                                result_root=result_root,
                                target_url=target_url,
                                timeout_ms=timeout_ms,
                                prefer_platform_import=prefer_platform_import,
                            )
                            break
                        except WebBusyError as exc:
                            if busy_retries >= BUSY_MAX_RETRIES:
                                rec.extra["busy_waiting"] = False
                                rec.status = VerifyStatus.FAILED_WEB_BUSY
                                rec.message = f"失败（网页繁忙）：{exc}（已重试 {BUSY_MAX_RETRIES} 次仍繁忙）"
                                self.log_message.emit(f"  -> {rec.message}，跳过该发票继续下一张。")
                                self.busy_state_changed.emit(idx, 0)
                                self.record_updated.emit(idx, rec)
                                break

                            busy_retries += 1
                            proceed = self._wait_web_busy(idx, rec, page, selectors, str(exc), busy_retries)
                            if not proceed:
                                rec.extra["busy_waiting"] = False
                                rec.status = VerifyStatus.PENDING
                                rec.message = "用户手动停止（网页繁忙等待已中断）"
                                self.record_updated.emit(idx, rec)
                                stopped_while_waiting = True
                                break

                            # 恢复查验页后自动重试当前发票
                            rec.status = VerifyStatus.RUNNING
                            rec.message = f"网页繁忙等待结束，开始第 {busy_retries} 次重试..."
                            self.record_updated.emit(idx, rec)
                            self.log_message.emit(
                                f"  -> 等待结束，开始第 {busy_retries}/{BUSY_MAX_RETRIES} 次重试当前发票..."
                            )
                            try:
                                page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                                _wait_first_visible(
                                    page,
                                    selectors.get("invoice_number_input", []),
                                    timeout_ms=max(timeout_ms, 15000),
                                )
                            except Exception:
                                pass
                        except Exception as exc:
                            rec.status = VerifyStatus.FAILED_VERIFY
                            rec.message = f"查验过程异常: {exc}"
                            self.log_message.emit(f"  -> 失败: {rec.message}")
                            break

                    rec.extra["busy_waiting"] = False
                    if stopped_while_waiting:
                        rec.elapsed_sec = 0.0
                    else:
                        rec.elapsed_sec = round(max(0.0, time.perf_counter() - file_start_ts), 1)
                    rec.verify_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    state_mgr.update_record(rec)
                    self.record_updated.emit(idx, rec)

                    if stopped_while_waiting:
                        self.log_message.emit("已收到停止指令，中断后续查验。")
                        break

                    completed += 1
                    self.progress_updated.emit(completed, total_tasks)

                    if (
                        rec.status == VerifyStatus.FAILED_WEB_BUSY
                        and step_num < total_tasks - 1
                        and not self._stop_event.is_set()
                    ):
                        # 繁忙失败后恢复主查验页，继续下一张
                        try:
                            page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                            _wait_first_visible(
                                page,
                                selectors.get("invoice_number_input", []),
                                timeout_ms=max(timeout_ms, 15000),
                            )
                        except Exception:
                            pass

                    if step_num < total_tasks - 1 and not self._stop_event.is_set():
                        wait_s = random.uniform(max(0.5, delay_min), max(delay_min, delay_max))
                        self.log_message.emit(f"  -> 等待 {wait_s:.1f} 秒后继续下一张...")
                        for _ in range(int(wait_s * 10)):
                            if self._stop_event.is_set():
                                break
                            time.sleep(0.1)

                browser.close()
        except Exception as exc:
            self.fatal_error.emit(f"浏览器运行失败: {exc}")
            return

        self._finalize_and_emit()

    def _finalize_and_emit(self) -> None:
        """
        统一收尾：
        - 勾选归档：按 已归档_日期-金额/<相对路径>/ 成对保存改名副本，并清理外层重复的 *_查验结果.pdf；
        - 未勾选归档：结果 PDF 保留在 查验结果PDF/<相对路径>/，顶层仅 state.json、台账与子文件夹；
        - 同步最终状态到 state.json，导出唯一一份总 Excel 汇总台账。
        """
        if self.archive_enabled:
            try:
                archive_verified_invoices(
                    self.records,
                    self.output_dir,
                    log_cb=self.log_message.emit,
                    source_root=self.source_root or None,
                )
            except Exception as exc:
                self.log_message.emit(f"[归档] 一键改名归档失败: {exc}")
            # 归档完成后不再保留任何暂存的原始查验结果 PDF
            try:
                shutil.rmtree(self.output_dir / STAGING_RESULTS_DIR_NAME, ignore_errors=True)
            except Exception:
                pass
        else:
            for rec in self.records:
                for key in (
                    "archive_original_name",
                    "archive_result_name",
                    "archive_pending_check",
                    "archived",
                    "archive_rel_folder",
                ):
                    rec.extra.pop(key, None)
            try:
                shutil.rmtree(self.output_dir / STAGING_RESULTS_DIR_NAME, ignore_errors=True)
            except Exception:
                pass

        try:
            StateManager(self.output_dir).sync_records(self.records)
        except Exception as exc:
            self.log_message.emit(f"[状态] 同步 state.json 失败: {exc}")

        excel_path = export_to_excel(self.records, self.output_dir)
        total_elapsed = sum(max(0.0, float(rec.elapsed_sec or 0.0)) for rec in self.records)
        total_fmt = format_total_time(total_elapsed)
        self.log_message.emit(
            f"查验任务结束，汇总台账已导出: {excel_path.name}，总用时: {total_fmt}"
        )
        self.finished_all.emit(str(excel_path))

    # ------------------------------------------------------------------
    # 网页繁忙 / 限流检测：统一关闭弹窗 → 固定等待 90 秒（可中断）→ 自动重试
    # ------------------------------------------------------------------
    def _detect_web_busy(self, page, selectors: Optional[Dict[str, Any]] = None) -> str:
        """识别常见繁忙/限流弹窗、Toast 或页面文本，返回命中的关键词（未命中返回空串）。"""
        sel_map = selectors or {}
        probe_selectors: List[str] = []
        for key in ("error_toast", "busy_dialog", "result_container"):
            probe_selectors.extend(_normalize_selectors(sel_map.get(key, [])))
        probe_selectors.extend([
            ".t-dialog__body",
            ".t-dialog",
            ".el-message",
            ".el-message-box__message",
            ".ant-modal-body",
            ".t-message__list .t-message",
        ])
        seen_texts = []
        for sel in probe_selectors:
            try:
                loc = page.locator(sel).first
                if loc.is_visible():
                    txt = (loc.inner_text() or "").strip()
                    if txt and txt not in seen_texts:
                        seen_texts.append(txt)
            except Exception:
                continue
        for txt in seen_texts:
            hit = match_web_busy_keyword(txt)
            if hit:
                return hit
        # 兜底：检查页面标题与正文（含 502/503/504 错误页、弹窗文案等）
        try:
            title = str(page.title() or "")
            hit = match_web_busy_keyword(title)
            if hit:
                return hit
        except Exception:
            pass
        try:
            body_text = (page.locator("body").inner_text() or "").strip()
            # 结果页/明细页优先保留原始结果，避免正常结果被误判
            if not any(sig in body_text for sig in ("发票查验明细", "当日查验次数")):
                hit = match_web_busy_keyword(body_text)
                if hit:
                    return hit
        except Exception:
            pass
        return ""

    def _raise_if_web_busy(self, page, selectors: Optional[Dict[str, Any]] = None) -> None:
        reason = self._detect_web_busy(page, selectors)
        if reason:
            raise WebBusyError(reason)

    def _try_close_busy_popup(self, page) -> None:
        """优先自动尝试关闭繁忙提示弹窗：确定/关闭按钮，最后 Enter/Escape 兜底。"""
        close_selectors = [
            ".t-dialog__footer button:has-text('确定')",
            ".t-dialog__footer button:has-text('关闭')",
            ".t-dialog__footer button:has-text('我知道了')",
            ".t-dialog__close",
            ".t-message__close",
            ".el-message-box__btns button:has-text('确定')",
            ".ant-modal-close",
            "button:has-text('确定')",
            "button:has-text('我知道了')",
            "button:has-text('关闭')",
        ]
        clicked = False
        for sel in close_selectors:
            try:
                loc = page.locator(sel).first
                if loc.is_visible():
                    loc.click(timeout=1500)
                    page.wait_for_timeout(250)
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            try:
                page.keyboard.press("Enter")
                page.wait_for_timeout(150)
                page.keyboard.press("Escape")
                page.wait_for_timeout(150)
            except Exception:
                pass

    def _wait_web_busy(
        self,
        idx: int,
        rec: InvoiceRecord,
        page,
        selectors: Dict[str, Any],
        reason: str,
        retry_no: int,
    ) -> bool:
        """
        执行固定 90 秒的可中断倒计时等待：
        - 每秒向界面推送剩余秒数并写入日志；
        - 用户点击「停止」时立刻退出等待，返回 False。
        """
        rec.extra["busy_waiting"] = True
        rec.message = f"检测到网页繁忙「{reason}」，固定等待 {BUSY_WAIT_SECONDS}s（第 {retry_no}/{BUSY_MAX_RETRIES} 次重试）"
        self.record_updated.emit(idx, rec)
        self.log_message.emit(
            f"  -> 检测到网页繁忙「{reason}」，关闭提示弹窗后固定等待 {BUSY_WAIT_SECONDS} 秒..."
            f"（第 {retry_no}/{BUSY_MAX_RETRIES} 次重试，可随时点击停止）"
        )
        self._try_close_busy_popup(page)

        remaining = BUSY_WAIT_SECONDS
        try:
            while remaining > 0:
                if self._stop_event.is_set():
                    return False
                self.busy_state_changed.emit(idx, remaining)
                self.log_message.emit(
                    f"[等待] 网页繁忙：固定等待 {BUSY_WAIT_SECONDS}s（剩余 {remaining}s，可随时停止）"
                )
                if self._stop_event.wait(1.0):
                    return False
                remaining -= 1
        finally:
            rec.extra["busy_waiting"] = False
            self.busy_state_changed.emit(idx, 0)
        return not self._stop_event.is_set()

    def _close_any_result_popup(self, context, page, selectors: Dict[str, Any]) -> None:
        # 若有新打开的结果页标签，关闭多余标签回到主查询页
        while len(context.pages) > 1:
            extra_page = context.pages[-1]
            if extra_page != page:
                try:
                    extra_page.close()
                except Exception:
                    break

        close_btn = _find_visible_now(page, selectors.get("result_close_button", []))
        if close_btn is not None:
            try:
                close_btn.click()
                page.wait_for_timeout(450)
            except Exception:
                pass

    def _close_import_dialog(self, page) -> None:
        """确保关闭「导入查验」弹窗，避免遮挡后续本地填表或验证码识别。"""
        close_sels = [
            ".t-dialog:has-text('导入查验') .t-dialog__footer button:has-text('关闭')",
            ".t-dialog:has-text('导入查验') .t-dialog__close",
            ".t-dialog__wrap:has-text('导入查验') button:has-text('关闭')",
            ".t-dialog__wrap:has-text('导入查验') .t-dialog__close",
            "button:has-text('关闭')",
        ]
        for sel in close_sels:
            try:
                loc = page.locator(sel).first
                if loc.is_visible():
                    loc.click()
                    page.wait_for_timeout(350)
                    return
            except Exception:
                continue
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        except Exception:
            pass

    def _try_import_invoice_file(self, idx: int, page, rec: InvoiceRecord, selectors: Dict[str, Any]) -> bool:
        """
        优先尝试通过国税查验平台的「导入查验」弹窗上传 PDF/OFD/XML 发票文件：
        1. 若文件 > 500KB（平台限制），直接跳过导入走本地填表；
        2. 点击首页绿色「导入」按钮打开「导入查验」弹窗；
        3. 向弹窗内的 <input type="file"> 传入文件并点击弹窗底部的蓝色「导入」确认按钮；
        4. 等待弹窗关闭且表单自动填入；任何失败或超时均自动关闭弹窗并无缝回退本地填表。
        """
        file_path = Path(rec.file_path)
        if not file_path.exists() or file_path.suffix.lower() not in (".pdf", ".ofd", ".xml"):
            return False
        self._raise_if_web_busy(page, selectors)

        # 国税平台明确限制上传文件需小于 500KB
        try:
            if file_path.stat().st_size >= 500 * 1024:
                self.log_message.emit("  -> 文件大于 500KB（超过平台导入限制），直接使用本地解析填写...")
                return False
        except Exception:
            pass

        import_btn_sels = _normalize_selectors(selectors.get("import_button", [])) or [
            "button:has-text('导入')",
            ".t-upload button",
            "span:has-text('导入')",
        ]
        cfg_fi_sels = _normalize_selectors(selectors.get("import_file_input", []))
        file_input_sels = [
            ".t-dialog:has-text('导入查验') input[type='file']",
            ".t-dialog input[type='file']",
        ] + [s for s in cfg_fi_sels if s not in (".t-dialog:has-text('导入查验') input[type='file']", ".t-dialog input[type='file']")]
        if len(file_input_sels) == 2:
            file_input_sels.extend(["input[type='file'][accept*='pdf']", "input[type='file'][accept*='ofd']", "input[type='file']"])
        toast_selectors = selectors.get("error_toast", [])
        stale_toast = _read_visible_text_now(page, toast_selectors)

        # 步骤 1：点击首页「导入」按钮（正常会弹出「导入查验」弹窗，也兼容直接弹文件选择框）
        import_btn = _find_visible_now(page, import_btn_sels)
        if import_btn is None:
            return False

        uploaded = False
        rec.message = "正在打开平台导入弹窗..."
        self.record_updated.emit(idx, rec)
        try:
            import_btn.click()
            page.wait_for_timeout(200)
        except Exception:
            return False

        # 步骤 2：等待「导入查验」弹窗出现并向其中的 <input type="file"> 注入文件
        dialog_loc = _wait_first_visible(
            page,
            [".t-dialog:has-text('导入查验')", ".t-dialog__body:has-text('导入查验')", ".t-dialog"],
            timeout_ms=2500,
        )

        for sel in file_input_sels:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0:
                    loc.set_input_files(str(file_path))
                    uploaded = True
                    break
            except Exception:
                continue

        if not uploaded and dialog_loc is not None:
            # 兜底：点击弹窗内的「选择文件 / 重新选择」触发 filechooser
            pick_btn = _find_visible_now(
                page,
                [
                    ".t-dialog button:has-text('选择')",
                    ".t-dialog button:has-text('上传')",
                    ".t-dialog .t-upload button",
                ],
            )
            if pick_btn is not None:
                try:
                    with page.expect_file_chooser(timeout=3000) as fc_info:
                        pick_btn.click()
                    fc_info.value.set_files(str(file_path))
                    uploaded = True
                except Exception:
                    uploaded = False

        if not uploaded:
            self._close_import_dialog(page)
            return False

        # 步骤 2.5：检测「导入查验」弹窗内真实上传状态
        # - 若出现绿勾图标、或文件名已出现在弹窗且无 0%/加载动画，则判定上传就绪；
        # - 若连续 3.5 秒卡在 0%（如行程单等非标准发票），立刻放弃并关闭弹窗；
        # - 若正在上传中（进度 > 0% 或刚触发请求），最多宽限等待 8 秒，避免网速慢误回退。
        upload_ok = False
        start_ts = time.monotonic()
        upload_deadline = start_ts + 8.0
        stuck_zero_since: Optional[float] = None
        last_state_desc = "未检测到文件就绪状态"

        rec.message = "正在上传发票至平台解析..."
        self.record_updated.emit(idx, rec)
        # 短暂等待 200ms，让前端开始渲染上传进度/绿勾
        page.wait_for_timeout(200)
        error_keywords = ("失败", "不支持", "格式", "错误", "无法", "异常", "超过", "500", "限制", "请上传")

        while time.monotonic() < upload_deadline and not self._stop_event.is_set():
            busy_reason = self._detect_web_busy(page, selectors)
            if busy_reason:
                raise WebBusyError(busy_reason)
            err_text = _read_visible_text_now(page, toast_selectors)
            if err_text and err_text != stale_toast and any(k in err_text for k in error_keywords):
                self.log_message.emit(f"  -> 平台上传报错「{err_text}」，关闭导入弹窗并切换本地填表...")
                self._close_import_dialog(page)
                return False

            try:
                dlg_state = page.evaluate(
                    r"""(fname) => {
                        const isVis = (el) => {
                            if (!el) return false;
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0) return false;
                            const r = el.getBoundingClientRect();
                            return r.width > 0 && r.height > 0;
                        };
                        const dialogs = Array.from(document.querySelectorAll('.t-dialog, .t-dialog__wrap')).filter(
                            el => isVis(el) && (el.innerText || '').includes('导入查验')
                        );
                        const dlg = dialogs[dialogs.length - 1];
                        if (!dlg) return { found: false };
                        const txt = dlg.innerText || '';
                        const pctMatch = txt.match(/(\d{1,3})\s*%/);
                        const pct = pctMatch ? parseInt(pctMatch[1], 10) : -1;
                        const hasSpinner = Array.from(dlg.querySelectorAll('.t-loading, [class*="loading"], [class*="spinner"]')).some(isVis);
                        // 注意：绝不把 TDesign 正常的删除/清除按钮 close-circle 误判为错误图标，只检测明确的可见 error-circle
                        const hasErrIcon = Array.from(dlg.querySelectorAll('[class*="error-circle"], .t-upload__single-input-error')).some(isVis);
                        const hasCheckClass = Array.from(dlg.querySelectorAll('[class*="check-circle"]')).some(isVis);
                        let hasGreenSvg = false;
                        for (const svg of dlg.querySelectorAll('svg')) {
                            if (!isVis(svg)) continue;
                            const c = window.getComputedStyle(svg).color || '';
                            const m = c.match(/rgb\((\d+),\s*(\d+),\s*(\d+)/);
                            if (m && parseInt(m[2], 10) > parseInt(m[1], 10) + 25 && parseInt(m[2], 10) > parseInt(m[3], 10) + 15) {
                                hasGreenSvg = true;
                                break;
                            }
                        }
                        const hasFileName = txt.includes(fname) || txt.includes('.pdf') || txt.includes('.ofd') || txt.includes('.xml');
                        return {
                            found: true,
                            pct,
                            hasSpinner,
                            hasErrIcon,
                            hasCheck: hasCheckClass || hasGreenSvg,
                            hasFileName,
                        };
                    }""",
                    file_path.name,
                )
            except Exception:
                dlg_state = {"found": False}

            if dlg_state.get("found"):
                if dlg_state.get("hasErrIcon"):
                    self.log_message.emit("  -> 平台弹窗显示上传失败图标，关闭导入弹窗并切换本地填表...")
                    self._close_import_dialog(page)
                    return False

                pct = int(dlg_state.get("pct", -1))
                has_spinner = bool(dlg_state.get("hasSpinner"))
                has_check = bool(dlg_state.get("hasCheck"))
                has_fname = bool(dlg_state.get("hasFileName"))

                # 一旦出现可见绿勾（且不是 0%），立刻判定上传完成；无绿勾时则等无加载动画且文件名稳定显示
                if (has_check and pct != 0) or (not has_spinner and pct in (-1, 100) and has_fname and (time.monotonic() - start_ts) >= 0.8):
                    upload_ok = True
                    break

                if pct == 0:
                    if stuck_zero_since is None:
                        stuck_zero_since = time.monotonic()
                    elif (time.monotonic() - stuck_zero_since) >= 3.0:
                        last_state_desc = "上传持续卡在 0%（超过 3 秒）"
                        break
                    last_state_desc = "上传进度停留在 0%"
                else:
                    stuck_zero_since = None
                    if pct > 0:
                        last_state_desc = f"上传进度停留在 {pct}%"
                    elif has_spinner:
                        last_state_desc = "弹窗仍在加载中"

            time.sleep(0.25)

        if not upload_ok:
            self.log_message.emit(f"  -> 平台导入未就绪（{last_state_desc}），自动关闭弹窗并切换本地填表...")
            self._close_import_dialog(page)
            return False

        # 步骤 3：点击「导入查验」弹窗底部的蓝色「导入」确认按钮（关键！）
        confirm_btn = _wait_first_visible(
            page,
            [
                ".t-dialog:has-text('导入查验') .t-dialog__footer button.t-button--theme-primary",
                ".t-dialog:has-text('导入查验') .t-dialog__footer button:has-text('导入')",
                ".t-dialog__footer button.t-button--theme-primary:has-text('导入')",
                ".t-dialog__footer button:has-text('导入')",
                ".t-dialog button.t-button--theme-primary",
            ],
            timeout_ms=2500,
        )
        rec.message = "上传完成，正在等待平台回填表单..."
        self.record_updated.emit(idx, rec)
        if confirm_btn is not None:
            try:
                confirm_btn.click()
            except Exception:
                self._close_import_dialog(page)
                return False

        # 步骤 4：轮询最多 5 秒，等待弹窗关闭且表单核心字段自动填入
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not self._stop_event.is_set():
            busy_reason = self._detect_web_busy(page, selectors)
            if busy_reason:
                raise WebBusyError(busy_reason)
            err_text = _read_visible_text_now(page, toast_selectors)
            if err_text and err_text != stale_toast:
                if any(k in err_text for k in ("失败", "不支持", "格式", "错误", "无法", "异常", "识别", "500")):
                    self.log_message.emit(f"  -> 平台导入提示「{err_text}」，关闭导入弹窗并切换本地填表...")
                    self._close_import_dialog(page)
                    return False

            try:
                num_loc = _find_visible_now(page, selectors.get("invoice_number_input", []))
                date_loc = _find_visible_now(page, selectors.get("issue_date_input", []))
                amt_loc = _find_visible_now(page, selectors.get("amount_or_checkcode_input", []))
                code_loc = _find_visible_now(page, selectors.get("invoice_code_input", []))

                num_val = (num_loc.input_value() or "").strip() if num_loc is not None else ""
                date_val = (date_loc.input_value() or "").strip() if date_loc is not None else ""
                amt_val = (amt_loc.input_value() or "").strip() if amt_loc is not None else ""
                code_val = (code_loc.input_value() or "").strip() if code_loc is not None else ""

                if num_val and date_val and amt_val:
                    # 给弹窗 180ms 自然消失，只有仍残留时才主动点关闭，避免和关闭动画打架
                    if _find_visible_now(page, [".t-dialog:has-text('导入查验')"]) is not None:
                        page.wait_for_timeout(180)
                        if _find_visible_now(page, [".t-dialog:has-text('导入查验')"]) is not None:
                            self._close_import_dialog(page)

                    # 回写权威字段到记录，便于界面展示与 Excel 汇总
                    rec.verify_method = "平台导入"
                    if num_val:
                        rec.invoice_number = num_val
                    if code_val:
                        rec.invoice_code = code_val
                    if date_val:
                        rec.issue_date = re.sub(r"\D+", "", date_val)
                    if amt_val:
                        if len(amt_val) == 6 and amt_val.isdigit() and code_val:
                            rec.check_code = amt_val
                        elif rec.invoice_type == InvoiceType.VAT_SPECIAL:
                            rec.amount_without_tax = amt_val
                        else:
                            rec.total_amount = amt_val
                    if rec.invoice_type in (InvoiceType.UNKNOWN, InvoiceType.SCANNED):
                        rec.invoice_type = InvoiceType.VAT_NORMAL if code_val else InvoiceType.DIGITAL
                    self.log_message.emit(
                        f"  -> 平台「导入」自动填表成功（号码: {num_val}，日期: {date_val}，金额/校验码: {amt_val}）"
                    )
                    page.wait_for_timeout(150)
                    return True
            except Exception:
                pass
            time.sleep(0.25)

        self.log_message.emit("  -> 平台「导入」未自动填入完整字段，关闭导入弹窗并切换本地解析填写...")
        self._close_import_dialog(page)
        return False

    def _fill_invoice_fields(
        self,
        idx: int,
        context,
        page,
        rec: InvoiceRecord,
        selectors: Dict[str, Any],
        prefer_platform_import: bool = True,
    ) -> None:
        self._close_any_result_popup(context, page, selectors)

        reset_btn = _find_visible_now(page, selectors.get("reset_button", []))
        if reset_btn is not None:
            try:
                reset_btn.click()
                page.wait_for_timeout(350)
            except Exception:
                pass

        self._raise_if_web_busy(page, selectors)
        # 等待表单核心字段可见
        num_input = _wait_first_visible(page, selectors.get("invoice_number_input", []), timeout_ms=10000)
        if num_input is None:
            self._raise_if_web_busy(page, selectors)
            raise RuntimeError("未找到发票号码输入框，请参照 README 核对 selectors.yaml")

        # 0. 优先尝试通过国税平台「导入」自动解析（兼容各类新版式电子发票）
        if prefer_platform_import and self._try_import_invoice_file(idx, page, rec, selectors):
            self._raise_if_web_busy(page, selectors)
            return

        rec.message = "平台导入未就绪，正在表单输入..."
        self.record_updated.emit(idx, rec)

        # 导入失败时回退本地字段填写；若本地也没有完整字段则给出明确提示
        if not rec.is_verify_ready():
            raise RuntimeError(f"平台导入未成功且本地解析字段不完整（{rec.message or '请检查文件格式'}）")

        # 回退前再点一次重置，避免残留半截导入数据
        reset_btn = _find_visible_now(page, selectors.get("reset_button", []))
        if reset_btn is not None:
            try:
                reset_btn.click()
                page.wait_for_timeout(250)
            except Exception:
                pass

        # 1. 发票代码（传统发票填写；数电票留空）
        code_input = _find_visible_now(page, selectors.get("invoice_code_input", []))
        if code_input is not None:
            code_input.fill(rec.invoice_code if rec.invoice_type != InvoiceType.DIGITAL else "")

        # 2. 发票号码（必填）
        num_input.fill(rec.invoice_number)

        # 3. 开票日期（必填；TDesign 日期组件输入后按 Enter/Tab 确认失焦）
        date_input = _wait_first_visible(page, selectors.get("issue_date_input", []), timeout_ms=5000)
        if date_input is None:
            raise RuntimeError("未找到开票日期输入框，请核对 selectors.yaml")
        date_input.fill(rec.issue_date)
        try:
            date_input.press("Enter")
        except Exception:
            pass

        # 4. 金额 / 校验码后 6 位（必填）
        fourth_input = _wait_first_visible(page, selectors.get("amount_or_checkcode_input", []), timeout_ms=5000)
        if fourth_input is None:
            raise RuntimeError("未找到金额/校验码输入框，请核对 selectors.yaml")
        fourth_input.fill(rec.get_verify_amount_or_code())
        rec.verify_method = "表单输入"
        self.log_message.emit(
            f"  -> 使用「表单输入」填表（号码: {rec.invoice_number}，日期: {rec.issue_date}，金额/校验码: {rec.get_verify_amount_or_code()}）"
        )

    def _capture_captcha(self, page, selectors: Dict[str, Any]) -> Tuple[bytes, str, str, str]:
        """
        截取当前已加载完成的验证码图片并返回 (img_bytes, prompt_text, img_hash, img_src)。
        """
        img_loc = _wait_first_visible(page, selectors.get("captcha_image", []), timeout_ms=8000)
        if img_loc is None:
            self._raise_if_web_busy(page, selectors)
            raise RuntimeError("未找到验证码图片元素，请核对 selectors.yaml 中的 captcha_image")

        # 等待图片真正加载完成，防止截到空白占位图
        wait_deadline = time.monotonic() + 3.0
        while time.monotonic() < wait_deadline and not _is_image_loaded(img_loc):
            time.sleep(0.15)

        img_bytes = img_loc.screenshot(type="png")
        img_hash = _bytes_hash(img_bytes)
        img_src = _get_image_src(img_loc)
        prompt_text = _read_visible_text_now(page, selectors.get("captcha_prompt_text", []))
        return img_bytes, prompt_text, img_hash, img_src

    def _wait_captcha_changed(
        self,
        page,
        selectors: Dict[str, Any],
        prev_hash: str,
        prev_src: str,
        timeout_sec: float = 5.0,
    ) -> bool:
        """
        轮询等待验证码图片确实变成新图（src 或像素哈希与上一轮不同，且图片加载完成），
        并额外等待 350ms 确保旁边的颜色提示文字同步刷新完毕。
        """
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline and not self._stop_event.is_set():
            img_loc = _find_visible_now(page, selectors.get("captcha_image", []))
            if img_loc is not None and _is_image_loaded(img_loc):
                try:
                    cur_src = _get_image_src(img_loc)
                    cur_bytes = img_loc.screenshot(type="png")
                    cur_hash = _bytes_hash(cur_bytes)
                    src_changed = bool(prev_src and cur_src and cur_src != prev_src)
                    hash_changed = bool(prev_hash and cur_hash != prev_hash)
                    if src_changed or hash_changed:
                        # 给提示语 DOM（如“请输入蓝色文字”）留出同步渲染时间
                        page.wait_for_timeout(350)
                        return True
                except Exception:
                    pass
            time.sleep(0.25)
        return False

    def _refresh_captcha(
        self,
        page,
        selectors: Dict[str, Any],
        prev_hash: str = "",
        prev_src: str = "",
        wait_auto_refresh_first: bool = False,
    ) -> None:
        """
        安全刷新验证码并确保新图已真正加载出来，避免输入上一轮旧验证码：
        - 若 wait_auto_refresh_first=True（如刚提示验证码错误后），先等 1.8s 看平台是否自动刷新；
        - 若未自动刷新，则主动点击刷新并等待图片像素/src 真正变化（最多 5s）。
        """
        if wait_auto_refresh_first and (prev_hash or prev_src):
            if self._wait_captcha_changed(page, selectors, prev_hash, prev_src, timeout_sec=1.8):
                return

        refresh_loc = _find_visible_now(
            page,
            selectors.get("captcha_refresh", []) or selectors.get("captcha_image", []),
        )
        if refresh_loc is not None:
            try:
                refresh_loc.click()
            except Exception:
                pass

        if prev_hash or prev_src:
            changed = self._wait_captcha_changed(page, selectors, prev_hash, prev_src, timeout_sec=5.0)
            if not changed:
                # 兜底再额外缓冲，防止慢网速下刚切图
                page.wait_for_timeout(1200)
        else:
            page.wait_for_timeout(1200)

    def _wait_toast_gone(self, page, selectors: Dict[str, Any], timeout_sec: float = 2.5) -> None:
        """等待旧的错误 Toast 消失，避免下一轮提交时误读上一轮残留的“验证码错误”提示。"""
        toast_selectors = selectors.get("error_toast", [])
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline and not self._stop_event.is_set():
            if not _read_visible_text_now(page, toast_selectors):
                return
            time.sleep(0.2)

    def _check_result_present(
        self,
        context,
        page,
        selectors: Dict[str, Any],
        before_body_len: int = 0,
    ) -> Optional[Tuple[Any, Any, str]]:
        """
        立即检查查验结果页/弹窗是否已经出现。
        若已出现，返回 (target_page, target_loc, text)；否则返回 None。
        """
        # 1. 新标签页（部分新版页面在新窗口展示查验明细）
        if len(context.pages) > 1:
            new_page = context.pages[-1]
            try:
                new_page.wait_for_load_state("domcontentloaded", timeout=2000)
                txt = (new_page.locator("body").inner_text() or "").strip()
                if len(txt) > 30:
                    return new_page, None, txt
            except Exception:
                pass

        # 2. 配置的 result_container（弹窗/明细表格）
        result_selectors = selectors.get("result_container", [])
        res_loc = _find_visible_now(page, result_selectors)
        if res_loc is not None:
            try:
                res_text = (res_loc.inner_text() or "").strip()
                if any(sig in res_text for sig in RESULT_TEXT_SIGNALS) or len(res_text) > 80:
                    return page, res_loc, res_text
            except Exception:
                pass

        # 3. 页面主体或 TDesign/Element/Ant 弹窗是否已经直接渲染出查验明细
        try:
            body_text = (page.locator("body").inner_text() or "").strip()
            hit_count = sum(1 for sig in RESULT_TEXT_SIGNALS if sig in body_text)
            has_strong_header = ("当日查验次数" in body_text) or ("查验时间" in body_text and "查验次数" in body_text)
            if has_strong_header or hit_count >= 2 or (before_body_len > 0 and len(body_text) > before_body_len + 120 and hit_count >= 1):
                dlg_loc = _find_visible_now(page, [".t-dialog__body", ".t-dialog", ".t-drawer__body"])
                return page, dlg_loc, body_text
        except Exception:
            pass

        return None

    def _detect_submission_outcome(
        self,
        context,
        page,
        selectors: Dict[str, Any],
        before_body_len: int,
        stale_toast: str = "",
        wait_sec: float = 12.0,
    ) -> Tuple[str, Any, Any, str]:
        """
        提交后轮询等待查验结果或错误提示，返回 (outcome_type, target_page, target_loc, text)：
        outcome_type: "result" | "captcha_error" | "rate_limit" | "mismatch" | "timeout"
        重要：优先检测查验结果页，避免已跳转结果页却被残留 Toast 误判为验证码错误。
        """
        start_ts = time.monotonic()
        deadline = start_ts + wait_sec
        toast_selectors = selectors.get("error_toast", [])

        while time.monotonic() < deadline and not self._stop_event.is_set():
            # 1. 始终优先检查查验结果是否已经出现
            res = self._check_result_present(context, page, selectors, before_body_len=before_body_len)
            if res is not None:
                target_page, target_loc, res_text = res
                return "result", target_page, target_loc, res_text

            # 2. 优先识别网页繁忙/限流弹窗、Toast 或错误页（502/503/504 等）
            busy_reason = self._detect_web_busy(page, selectors)
            if busy_reason:
                return "busy", page, None, busy_reason

            # 3. 再检查明确的 Toast 错误提示（忽略提交前就已存在的完全相同旧 Toast，前 1.2s 内防误判）
            err_text = _read_visible_text_now(page, toast_selectors)
            if err_text:
                is_stale = bool(stale_toast and err_text == stale_toast and (time.monotonic() - start_ts) < 1.2)
                if not is_stale:
                    if any(k in err_text for k in ("验证码", "校验失败", "重新输入")):
                        return "captcha_error", page, None, err_text
                    if any(k in err_text for k in ("次数", "上限", "5次")):
                        return "rate_limit", page, None, err_text
                    if any(k in err_text for k in ("查无此票", "不一致", "未查到")):
                        return "mismatch", page, None, err_text

            time.sleep(0.35)

        # 退出前再做最后一次结果页兜底检查
        res = self._check_result_present(context, page, selectors, before_body_len=before_body_len)
        if res is not None:
            target_page, target_loc, res_text = res
            return "result", target_page, target_loc, res_text

        return "timeout", page, None, ""

    def _verify_single_invoice(
        self,
        idx: int,
        context,
        page,
        rec: InvoiceRecord,
        selectors: Dict[str, Any],
        solver,
        max_auto_retries: int,
        result_root: Path,
        target_url: str,
        timeout_ms: int,
        prefer_platform_import: bool = True,
    ) -> None:
        self._raise_if_web_busy(page, selectors)
        self._fill_invoice_fields(
            idx,
            context,
            page,
            rec,
            selectors,
            prefer_platform_import=prefer_platform_import,
        )
        self._raise_if_web_busy(page, selectors)
        # 填表/导入完成后立刻刷新表格行，让界面实时显示“平台导入”或“表单输入”
        rec.message = f"已通过{rec.verify_method}填表，正在识别验证码..."
        self.record_updated.emit(idx, rec)

        auto_attempts = 0
        manual_mode = max_auto_retries <= 0
        last_submitted_hash = ""
        last_submitted_src = ""

        while not self._stop_event.is_set():
            self._raise_if_web_busy(page, selectors)
            # 关键兜底：每轮开始前先确认是否已经跳转/弹出了查验结果页，防止已出结果仍在死循环判验证码
            already_res = self._check_result_present(context, page, selectors)
            if already_res is not None:
                target_page, target_loc, res_text = already_res
                self.log_message.emit("  -> 检测到页面已展示查验结果，直接保存结果。")
                self._parse_result_and_save_pdf(target_page, target_loc, rec, res_text, result_root)
                self._close_any_result_popup(context, page, selectors)
                return

            img_bytes, prompt_text, img_hash, img_src = self._capture_captcha(page, selectors)

            # 关键防重：若当前截到的验证码与上一轮失败提交的图片完全一致，说明新图还没刷出来，先等待/刷新再继续
            if last_submitted_hash and img_hash == last_submitted_hash:
                self.log_message.emit("  -> 检测到验证码尚未更新为新图，等待刷新完成后再识别...")
                self._refresh_captcha(
                    page,
                    selectors,
                    prev_hash=last_submitted_hash,
                    prev_src=last_submitted_src,
                    wait_auto_refresh_first=False,
                )
                continue

            captcha_code = ""

            if not manual_mode and auto_attempts < max_auto_retries:
                auto_attempts += 1
                try:
                    captcha_code = solver.solve(img_bytes, prompt_text)
                    self.log_message.emit(
                        f"  -> 第 {auto_attempts}/{max_auto_retries} 次自动识别验证码: '{captcha_code}' (提示: {prompt_text or '无'})"
                    )
                except Exception as exc:
                    if "timed out" in str(exc).lower() or "timeout" in str(exc).lower():
                        self.log_message.emit(f"  -> 视觉 API 响应超时 ({exc})，准备自动重试...")
                        if auto_attempts >= max_auto_retries:
                            manual_mode = True
                        continue
                    self.log_message.emit(f"  -> 自动识别引擎异常: {exc}，转人工弹窗兜底")
                    manual_mode = True
                    continue

                if not captcha_code:
                    self.log_message.emit("  -> 自动识别结果为空，刷新验证码重试...")
                    self._refresh_captcha(page, selectors, prev_hash=img_hash, prev_src=img_src)
                    continue
            else:
                manual_mode = True
                self.log_message.emit("  -> 等待人工在弹窗中输入验证码...")
                action, manual_code = self._wait_manual_captcha(img_bytes, prompt_text, rec.file_name)
                if self._stop_event.is_set() or action == "skip":
                    rec.status = VerifyStatus.FAILED_VERIFY
                    rec.message = "用户手动跳过当前发票"
                    return
                if action == "refresh":
                    self._refresh_captcha(page, selectors, prev_hash=img_hash, prev_src=img_src)
                    continue
                captcha_code = manual_code

            # 提交前再次确认页面未意外跳转到结果页
            already_res = self._check_result_present(context, page, selectors)
            if already_res is not None:
                target_page, target_loc, res_text = already_res
                self.log_message.emit("  -> 检测到页面已展示查验结果，跳过提交并直接保存。")
                self._parse_result_and_save_pdf(target_page, target_loc, rec, res_text, result_root)
                self._close_any_result_popup(context, page, selectors)
                return

            self._raise_if_web_busy(page, selectors)
            cap_input = _wait_first_visible(page, selectors.get("captcha_input", []), timeout_ms=5000)
            if cap_input is None:
                raise RuntimeError("未找到验证码输入框，请核对 selectors.yaml")
            cap_input.fill("")
            cap_input.fill(captcha_code)
            page.wait_for_timeout(200)

            try:
                before_body_len = len((page.locator("body").inner_text() or "").strip())
            except Exception:
                before_body_len = 0
            stale_toast = _read_visible_text_now(page, selectors.get("error_toast", []))

            self._raise_if_web_busy(page, selectors)
            submit_btn = _wait_first_visible(page, selectors.get("submit_button", []), timeout_ms=5000)
            if submit_btn is None:
                raise RuntimeError("未找到查验提交按钮，请核对 selectors.yaml")
            last_submitted_hash = img_hash
            last_submitted_src = img_src
            submit_btn.click()

            outcome, target_page, target_loc, text = self._detect_submission_outcome(
                context=context,
                page=page,
                selectors=selectors,
                before_body_len=before_body_len,
                stale_toast=stale_toast,
                wait_sec=12.0,
            )

            if outcome == "result":
                self._parse_result_and_save_pdf(target_page, target_loc, rec, text, result_root)
                self._close_any_result_popup(context, page, selectors)
                return

            if outcome == "busy":
                raise WebBusyError(text or "网页繁忙")

            if outcome == "captcha_error":
                self.log_message.emit(f"  -> 平台提示验证码错误: {text}")
                if not manual_mode and auto_attempts >= max_auto_retries:
                    self.log_message.emit("  -> 达到自动重试上限，切换人工兜底弹窗...")
                    manual_mode = True
                # 先等旧提示消退并检测平台是否已自动换图，未换图再主动点刷新并等新图彻底加载
                self._wait_toast_gone(page, selectors, timeout_sec=2.0)
                self._refresh_captcha(
                    page,
                    selectors,
                    prev_hash=last_submitted_hash,
                    prev_src=last_submitted_src,
                    wait_auto_refresh_first=True,
                )
                continue

            if outcome == "rate_limit":
                rec.status = VerifyStatus.RATE_LIMITED
                rec.message = f"平台限流提示: {text}"
                return

            if outcome == "mismatch":
                rec.status = VerifyStatus.SUCCESS_MISMATCH
                rec.message = text
                return

            # 超时未检测到结果
            rec.status = VerifyStatus.FAILED_VERIFY
            rec.message = "提交后等待 12 秒仍未检测到查验结果，请检查网络或 selectors.yaml"
            try:
                page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
                _wait_first_visible(page, selectors.get("invoice_number_input", []), timeout_ms=15000)
            except Exception:
                pass
            return

    def _parse_result_and_save_pdf(
        self,
        target_page,
        target_loc,
        rec: InvoiceRecord,
        result_text: str,
        result_root: Path,
    ) -> None:
        if "作废" in result_text:
            rec.status = VerifyStatus.SUCCESS_VOID
            rec.message = "查验完成：该发票已作废"
        elif "红冲" in result_text or "红字" in result_text:
            rec.status = VerifyStatus.SUCCESS_RED
            rec.message = "查验完成：该发票已红冲"
        elif "查无此票" in result_text or "不一致" in result_text:
            rec.status = VerifyStatus.SUCCESS_MISMATCH
            rec.message = "查验完成：查无此票或信息不一致"
        else:
            rec.status = VerifyStatus.SUCCESS_MATCH
            rec.message = "查验一致"

        if not rec.seller_name:
            m_seller = re.search(r"销\s*售\s*方[^\n]*?名\s*称\s*[:：]\s*([^\s\n]{2,50})", result_text)
            if m_seller:
                rec.seller_name = m_seller.group(1).strip()

        stem = _safe_filename(Path(rec.file_name).stem, max_len=60)
        suffix = f"_{rec.invoice_number[-6:]}" if rec.invoice_number else ""
        pdf_name = f"{stem}{suffix}_查验结果.pdf"
        rel_folder = rec.source_folder
        record_dir = result_root / rel_folder if rel_folder else result_root
        record_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = record_dir / pdf_name

        _save_page_as_pdf(target_page, target_loc, pdf_path)
        try:
            rec.result_pdf_name = pdf_path.relative_to(self.output_dir).as_posix()
        except ValueError:
            rec.result_pdf_name = (Path(rel_folder) / pdf_name).as_posix() if rel_folder else pdf_name
        method_tag = f"[{rec.verify_method}] " if rec.verify_method else ""
        self.log_message.emit(f"  -> {method_tag}{rec.status.value}，结果已保存: {rec.result_pdf_name}")
