from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.config_manager import resolve_vision_api_credentials
from core.captcha_solver import post_json
from core.models import InvoiceRecord, InvoiceType, VerifyStatus
from core.seller_extractor import (
    extract_seller_from_result_text,
    is_non_invoice_attachment,
)

# 尝试加载 PyMuPDF（首选，速度最快）；若缺失则回退 pdfplumber / pypdf
try:
    import fitz  # type: ignore
except ImportError:
    fitz = None

try:
    import pdfplumber  # type: ignore
except ImportError:
    pdfplumber = None

try:
    from pypdf import PdfReader  # type: ignore
except ImportError:
    PdfReader = None

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except ImportError:
    cv2 = None
    np = None

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None


INVOICE_KEYWORDS = ("发票", "开票日期", "价税合计", "发票号码", "校验码", "纳税人识别号", "电子发票")
SUPPORTED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
PLATFORM_IMPORT_ONLY_SUFFIXES = {".ofd", ".xml"}


def compute_file_hash(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _normalize_date(raw: str) -> str:
    m = re.search(r"(20\d{2})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})", raw)
    if m:
        return f"{m.group(1)}{int(m.group(2)):02d}{int(m.group(3)):02d}"
    m8 = re.search(r"\b(20\d{6})\b", raw)
    return m8.group(1) if m8 else ""


def _normalize_amount(raw: str) -> str:
    cleaned = raw.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").strip()
    m = re.search(r"-?\d+(?:\.\d{1,2})?", cleaned)
    if not m:
        return ""
    val = float(m.group(0))
    return f"{val:.2f}"


def _parse_chinese_uppercase_amount(raw: str) -> str:
    """将中文大写金额（如“玖佰陆拾肆圆整”“壹仟贰佰叁拾肆元伍角陆分”）转为标准两位小数金额。"""
    if not raw:
        return ""
    s = re.sub(r"[\sⓧ⊗\(\)（）]+", "", raw)
    negative = False
    if s.startswith("负"):
        negative = True
        s = s[1:]
    m = re.search(r"([零〇壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元角分整正]+)", s)
    if not m:
        return ""
    expr = m.group(1)
    if not any(ch in expr for ch in ("圆", "元", "角", "分")):
        return ""

    digits = {"零": 0, "〇": 0, "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5, "陆": 6, "柒": 7, "捌": 8, "玖": 9}
    small_units = {"拾": 10, "佰": 100, "仟": 1000}

    expr = expr.replace("整", "").replace("正", "")
    yuan_part = ""
    frac_part = ""
    if "圆" in expr:
        yuan_part, frac_part = expr.split("圆", 1)
    elif "元" in expr:
        yuan_part, frac_part = expr.split("元", 1)
    else:
        frac_part = expr

    def _parse_section(sec: str) -> int:
        total = 0
        num = 0
        for ch in sec:
            if ch in digits:
                num = digits[ch]
            elif ch in small_units:
                unit = small_units[ch]
                if num == 0 and ch == "拾":
                    num = 1
                total += num * unit
                num = 0
        total += num
        return total

    integer_val = 0
    if yuan_part:
        yi_parts = yuan_part.split("亿")
        if len(yi_parts) == 2:
            integer_val += _parse_section(yi_parts[0]) * 100000000
            yuan_part = yi_parts[1]
        wan_parts = yuan_part.split("万")
        if len(wan_parts) == 2:
            integer_val += _parse_section(wan_parts[0]) * 10000
            yuan_part = wan_parts[1]
        integer_val += _parse_section(yuan_part)

    jiao = 0
    fen = 0
    m_jiao = re.search(r"([零〇壹贰叁肆伍陆柒捌玖])角", frac_part)
    if m_jiao:
        jiao = digits[m_jiao.group(1)]
    m_fen = re.search(r"([零〇壹贰叁肆伍陆柒捌玖])分", frac_part)
    if m_fen:
        fen = digits[m_fen.group(1)]

    val = integer_val + jiao * 0.1 + fen * 0.01
    if negative:
        val = -val
    return f"{val:.2f}"


def _decode_qr_from_bgr(img_bgr: "np.ndarray") -> Optional[str]:
    """
    对扫描件/发票图片进行多尺度、去噪增强与旋转兜底二维码解码，
    提升模糊、低对比度或倒置扫描件的识别成功率。
    """
    if cv2 is None or np is None or img_bgr is None or img_bgr.size == 0:
        return None

    detector = cv2.QRCodeDetector()

    def _try_decode(mat: "np.ndarray") -> Optional[str]:
        try:
            data, _, _ = detector.detectAndDecode(mat)
            if data and data.strip():
                return data.strip()
        except Exception:
            pass
        return None

    h, w = img_bgr.shape[:2]
    # 候选区域：优先左上角（国税发票二维码标准位置），其次整图
    crops = [
        img_bgr[0 : max(1, int(h * 0.45)), 0 : max(1, int(w * 0.45))],
        img_bgr[0 : max(1, int(h * 0.45)), int(w * 0.45) : w],
        img_bgr,
    ]

    for crop in crops:
        res = _try_decode(crop)
        if res:
            return res

        # 灰度 + CLAHE 对比度增强 + Otsu 二值化
        try:
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if len(crop.shape) == 3 else crop
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
            res = _try_decode(clahe)
            if res:
                return res

            _, thresh = cv2.threshold(clahe, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            res = _try_decode(thresh)
            if res:
                return res

            # 放大 1.8x 再试（针对低 DPI 扫描件）
            if crop.shape[0] < 900 and crop.shape[1] < 900:
                up = cv2.resize(clahe, None, fx=1.8, fy=1.8, interpolation=cv2.INTER_CUBIC)
                res = _try_decode(up)
                if res:
                    return res
        except Exception:
            pass

    # 旋转兜底（应对横向或倒置扫描的发票）
    for rot_code in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180, cv2.ROTATE_90_COUNTERCLOCKWISE):
        try:
            rotated = cv2.rotate(img_bgr, rot_code)
            rh, rw = rotated.shape[:2]
            top_left = rotated[0 : max(1, int(rh * 0.45)), 0 : max(1, int(rw * 0.45))]
            res = _try_decode(top_left) or _try_decode(rotated)
            if res:
                return res
        except Exception:
            continue

    return None


def _render_first_page_bgr(file_path: Path, dpi: int = 220) -> Optional["np.ndarray"]:
    """将 PDF 首页或图片文件加载为 OpenCV BGR 图像。"""
    if cv2 is None or np is None:
        return None

    suffix = file_path.suffix.lower()
    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        try:
            raw = np.fromfile(str(file_path), dtype=np.uint8)
            return cv2.imdecode(raw, cv2.IMREAD_COLOR)
        except Exception:
            return None

    if suffix == ".pdf" and fitz is not None:
        doc = fitz.open(str(file_path))
        try:
            if len(doc) == 0:
                return None
            pix = doc[0].get_pixmap(dpi=dpi)
            img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            if pix.n == 4:
                return cv2.cvtColor(img_arr, cv2.COLOR_RGBA2BGR)
            if pix.n == 3:
                return cv2.cvtColor(img_arr, cv2.COLOR_RGB2BGR)
            return cv2.cvtColor(img_arr, cv2.COLOR_GRAY2BGR)
        except Exception:
            return None
        finally:
            doc.close()

    return None


def _extract_text_and_qr(file_path: Path) -> Tuple[str, Optional[str], Optional["np.ndarray"]]:
    """
    提取 PDF 全文文本层，并在可用时尝试解码首页增值税二维码。
    对图片扫描件则跳过文本层，直接加载图像做二维码解码。
    """
    suffix = file_path.suffix.lower()
    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        img_bgr = _render_first_page_bgr(file_path)
        qr_payload = _decode_qr_from_bgr(img_bgr) if img_bgr is not None else None
        return "", qr_payload, img_bgr

    text_parts: List[str] = []
    qr_payload: Optional[str] = None
    first_page_bgr: Optional["np.ndarray"] = None

    if fitz is not None:
        doc = fitz.open(str(file_path))
        try:
            if doc.is_encrypted:
                raise PermissionError("PDF 已加密，无法直接读取")
            for page in doc:
                text_parts.append(page.get_text("text") or "")
            if len(doc) > 0 and cv2 is not None and np is not None:
                try:
                    pix = doc[0].get_pixmap(dpi=220)
                    img_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                    if pix.n == 4:
                        first_page_bgr = cv2.cvtColor(img_arr, cv2.COLOR_RGBA2BGR)
                    elif pix.n == 3:
                        first_page_bgr = cv2.cvtColor(img_arr, cv2.COLOR_RGB2BGR)
                    else:
                        first_page_bgr = cv2.cvtColor(img_arr, cv2.COLOR_GRAY2BGR)
                    qr_payload = _decode_qr_from_bgr(first_page_bgr)
                except Exception:
                    qr_payload = None
        finally:
            doc.close()
    elif pdfplumber is not None:
        with pdfplumber.open(str(file_path)) as pdf:
            for page in pdf.pages:
                text_parts.append(page.extract_text() or "")
    elif PdfReader is not None:
        reader = PdfReader(str(file_path))
        if reader.is_encrypted:
            raise PermissionError("PDF 已加密，无法直接读取")
        for page in reader.pages:
            text_parts.append(page.extract_text() or "")
    else:
        raise RuntimeError("缺少 PDF 解析库，请安装 pymupdf 或 pdfplumber")

    return "\n".join(text_parts), qr_payload, first_page_bgr


def _parse_qr_fields(qr_payload: str) -> dict:
    """
    解析国家税务总局标准增值税发票二维码：
    格式通常为：01,<票种代码>,<发票代码>,<发票号码>,<不含税金额或价税合计>,<开票日期YYYYMMDD>,<校验码>,<CRC>
    """
    parts = [p.strip() for p in qr_payload.split(",")]
    if len(parts) < 7 or parts[0] != "01":
        return {}
    return {
        "qr_type": parts[1],
        "invoice_code": parts[2] if re.fullmatch(r"\d{10,12}", parts[2]) else "",
        "invoice_number": parts[3] if re.fullmatch(r"\d{8}|\d{20}", parts[3]) else "",
        "amount": _normalize_amount(parts[4]) if parts[4] else "",
        "issue_date": _normalize_date(parts[5]) if parts[5] else "",
        "check_code": re.sub(r"\s+", "", parts[6]) if parts[6] else "",
    }


def _apply_qr_to_record(record: InvoiceRecord, qr_data: dict) -> bool:
    """用标准国税二维码字段填充扫描件 InvoiceRecord，返回是否已具备查验条件。"""
    if not qr_data:
        return False

    qr_type = qr_data.get("qr_type", "")
    inv_code = qr_data.get("invoice_code", "")
    inv_num = qr_data.get("invoice_number", "")
    amount = qr_data.get("amount", "")
    issue_date = qr_data.get("issue_date", "")
    check_code = qr_data.get("check_code", "")

    if not inv_num or not issue_date:
        return False

    # 1. 数电票（二维码第 2 段常为 31/32，或无发票代码且为 20 位发票号）
    if (not inv_code and len(inv_num) == 20) or qr_type in ("31", "32"):
        record.invoice_type = InvoiceType.DIGITAL
        record.invoice_number = inv_num
        record.issue_date = issue_date
        record.total_amount = amount
        record.amount_without_tax = amount
    elif inv_code:
        # 2. 传统发票（01/08 为专票，04/10/11/14 为普票）
        is_special = qr_type in ("01", "08") or (not check_code and bool(amount))
        record.invoice_type = InvoiceType.VAT_SPECIAL if is_special else InvoiceType.VAT_NORMAL
        record.invoice_code = inv_code
        record.invoice_number = inv_num
        record.issue_date = issue_date
        record.amount_without_tax = amount
        record.total_amount = amount
        record.check_code = check_code
    else:
        return False

    return record.is_verify_ready()


def _parse_scanned_with_vision_api(
    img_bgr: Optional["np.ndarray"],
    config: Optional[Dict[str, Any]],
) -> Optional[Dict[str, str]]:
    """
    当扫描件无法通过二维码解码时，若已配置视觉大模型 API Key，
    自动将扫描件首页图像发给视觉大模型提取结构化票面信息。
    """
    if img_bgr is None or cv2 is None or not config:
        return None

    api_cfg = config.get("captcha", {}).get("vision_api", {})
    provider, base_url, api_key, model = resolve_vision_api_credentials(config)
    if not api_key:
        return None

    base_url = base_url.rstrip("/")
    timeout_sec = int(api_cfg.get("timeout_sec", 45))

    # 限制最大边长至 1600px，兼顾清晰度与上传速度
    h, w = img_bgr.shape[:2]
    max_side = max(h, w)
    send_img = img_bgr
    if max_side > 1600:
        scale = 1600.0 / max_side
        send_img = cv2.resize(img_bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    ok, enc = cv2.imencode(".jpg", send_img, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok:
        return None
    b64 = base64.b64encode(enc.tobytes()).decode("ascii")

    prompt = (
        "请从这张中国增值税发票扫描件中提取查验所需字段，仅输出一个合法的 JSON 对象，不要包含 Markdown 代码块或任何解释：\n"
        '{"invoice_type":"digital|vat_normal|vat_special","invoice_code":"","invoice_number":"",'
        '"issue_date":"YYYYMMDD","total_amount":"小写价税合计","amount_without_tax":"不含税金额",'
        '"check_code":"校验码全部数字或后6位","seller_name":"销售方名称"}\n'
        "规则：数电票（20位发票号码且无发票代码）invoice_type填digital；传统普票填vat_normal；传统专票填vat_special；缺失字段留空字符串。"
    )

    try:
        if provider == "gemini":
            gemini_base = base_url or "https://generativelanguage.googleapis.com"
            url = f"{gemini_base}/v1beta/models/{model}:generateContent"
            headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
            payload: Dict[str, Any] = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                        ]
                    }
                ]
            }
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout_sec) if httpx is not None else post_json(url, headers=headers, payload=payload, timeout_sec=timeout_sec)
            resp.raise_for_status()
            data = resp.json()
            raw_text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
        elif provider == "anthropic":
            url = base_url if base_url.endswith("/messages") else f"{base_url}/v1/messages"
            headers = {
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model,
                "max_tokens": 300,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                            {"type": "text", "text": prompt},
                        ],
                    }
                ],
            }
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout_sec) if httpx is not None else post_json(url, headers=headers, payload=payload, timeout_sec=timeout_sec)
            resp.raise_for_status()
            raw_text = resp.json().get("content", [{}])[0].get("text", "")
        else:
            url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model,
                "temperature": 0,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                        ],
                    }
                ],
            }
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout_sec) if httpx is not None else post_json(url, headers=headers, payload=payload, timeout_sec=timeout_sec)
            resp.raise_for_status()
            raw_text = resp.json()["choices"][0]["message"]["content"]

        m_json = re.search(r"\{[\s\S]*\}", str(raw_text))
        if not m_json:
            return None
        parsed = json.loads(m_json.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _apply_llm_fields_to_record(record: InvoiceRecord, data: Dict[str, Any]) -> bool:
    inv_code = re.sub(r"\D+", "", str(data.get("invoice_code") or ""))
    inv_num = re.sub(r"\D+", "", str(data.get("invoice_number") or ""))
    issue_date = _normalize_date(str(data.get("issue_date") or ""))
    total_amount = _normalize_amount(str(data.get("total_amount") or ""))
    net_amount = _normalize_amount(str(data.get("amount_without_tax") or ""))
    check_code = re.sub(r"\D+", "", str(data.get("check_code") or ""))
    seller = str(data.get("seller_name") or "").strip()
    raw_type = str(data.get("invoice_type") or "").lower().strip()

    if raw_type == "digital" or (not inv_code and len(inv_num) == 20):
        record.invoice_type = InvoiceType.DIGITAL
    elif raw_type == "vat_special":
        record.invoice_type = InvoiceType.VAT_SPECIAL
    elif raw_type == "vat_normal" or inv_code:
        record.invoice_type = InvoiceType.VAT_NORMAL
    else:
        return False

    record.invoice_code = inv_code if record.invoice_type != InvoiceType.DIGITAL else ""
    record.invoice_number = inv_num
    record.issue_date = issue_date
    record.total_amount = total_amount or net_amount
    record.amount_without_tax = net_amount or total_amount
    record.check_code = check_code
    if seller:
        record.seller_name = seller
    return record.is_verify_ready()


def parse_invoice_pdf(pdf_path: str | Path, config: Optional[Dict[str, Any]] = None) -> InvoiceRecord:
    """
    解析单个电子发票 PDF 或图片扫描件：
    - 原生电子发票：直接解析文本层 + 二维码校验；
    - 扫描件/图片发票：先离线高精度二维码解码，若无二维码且配置了视觉大模型 API Key 则自动调用视觉识别。
    """
    path = Path(pdf_path)
    record = InvoiceRecord(
        file_path=str(path.resolve()),
        file_name=path.name,
    )

    # OFD / XML 原生电子发票文件：直接交由国税平台「导入」自动解析
    if path.suffix.lower() in PLATFORM_IMPORT_ONLY_SUFFIXES:
        try:
            record.file_hash = compute_file_hash(path)
        except Exception:
            pass
        record.invoice_type = InvoiceType.DIGITAL
        record.status = VerifyStatus.PENDING
        record.message = "等待通过国税平台「导入」自动解析"
        record.extra["import_only"] = True
        return record

    try:
        record.file_hash = compute_file_hash(path)
        full_text, qr_payload, first_page_bgr = _extract_text_and_qr(path)
    except PermissionError as exc:
        record.status = VerifyStatus.FAILED_PARSE
        record.message = f"文件加密无法解析: {exc}"
        return record
    except Exception as exc:
        record.status = VerifyStatus.FAILED_PARSE
        record.message = f"文件打开或解析异常: {exc}"
        return record

    compact_text = re.sub(r"[ \t]+", " ", full_text).strip()
    non_space_len = len(re.sub(r"\s+", "", compact_text))
    qr_data = _parse_qr_fields(qr_payload) if qr_payload else {}

    # 1. 判定是否为扫描件/图片型发票（无有效电子文本层）
    has_keyword = any(kw in compact_text for kw in INVOICE_KEYWORDS)
    if non_space_len < 20 or not has_keyword:
        # 1A. 优先尝试离线二维码识别（零费用、毫秒级、直接提取全部查验字段）
        if _apply_qr_to_record(record, qr_data):
            record.status = VerifyStatus.PENDING
            record.message = "扫描件（二维码离线识别成功）"
            record.extra["scanned_source"] = "qr"
            return record

        # 1B. 若无二维码/二维码模糊，尝试调用已配置的视觉大模型 API 识别扫描件
        llm_fields = _parse_scanned_with_vision_api(first_page_bgr, config)
        if llm_fields and _apply_llm_fields_to_record(record, llm_fields):
            record.status = VerifyStatus.PENDING
            record.message = "扫描件（视觉大模型识别成功）"
            record.extra["scanned_source"] = "vision_api"
            return record

        # 1C. 若明显为非发票报销附件（如打车行程单/行程报销单/消费明细/电子回单），直接归类为非发票/未解析
        if is_non_invoice_attachment(record.file_name, compact_text, has_invoice_number=False, has_qr=bool(qr_data)):
            record.invoice_type = InvoiceType.UNKNOWN
            record.status = VerifyStatus.NON_INVOICE
            record.message = "非发票文件或未识别到发票要素，未提交查验"
            return record

        # 1D. 仍无法提取时标记为扫描件跳过，并给出可操作引导
        record.invoice_type = InvoiceType.SCANNED
        record.status = VerifyStatus.SKIPPED_SCANNED
        has_api_key = bool(config and resolve_vision_api_credentials(config)[2])
        if has_api_key:
            record.message = "扫描件未识别到完整票面字段（二维码与视觉识别均未提取完整），已跳过"
        else:
            record.message = "扫描件未检测到有效二维码；在设置中填写视觉大模型 API Key 后可自动识别扫描件"
        return record

    # 2. 原生文本层 PDF：提取发票号码（区分 20 位数电票与 8 位传统票）
    m_num20 = re.search(r"发票号码\s*[:：]?\s*(\d{20})", compact_text)
    if not m_num20:
        m_num20 = re.search(r"(?<!\d)(\d{20})(?!\d)", compact_text)

    m_code = re.search(r"发票代码\s*[:：]?\s*(\d{10,12})", compact_text)
    m_num8 = re.search(r"发票号码\s*[:：]?\s*(\d{8})(?!\d)", compact_text)

    # 3. 提取开票日期（兼容航空电子客票行程单的“填开日期”，避免误抓航班/乘车日期）
    m_date = re.search(r"(?:开票日期|填开日期)\s*[:：]?\s*(20\d{2}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?)", compact_text)
    if not m_date:
        m_date = re.search(r"(20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)", compact_text)
    issue_date = _normalize_date(m_date.group(1)) if m_date else ""
    if not issue_date and qr_data.get("issue_date"):
        issue_date = qr_data["issue_date"]

    # 4. 提取校验码（传统普票 20 位数字，常带空格分组）
    m_check = re.search(r"校\s*验\s*码\s*[:：]?\s*([\d\s]{20,28})", compact_text)
    check_code = re.sub(r"\s+", "", m_check.group(1)) if m_check else ""
    if len(check_code) > 20:
        check_code = check_code[:20]
    if not check_code and qr_data.get("check_code"):
        check_code = qr_data["check_code"]

    # 5. 提取不含税金额、税额与价税合计（严格区分“合计”行不含税金额与“价税合计”含税总额）
    # 5A. 提取“合 计”行的不含税金额与税额（兼容同行或换行排版：合 计 ¥909.43 ¥54.57）
    amount_without_tax = ""
    tax_amount = ""
    m_net_tax = re.search(
        r"合\s*计[^\n]*?(?:CNY|[¥￥])\s*(-?[\d,]+\.\d{2})(?:[^\n]*?(?:CNY|[¥￥])\s*(-?[\d,]+\.\d{2}))?",
        compact_text,
        re.IGNORECASE,
    )
    if not m_net_tax:
        m_net_tax = re.search(
            r"合\s*计[\s\S]{0,40}?(?:CNY|[¥￥])\s*(-?[\d,]+\.\d{2})(?:[\s\S]{0,25}?(?:CNY|[¥￥])\s*(-?[\d,]+\.\d{2}))?",
            compact_text,
            re.IGNORECASE,
        )
    if m_net_tax:
        # 避免跨入“价税合计”区域
        matched_span = m_net_tax.group(0)
        if "价税合计" not in matched_span:
            amount_without_tax = _normalize_amount(m_net_tax.group(1))
            if m_net_tax.group(2):
                tax_amount = _normalize_amount(m_net_tax.group(2))

    computed_total = ""
    if amount_without_tax and tax_amount:
        try:
            computed_total = f"{float(amount_without_tax) + float(tax_amount):.2f}"
        except ValueError:
            computed_total = ""

    # 5B. 提取价税合计（小写）与大写金额
    is_aviation = ("航空运输" in compact_text) or ("客票行程单" in compact_text)
    is_railway = ("铁路电子客票" in compact_text) or ("火车票" in compact_text)

    m_total = re.search(r"[（(]\s*小\s*写\s*[）)]\s*(?:CNY|[¥￥])?\s*(-?[\d,]+\.\d{2})", compact_text, re.IGNORECASE)
    if not m_total:
        # 兼容 PDF 文本层中“价税合计（大写） / （小写） / 玖佰陆拾肆圆整 / ¥964.00”跨行分离的情况
        m_jshj = re.search(r"价\s*税\s*合\s*计([\s\S]{0,120})", compact_text)
        if m_jshj:
            jshj_chunk = m_jshj.group(1).split("备注")[0]
            m_total = re.search(r"(?:CNY|[¥￥])\s*(-?[\d,]+\.\d{2})", jshj_chunk, re.IGNORECASE)
    if not m_total and is_aviation:
        # 仅航空运输电子客票行程单使用“合计 CNY 950.00”作为价税合计，普通发票绝不误用“合计”行
        m_total = re.search(r"合\s*计\s*(?:CNY|[¥￥])\s*(-?[\d,]+\.\d{2})", compact_text, re.IGNORECASE)
    if not m_total and is_railway:
        m_total = re.search(r"票\s*价\s*[:：]?\s*(?:CNY|[¥￥])?\s*(-?[\d,]+\.\d{2})", compact_text, re.IGNORECASE)
    total_amount = _normalize_amount(m_total.group(1)) if m_total else ""

    # 5C. 解析“价税合计（大写）”中文大写金额作为校验与兜底（如“玖佰陆拾肆圆整” -> “964.00”）
    uppercase_total = ""
    m_upper = re.search(r"价\s*税\s*合\s*计([\s\S]{0,100})", compact_text)
    if m_upper:
        uppercase_total = _parse_chinese_uppercase_amount(m_upper.group(1).split("备注")[0])

    # 5D. 交叉校验：如果提取到的价税合计缺失，或误抓成了不含税金额（而税额 > 0），自动修正为含税总额
    if not total_amount:
        total_amount = uppercase_total or computed_total
    elif amount_without_tax:
        try:
            tot_f = float(total_amount)
            net_f = float(amount_without_tax)
            if abs(tot_f - net_f) < 0.005:
                if computed_total and abs(float(computed_total) - net_f) >= 0.01:
                    total_amount = computed_total
                elif uppercase_total and abs(float(uppercase_total) - net_f) >= 0.01:
                    total_amount = uppercase_total
        except ValueError:
            pass

    if not amount_without_tax and qr_data.get("amount"):
        amount_without_tax = qr_data["amount"]

    # 6. 提取销售方名称（统一复用头部截断 + 黑名单校验 + 航空/铁路规则，防串栏脏值）
    seller_name = extract_seller_from_result_text(compact_text)

    # 7. 判定票种并填充字段
    invoice_code = m_code.group(1) if m_code else qr_data.get("invoice_code", "")

    if invoice_code:
        invoice_number = m_num8.group(1) if m_num8 else qr_data.get("invoice_number", "")
        is_special = ("专用发票" in compact_text) and ("普通发票" not in compact_text)
        record.invoice_type = InvoiceType.VAT_SPECIAL if is_special else InvoiceType.VAT_NORMAL
        record.invoice_code = invoice_code
        record.invoice_number = invoice_number
        record.issue_date = issue_date
        record.total_amount = total_amount
        record.amount_without_tax = amount_without_tax
        record.check_code = check_code
    elif m_num20 and (m_num20.group(1) != check_code):
        record.invoice_type = InvoiceType.DIGITAL
        record.invoice_number = m_num20.group(1)
        record.issue_date = issue_date
        record.total_amount = total_amount or computed_total or uppercase_total or amount_without_tax
        record.amount_without_tax = amount_without_tax
    else:
        record.invoice_type = InvoiceType.UNKNOWN
        record.invoice_number = (m_num8.group(1) if m_num8 else "") or qr_data.get("invoice_number", "")
        record.issue_date = issue_date
        record.total_amount = total_amount
        record.amount_without_tax = amount_without_tax
        record.check_code = check_code

    record.seller_name = seller_name

    if record.is_verify_ready():
        record.status = VerifyStatus.PENDING
        record.message = "解析成功"
    elif is_non_invoice_attachment(
        record.file_name,
        compact_text,
        has_invoice_number=bool(record.invoice_number),
        has_qr=bool(qr_data),
    ):
        record.status = VerifyStatus.NON_INVOICE
        record.message = "非发票文件或未识别到发票要素，未提交查验"
    else:
        record.status = VerifyStatus.FAILED_PARSE
        missing = []
        if record.invoice_type in (InvoiceType.VAT_NORMAL, InvoiceType.VAT_SPECIAL) and not record.invoice_code:
            missing.append("发票代码")
        if not record.invoice_number:
            missing.append("发票号码")
        if not record.issue_date:
            missing.append("开票日期")
        if not record.get_verify_amount_or_code():
            missing.append("金额/校验码")
        record.message = f"关键字段提取不完整（缺少: {', '.join(missing) or '票种特征'}）"

    return record


def _is_strict_subpath(child: Path, parent: Path) -> bool:
    """判断 child 是否为 parent 的严格子路径（child 在 parent 内部且不等于 parent）。"""
    if child == parent:
        return False
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def scan_invoice_folder(
    folder_path: str | Path,
    exclude_dir: str | Path | None = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[InvoiceRecord]:
    """
    递归扫描目录下所有层级子文件夹中的电子发票 PDF / OFD / XML 与图片扫描件并预解析：
    - 自动跳过工具生成的 `查验输出` 目录与 `已归档_*` 归档目录，防止死循环或重复扫描；
    - 每条记录的 extra["source_folder"] 记录相对于所选发票文件夹的子目录路径（根目录为空）。
    """
    root = Path(folder_path).resolve()
    if not root.exists():
        return []

    exclude_subpaths: List[Path] = []
    if exclude_dir:
        exclude_path = Path(exclude_dir).resolve()
        if _is_strict_subpath(exclude_path, root):
            exclude_subpaths.append(exclude_path)
        else:
            pdfs_out = (exclude_path / "pdfs").resolve()
            if _is_strict_subpath(pdfs_out, root):
                exclude_subpaths.append(pdfs_out)

    supported_exts = {".pdf"} | SUPPORTED_IMAGE_SUFFIXES | PLATFORM_IMPORT_ONLY_SUFFIXES
    candidate_files: List[Path] = []
    for fpath in sorted(root.rglob("*"), key=lambda p: (p.parent.as_posix().lower(), p.name.lower())):
        if not fpath.is_file() or fpath.suffix.lower() not in supported_exts:
            continue
        resolved = fpath.resolve()
        try:
            rel_parts = resolved.relative_to(root).parts
        except ValueError:
            continue
        # 跳过生成目录（查验输出 / 已归档_...）内的文件，防止把结果 PDF 当发票再次扫描
        parent_parts = rel_parts[:-1]
        if any(part == "查验输出" or part.startswith("已归档_") for part in parent_parts):
            continue
        if any(_is_strict_subpath(resolved, ex) for ex in exclude_subpaths):
            continue
        if "_查验结果" in fpath.stem:
            continue
        candidate_files.append(fpath)

    records: List[InvoiceRecord] = []
    for fpath in candidate_files:
        rec = parse_invoice_pdf(fpath, config=config)
        try:
            rel_dir = fpath.resolve().parent.relative_to(root)
            rec.extra["source_folder"] = "" if str(rel_dir) == "." else rel_dir.as_posix()
        except ValueError:
            rec.extra["source_folder"] = ""
        records.append(rec)
    return records
