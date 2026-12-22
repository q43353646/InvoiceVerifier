from __future__ import annotations

import re
from typing import Any, Dict, List

SELLER_DIRTY_KEYWORDS = (
    "统一社",
    "社会信用",
    "纳税人",
    "识别号",
    "填开日期",
    "开票日期",
    "开户银行",
    "银行账号",
    "开户行",
    "地址",
    "电话",
    "密码区",
    "机器编号",
    "合计金额",
    "价税合计",
)

NON_INVOICE_KEYWORDS = (
    "行程报销单",
    "打车行程单",
    "网约车行程单",
    "消费明细",
    "账单明细",
    "电子回单",
    "差旅申请",
    "费用报销单",
    "付款回单",
    "水单",
)

_TRAILING_CODE_RE = re.compile(
    r"\s*(?:统一社会信用代码|纳税人识别号|社会信用代码|识别号|税号|开户行|地址|电话|填开日期|开票日期).*$"
)
_LABEL_PREFIX_RE = re.compile(r"^(?:销\s*售\s*方|购\s*买\s*方|名\s*称)\s*[:：]?\s*")


def normalize_issue_date_iso(raw: str) -> str:
    """将 YYYYMMDD / YYYY年MM月DD日 / YYYY-MM-DD / YYYY/MM/DD 统一转为 YYYY-MM-DD。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    m = re.search(r"(20\d{2})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    digits = re.sub(r"\D+", "", text)
    if len(digits) >= 8 and digits[:2] == "20":
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def normalize_issue_date_compact(raw: str) -> str:
    """统一转为 YYYYMMDD。"""
    iso = normalize_issue_date_iso(raw)
    return iso.replace("-", "") if iso else ""


def parse_amount_float(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text:
        return 0.0
    cleaned = re.sub(r"[,¥￥\s]|CNY", "", text, flags=re.IGNORECASE)
    try:
        return float(cleaned)
    except (TypeError, ValueError):
        return 0.0


def sanitize_seller_name(raw: str, buyer_name: str = "") -> str:
    """清洗并校验候选销售方名称，过滤脏串与购买方误取。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = re.split(r"[\r\n]", text)[0].strip()
    text = _LABEL_PREFIX_RE.sub("", text).strip()
    text = _TRAILING_CODE_RE.sub("", text).strip()
    # 去除首尾无意义标点与空白
    text = text.strip(" :：;；,，|丨[]【】")
    text = re.sub(r"\s{2,}", " ", text).strip()

    if len(text) < 2 or len(text) > 80:
        return ""
    if re.fullmatch(r"[\d\W_]+", text):
        return ""
    if any(bad in text for bad in SELLER_DIRTY_KEYWORDS):
        return ""

    norm_buyer = re.sub(r"\s+", "", str(buyer_name or ""))
    norm_self = re.sub(r"\s+", "", text)
    if norm_buyer and norm_self == norm_buyer:
        return ""
    return text


def _truncate_invoice_header(text: str) -> str:
    """在明细/备注之前截断正文，彻底避开备注中的开户银行名称等干扰。"""
    cut_positions: List[int] = []
    for pat in (
        r"项\s*目\s*名\s*称",
        r"货\s*物\s*或\s*应\s*税\s*劳\s*务",
        r"备\s*注\s*[:：]?",
    ):
        m = re.search(pat, text)
        if m:
            cut_positions.append(m.start())
    if cut_positions:
        return text[: min(cut_positions)]
    return text


def _extract_buyer_name(header_text: str) -> str:
    m = re.search(r"购\s*买\s*方\s*名\s*称\s*[:：]\s*([^\n]+)", header_text)
    if m:
        return sanitize_seller_name(m.group(1))
    m_all = re.findall(r"名\s*称\s*[:：]\s*([^\n]+)", header_text)
    if m_all:
        return sanitize_seller_name(m_all[0])
    return ""


def extract_seller_from_result_text(result_text: str) -> str:
    """
    从国税查验结果页或本地 PDF 文本中精准提取销售方名称：
    1. 航空运输电子客票行程单 -> 填开单位；
    2. 铁路电子客票 -> 固定返回 "中国铁路"；
    3. 普通/专用/数电发票 -> 头部截断（项目名称/货物或应税劳务/备注之前）+ 双栏取第 2 个有效名称；
    4. 黑名单与购买方兜底校验。
    """
    text = str(result_text or "").strip()
    if not text:
        return ""

    # 1. 航空运输电子客票行程单
    if ("航空运输电子客票行程单" in text) or ("填开单位" in text) or ("填 开 单 位" in text):
        m_air = re.search(
            r"填\s*开\s*单\s*位\s*[:：]\s*([^\n]+?)(?=\s*填\s*开\s*日\s*期|\s*$|\n)",
            text,
        )
        if m_air:
            cleaned = sanitize_seller_name(m_air.group(1))
            if cleaned:
                return cleaned

    # 2. 铁路电子客票（绝不误取购买方名称）
    if ("铁路电子客票" in text) or ("买票请到12306" in text) or ("铁路客票" in text):
        return "中国铁路"

    # 3. 截断头部，避开明细与备注中的开户银行名称等干扰
    header = _truncate_invoice_header(text)
    buyer_name = _extract_buyer_name(header)

    # 3A. 若明确出现「销售方名称：xxx」直接优先提取
    m_explicit = re.search(r"销\s*售\s*方\s*名\s*称\s*[:：]\s*([^\n]+)", header)
    if m_explicit:
        cand = sanitize_seller_name(m_explicit.group(1), buyer_name=buyer_name)
        if cand:
            return cand

    # 3B. 提取头部所有「名称：xxx」（处理同一行两栏：名称：买方  名称：卖方）
    raw_matches: List[tuple[int, str]] = []
    for m in re.finditer(r"名\s*称\s*[:：]\s*([^\n]+)", header):
        chunk = m.group(1)
        # 若同行紧跟第二个「名称：」，先截断第一栏，再把第二栏也加入
        sub_parts = re.split(r"名\s*称\s*[:：]", chunk)
        for offset_idx, part in enumerate(sub_parts):
            cand = sanitize_seller_name(part)
            if cand:
                raw_matches.append((m.start() + offset_idx, cand))

    if len(raw_matches) >= 2:
        first_buyer = raw_matches[0][1]
        for _, cand in raw_matches[1:]:
            checked = sanitize_seller_name(cand, buyer_name=first_buyer)
            if checked:
                return checked
    elif len(raw_matches) == 1:
        pos, only_cand = raw_matches[0]
        m_seller_hdr = re.search(r"销\s*售\s*方", header)
        if m_seller_hdr and pos > m_seller_hdr.start():
            checked = sanitize_seller_name(only_cand, buyer_name=buyer_name)
            if checked:
                return checked

    return ""


def extract_missing_fields_from_result_text(result_text: str) -> Dict[str, str]:
    """
    从国税查验结果页文本中补齐缺失的发票号码、开票日期(YYYYMMDD)与价税合计，
    主要用于平台导入（OFD/XML/扫描件）场景回填历史库与统计分析字段。
    """
    text = str(result_text or "").strip()
    if not text:
        return {}

    out: Dict[str, str] = {}

    # 发票号码（20 位数电票优先，其次 8 位传统票）
    m_num20 = re.search(r"发\s*票\s*号\s*码\s*[:：]?\s*(\d{20})", text)
    if m_num20:
        out["invoice_number"] = m_num20.group(1)
    else:
        m_num8 = re.search(r"发\s*票\s*号\s*码\s*[:：]?\s*(\d{8})(?!\d)", text)
        if m_num8:
            out["invoice_number"] = m_num8.group(1)

    # 发票代码（传统发票）
    m_code = re.search(r"发\s*票\s*代\s*码\s*[:：]?\s*(\d{10,12})", text)
    if m_code:
        out["invoice_code"] = m_code.group(1)

    # 开票日期 / 填开日期 -> YYYYMMDD
    m_date = re.search(
        r"(?:开\s*票\s*日\s*期|填\s*开\s*日\s*期)\s*[:：]?\s*(20\d{2}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?|\d{8})",
        text,
    )
    if m_date:
        compact_date = normalize_issue_date_compact(m_date.group(1))
        if compact_date:
            out["issue_date"] = compact_date

    # 价税合计（小写）优先，其次航空合计/铁路票价
    m_total = re.search(r"[（(]\s*小\s*写\s*[）)]\s*(?:CNY|[¥￥])?\s*(-?[\d,]+\.\d{2})", text, re.IGNORECASE)
    if not m_total:
        m_jshj = re.search(r"价\s*税\s*合\s*计([\s\S]{0,120})", text)
        if m_jshj:
            m_total = re.search(r"(?:CNY|[¥￥]|CNY)\s*(-?[\d,]+\.\d{2})", m_jshj.group(1).split("备注")[0], re.IGNORECASE)
    if not m_total and ("航空运输" in text or "行程单" in text):
        m_total = re.search(r"合\s*计\s*(?:CNY|[¥￥])?\s*(-?[\d,]+\.\d{2})", text, re.IGNORECASE)
    if not m_total and ("铁路电子客票" in text or "买票请到12306" in text):
        m_total = re.search(r"票\s*价\s*[:：]?\s*(?:CNY|[¥￥])?\s*(-?[\d,]+\.\d{2})", text, re.IGNORECASE)
    if m_total:
        val = parse_amount_float(m_total.group(1))
        if val != 0.0:
            out["total_amount"] = f"{val:.2f}"

    return out


def is_non_invoice_attachment(
    file_name: str,
    compact_text: str,
    *,
    has_invoice_number: bool = False,
    has_qr: bool = False,
) -> bool:
    """判定文件是否明显属于非发票报销附件（如行程报销单、打车行程单、账单明细、电子回单等）。"""
    if has_invoice_number or has_qr:
        return False
    combined = f"{file_name or ''} {compact_text or ''}"
    # 明确出现国税发票抬头或 20 位电子发票特征时，不误判为非发票
    if any(sig in (compact_text or "") for sig in ("电子发票（普通发票）", "电子发票（增值税专用发票）", "增值税电子普通发票", "增值税电子专用发票", "铁路电子客票", "航空运输电子客票行程单")):
        return False
    return any(kw in combined for kw in NON_INVOICE_KEYWORDS)
