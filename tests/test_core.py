from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from openpyxl import load_workbook

from core.captcha_solver import detect_target_color, filter_captcha_by_color
from core.excel_exporter import StateManager, export_to_excel
from core.models import InvoiceRecord, InvoiceType, VerifyStatus
from core.pdf_parser import parse_invoice_pdf


def _create_text_pdf(pdf_path: Path, lines: list[str]) -> None:
    """生成跨平台含中文与数字文本层的合成测试 PDF（优先 PyMuPDF 内置中文字体，回退 reportlab）。"""
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open()
        page = doc.new_page()
        y = 60
        for line in lines:
            page.insert_text((50, y), line, fontname="china-s", fontsize=11)
            y += 22
        doc.save(str(pdf_path))
        doc.close()
        return
    except Exception:
        pass

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    c = canvas.Canvas(str(pdf_path), pagesize=A4)
    c.setFont("STSong-Light", 11)
    y = 800
    for line in lines:
        c.drawString(50, y, line)
        y -= 22
    c.save()


class TestCoreModules(unittest.TestCase):
    def test_color_detection_and_filtering(self) -> None:
        self.assertEqual(detect_target_color("请输入图中红色文字"), "red")
        self.assertEqual(detect_target_color("请输入蓝色字符"), "blue")
        self.assertEqual(detect_target_color("请输入黄色文字"), "yellow")
        self.assertIsNone(detect_target_color("请输入全部文字"))

        # 生成一张包含红、蓝两块色块的合成验证码图，验证红色过滤仅保留红块
        img = np.full((60, 120, 3), 255, dtype=np.uint8)
        img[10:40, 10:40] = (0, 0, 255)   # BGR 红色
        img[10:40, 70:100] = (255, 0, 0)  # BGR 蓝色
        ok, buf = cv2.imencode(".png", img)
        self.assertTrue(ok)

        filtered_bytes = filter_captcha_by_color(buf.tobytes(), "red")
        out = cv2.imdecode(np.frombuffer(filtered_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(out)
        # 过滤并紧凑裁剪后，应保留红色区块转成的深色像素，且不再包含右侧蓝色区块宽度
        # （滤波输出经过 2x 三次插值放大，边缘存在灰度过渡，因此统计深色像素而非纯黑）
        dark_pixels = int(np.sum(np.all(out < 80, axis=2)))
        self.assertGreater(dark_pixels, 500)
        self.assertLess(out.shape[1], 140)

    def test_pdf_parsing_all_invoice_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # 1. 数电票
            p_digital = tmp_dir / "digital_invoice.pdf"
            _create_text_pdf(
                p_digital,
                [
                    "电子发票（普通发票）",
                    "发票号码：24112000000012345678",
                    "开票日期：2026年12月01日",
                    "购买方名称：测试采购有限公司",
                    "销售方名称：北京云帆科技有限公司",
                    "价税合计（大写）壹佰元整 （小写）¥100.00",
                ],
            )
            rec_d = parse_invoice_pdf(p_digital)
            self.assertEqual(rec_d.invoice_type, InvoiceType.DIGITAL)
            self.assertEqual(rec_d.invoice_number, "24112000000012345678")
            self.assertEqual(rec_d.issue_date, "20261201")
            self.assertEqual(rec_d.total_amount, "100.00")
            self.assertEqual(rec_d.status, VerifyStatus.PENDING)

            # 2. 传统增值税电子普通发票
            p_normal = tmp_dir / "vat_normal.pdf"
            _create_text_pdf(
                p_normal,
                [
                    "北京增值税电子普通发票",
                    "发票代码：011002300111",
                    "发票号码：87654321",
                    "开票日期：2026年11月15日",
                    "校验码：12345 67890 12345 67890",
                    "合 计 ¥200.00 ¥12.00",
                    "价税合计（小写）¥212.00",
                ],
            )
            rec_n = parse_invoice_pdf(p_normal)
            self.assertEqual(rec_n.invoice_type, InvoiceType.VAT_NORMAL)
            self.assertEqual(rec_n.invoice_code, "011002300111")
            self.assertEqual(rec_n.invoice_number, "87654321")
            self.assertEqual(rec_n.check_code_last6, "567890")
            self.assertEqual(rec_n.status, VerifyStatus.PENDING)

            # 3. 传统增值税电子专用发票
            p_spec = tmp_dir / "vat_special.pdf"
            _create_text_pdf(
                p_spec,
                [
                    "北京增值税电子专用发票",
                    "发票代码：011002300222",
                    "发票号码：11223344",
                    "开票日期：2026年10月08日",
                    "合 计 ¥1000.00 ¥130.00",
                    "价税合计（小写）¥1130.00",
                ],
            )
            rec_s = parse_invoice_pdf(p_spec)
            self.assertEqual(rec_s.invoice_type, InvoiceType.VAT_SPECIAL)
            self.assertEqual(rec_s.amount_without_tax, "1000.00")
            self.assertEqual(rec_s.get_verify_amount_or_code(), "1000.00")
            self.assertEqual(rec_s.status, VerifyStatus.PENDING)

            # 4. 扫描件（空文本层 PDF）
            p_scan = tmp_dir / "scanned_empty.pdf"
            _create_text_pdf(p_scan, [])
            rec_scan = parse_invoice_pdf(p_scan)
            self.assertEqual(rec_scan.invoice_type, InvoiceType.SCANNED)
            self.assertEqual(rec_scan.status, VerifyStatus.SKIPPED_SCANNED)

    def test_state_manager_and_excel_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            rec1 = InvoiceRecord(
                file_path="/tmp/a.pdf",
                file_name="a.pdf",
                file_hash="hash_aaa",
                invoice_type=InvoiceType.DIGITAL,
                invoice_number="24112000000012345678",
                issue_date="20261201",
                total_amount="100.00",
                seller_name="北京云帆科技有限公司",
                verify_method="平台导入",
                status=VerifyStatus.SUCCESS_MATCH,
                verify_time="2026-12-18 14:10:00",
                result_pdf_name="a_345678_查验结果.pdf",
                message="查验一致",
            )
            rec2 = InvoiceRecord(
                file_path="/tmp/b.pdf",
                file_name="b.pdf",
                file_hash="hash_bbb",
                invoice_type=InvoiceType.SCANNED,
                status=VerifyStatus.SKIPPED_SCANNED,
                message="扫描件跳过",
            )

            mgr = StateManager(out_dir)
            mgr.update_record(rec1)

            # 模拟重启后断点恢复
            fresh = InvoiceRecord(
                file_path="/tmp/a.pdf",
                file_name="a.pdf",
                file_hash="hash_aaa",
                invoice_type=InvoiceType.DIGITAL,
                status=VerifyStatus.PENDING,
            )
            mgr2 = StateManager(out_dir)
            mgr2.apply_resume_state([fresh])
            self.assertEqual(fresh.status, VerifyStatus.SUCCESS_MATCH)
            self.assertEqual(fresh.verify_method, "平台导入")
            self.assertTrue(fresh.extra.get("resumed"))

            # 导出 Excel 并校验内容
            excel_path = export_to_excel([rec1, rec2], out_dir)
            self.assertTrue(excel_path.exists())
            wb = load_workbook(excel_path)
            ws = wb.active
            self.assertEqual(ws.max_row, 3)
            self.assertEqual(ws.cell(row=2, column=5).value, "24112000000012345678")
            self.assertEqual(ws.cell(row=2, column=8).value, "平台导入")
            self.assertEqual(ws.cell(row=2, column=9).value, "一致")
            self.assertEqual(ws.cell(row=3, column=8).value, "-")
            self.assertEqual(ws.cell(row=3, column=9).value, "扫描件跳过")


    def test_vision_api_connection_cases(self) -> None:
        from unittest.mock import MagicMock, patch
        import core.captcha_solver as cs

        # 1. Parameter validation
        ok, ms, msg = cs.test_vision_api_connection("openai_compatible", "", "sk-test", "deepseek-flash")
        self.assertFalse(ok)
        self.assertIn("Base URL", msg)

        ok, ms, msg = cs.test_vision_api_connection("openai_compatible", "https://api.deepseek.com", "", "deepseek-flash")
        self.assertFalse(ok)
        self.assertIn("API Key", msg)

        # 2. Mocked HTTP 200 & 401
        fake_httpx = MagicMock()
        resp_ok = MagicMock(status_code=200, text="ok")
        resp_ok.json.return_value = {"choices": [{"message": {"content": "pong"}}]}
        fake_httpx.post.return_value = resp_ok

        with patch.object(cs, "httpx", fake_httpx):
            ok, ms, msg = cs.test_vision_api_connection(
                "openai_compatible", "https://api.deepseek.com", "sk-real-key", "deepseek-flash"
            )
            self.assertTrue(ok)
            self.assertGreaterEqual(ms, 1)
            self.assertIn("连通成功", msg)

            resp_401 = MagicMock(status_code=401, text="Unauthorized")
            resp_401.json.return_value = {"error": {"message": "Invalid key"}}
            fake_httpx.post.return_value = resp_401
            ok, ms, msg = cs.test_vision_api_connection(
                "openai_compatible", "https://api.deepseek.com", "sk-bad-key", "deepseek-flash"
            )
            self.assertFalse(ok)
            self.assertIn("401", msg)


    def test_scan_folder_output_dir_relations(self) -> None:
        from core.pdf_parser import scan_invoice_folder

        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            in_dir = desktop / "测试发票"
            in_dir.mkdir()
            sample = in_dir / "invoice1.PDF"
            _create_text_pdf(sample, ["电子发票（普通发票）", "发票号码：24112000000012345678", "开票日期：2026年12月01日", "价税合计（小写）¥10.00"])

            # 1. 输出目录是输入目录的上级目录（Desktop vs Desktop/测试发票） -> 必须正常扫到
            recs_parent = scan_invoice_folder(in_dir, exclude_dir=desktop)
            self.assertEqual(len(recs_parent), 1)

            # 2. 输出目录与输入目录相同 -> 必须正常扫到，但忽略 pdfs 子目录和 _查验结果 文件
            (in_dir / "pdfs").mkdir()
            _create_text_pdf(in_dir / "pdfs" / "out.pdf", ["电子发票（普通发票）"])
            _create_text_pdf(in_dir / "invoice1_查验结果.pdf", ["电子发票（普通发票）"])
            recs_same = scan_invoice_folder(in_dir, exclude_dir=in_dir)
            self.assertEqual(len(recs_same), 1)

            # 3. 输出目录是输入目录的子目录 -> 子目录内文件应被排除
            (in_dir / "pdfs" / "out.pdf").unlink()
            sub_out = in_dir / "查验结果输出"
            sub_out.mkdir()
            _create_text_pdf(sub_out / "other.pdf", ["电子发票（普通发票）"])
            recs_child = scan_invoice_folder(in_dir, exclude_dir=sub_out)
            self.assertEqual(len(recs_child), 1)


    def test_scanned_invoice_qr_and_llm(self) -> None:
        from unittest.mock import MagicMock, patch
        import core.pdf_parser as pp

        # 1. QR 离线解析（数电票 + 传统普票）
        rec_d = InvoiceRecord(file_path="/tmp/s1.png", file_name="s1.png")
        qr_d = pp._parse_qr_fields("01,32,,24112000000012345678,100.00,20261201,,1234")
        self.assertTrue(pp._apply_qr_to_record(rec_d, qr_d))
        self.assertEqual(rec_d.invoice_type, InvoiceType.DIGITAL)
        self.assertEqual(rec_d.total_amount, "100.00")

        rec_n = InvoiceRecord(file_path="/tmp/s2.jpg", file_name="s2.jpg")
        qr_n = pp._parse_qr_fields("01,10,011002300111,87654321,200.00,20261115,12345678901234567890,ABCD")
        self.assertTrue(pp._apply_qr_to_record(rec_n, qr_n))
        self.assertEqual(rec_n.invoice_type, InvoiceType.VAT_NORMAL)
        self.assertEqual(rec_n.check_code_last6, "567890")

        # 2. 无二维码图片扫描件通过视觉大模型兜底识别
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "scanned_no_qr.png"
            blank = np.full((200, 320, 3), 255, dtype=np.uint8)
            cv2.imwrite(str(img_path), blank)

            fake_httpx = MagicMock()
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {
                "choices": [{
                    "message": {
                        "content": '{"invoice_type":"digital","invoice_code":"","invoice_number":"26112000000184729103","issue_date":"20261215","total_amount":"48.50","amount_without_tax":"45.75","check_code":"","seller_name":"滴滴出行科技有限公司"}'
                    }
                }]
            }
            fake_httpx.post.return_value = fake_resp
            cfg = {"captcha": {"vision_api": {"provider": "openai_compatible", "base_url": "https://api.deepseek.com", "api_key": "sk-test", "model": "deepseek-flash"}}}

            with patch.object(pp, "httpx", fake_httpx):
                rec = pp.parse_invoice_pdf(img_path, config=cfg)
                self.assertEqual(rec.invoice_type, InvoiceType.DIGITAL)
                self.assertEqual(rec.status, VerifyStatus.PENDING)
                self.assertEqual(rec.invoice_number, "26112000000184729103")
                self.assertEqual(rec.total_amount, "48.50")
                self.assertEqual(rec.extra.get("scanned_source"), "vision_api")


    def test_aviation_and_railway_einvoices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            p_air = tmp_dir / "aviation_itinerary.pdf"
            _create_text_pdf(
                p_air,
                [
                    "电子发票（航空运输电子客票行程单）",
                    "开票状态: 正常",
                    "发票号码: 26448784110011933544",
                    "自: CAN 广州 至: PKX 北京 2026年12月10日 14:00",
                    "票价 CNY 697.25 燃油附加费 CNY 128.44 增值税税额 CNY 74.31 民航发展基金 CNY 50.00",
                    "合计 CNY 950.00",
                    "填开单位: 中国南方航空股份有限公司 填开日期: 2026年12月14日",
                    "购买方名称: 中资检验认证有限公司",
                ],
            )
            rec = parse_invoice_pdf(p_air)
            self.assertEqual(rec.invoice_type, InvoiceType.DIGITAL)
            self.assertEqual(rec.invoice_number, "26448784110011933544")
            self.assertEqual(rec.issue_date, "20261214")
            self.assertEqual(rec.total_amount, "950.00")
            self.assertEqual(rec.seller_name, "中国南方航空股份有限公司")
            self.assertEqual(rec.status, VerifyStatus.PENDING)


    def test_ofd_xml_platform_import_scan(self) -> None:
        from core.pdf_parser import scan_invoice_folder

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "sample.ofd").write_bytes(b"fake-ofd-content")
            (d / "sample.xml").write_text("<invoice/>", encoding="utf-8")
            recs = scan_invoice_folder(d)
            self.assertEqual(len(recs), 2)
            for r in recs:
                self.assertEqual(r.status, VerifyStatus.PENDING)
                self.assertTrue(r.extra.get("import_only"))



    def test_digital_invoice_tax_inclusive_total_extraction(self) -> None:
        """复现并验证：数电票含税 964.00（不含税 909.43 + 税额 54.57）在跨行/缺小写标签时绝不误抓 909.43。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # 场景 A：PDF 文本层中“（小写）”与“¥964.00”被大写金额隔开（最常见排版错位）
            p1 = tmp_dir / "split_total.pdf"
            _create_text_pdf(
                p1,
                [
                    "电子发票（普通发票）",
                    "发票号码：26317000004555431565",
                    "开票日期：2026年12月14日",
                    "合 计 ¥ 909.43 ¥ 54.57",
                    "价税合计（大写）",
                    "（小写）",
                    "玖佰陆拾肆圆整",
                    "¥964.00",
                ],
            )
            r1 = parse_invoice_pdf(p1)
            self.assertEqual(r1.invoice_type, InvoiceType.DIGITAL)
            self.assertEqual(r1.amount_without_tax, "909.43")
            self.assertEqual(r1.total_amount, "964.00")
            self.assertEqual(r1.get_verify_amount_or_code(), "964.00")

            # 场景 B：PDF 文本层完全丢失“¥964.00”小写，仅保留“合 计”行与“价税合计（大写）”
            p2 = tmp_dir / "uppercase_and_sum.pdf"
            _create_text_pdf(
                p2,
                [
                    "电子发票（普通发票）",
                    "发票号码：26317000004555431565",
                    "开票日期：2026年12月14日",
                    "合 计 ¥ 909.43 ¥ 54.57",
                    "价税合计（大写） 玖佰陆拾肆圆整",
                ],
            )
            r2 = parse_invoice_pdf(p2)
            self.assertEqual(r2.total_amount, "964.00")

            # 场景 C：仅保留“合 计”行的不含税金额 + 税额（自动相加得到含税总额）
            p3 = tmp_dir / "net_plus_tax_only.pdf"
            _create_text_pdf(
                p3,
                [
                    "电子发票（普通发票）",
                    "发票号码：26317000004555431565",
                    "开票日期：2026年12月14日",
                    "合 计 ¥ 909.43 ¥ 54.57",
                ],
            )
            r3 = parse_invoice_pdf(p3)
            self.assertEqual(r3.total_amount, "964.00")



    def test_vision_api_preset_and_custom_resolver(self) -> None:
        from core.config_manager import (
            DEEPSEEK_BASE_URL,
            DEEPSEEK_MODEL,
            DEEPSEEK_PROVIDER,
            resolve_vision_api_credentials,
        )

        # 1. 默认（DeepSeek Flash 预设）：固定官方地址与模型，仅取用户自己的 API Key，不内置任何密钥
        cfg_default = {"captcha": {"vision_api": {}}}
        self.assertEqual(
            resolve_vision_api_credentials(cfg_default),
            (DEEPSEEK_PROVIDER, DEEPSEEK_BASE_URL, "", DEEPSEEK_MODEL),
        )

        cfg_preset = {
            "captcha": {
                "vision_api": {
                    "preset": "deepseek_flash",
                    "base_url": "https://should-be-ignored.example",
                    "model": "other-model",
                    "api_key": "sk-user-deepseek-key",
                }
            }
        }
        self.assertEqual(
            resolve_vision_api_credentials(cfg_preset),
            (DEEPSEEK_PROVIDER, DEEPSEEK_BASE_URL, "sk-user-deepseek-key", DEEPSEEK_MODEL),
        )

        # 2. 自定义 API：使用自定义协议、地址、模型与 Key
        cfg_custom = {
            "captcha": {
                "vision_api": {
                    "preset": "custom",
                    "provider": "gemini",
                    "base_url": "https://generativelanguage.googleapis.com",
                    "model": "gemini-3.8-flash",
                    "custom_api_key": "AIza-custom-key",
                }
            }
        }
        self.assertEqual(
            resolve_vision_api_credentials(cfg_custom),
            ("gemini", "https://generativelanguage.googleapis.com", "AIza-custom-key", "gemini-3.8-flash"),
        )

        # 3. 兼容旧版配置：key_source=custom 且 Key 存在 api_key 字段
        cfg_legacy_custom = {
            "captcha": {
                "vision_api": {
                    "key_source": "custom",
                    "provider": "openai_compatible",
                    "base_url": "https://api.deepseek.com",
                    "api_key": "sk-legacy-custom",
                    "model": "deepseek-flash",
                }
            }
        }
        self.assertEqual(
            resolve_vision_api_credentials(cfg_legacy_custom),
            ("openai_compatible", "https://api.deepseek.com", "sk-legacy-custom", "deepseek-flash"),
        )

        # 4. 验证 Gemini 请求把 key 放在 x-goog-api-key 请求头（绝不出现在 URL 中），且 404 时自动降级模型
        from unittest.mock import MagicMock, patch
        import core.captcha_solver as cs

        sample_key = "AIzaSyTestDummyGeminiKey1234567890"
        fake_httpx = MagicMock()
        r404 = MagicMock(status_code=404)
        r200 = MagicMock(status_code=200)
        r200.json.return_value = {"candidates": [{"content": {"parts": [{"text": "AB12"}]}}]}
        fake_httpx.post.side_effect = [r404, r200]

        solver = cs.VisionAPISolver("gemini", "https://generativelanguage.googleapis.com", sample_key, "gemini-2.5-flash")
        with patch.object(cs, "httpx", fake_httpx):
            code = solver.solve(b"fake-img", "请输入全部文字")
            self.assertEqual(code, "AB12")
            self.assertEqual(solver.model, "gemini-3.8-flash")
            called_url = fake_httpx.post.call_args_list[0].args[0]
            called_headers = fake_httpx.post.call_args_list[0].kwargs["headers"]
            self.assertNotIn(sample_key, called_url)
            self.assertEqual(called_headers.get("x-goog-api-key"), sample_key)

        # 5. 内置密钥模块与口令相关文件已彻底移除
        with self.assertRaises(ImportError):
            import core.builtin_key  # noqa: F401



    def test_recursive_scan_and_busy_keywords(self) -> None:
        from core.browser_worker import match_web_busy_keyword
        from core.pdf_parser import scan_invoice_folder

        # 1. 网页繁忙关键词统一检测
        self.assertEqual(match_web_busy_keyword("访问过于频繁，请稍后再试"), "访问过于频繁")
        self.assertEqual(match_web_busy_keyword("系统繁忙"), "系统繁忙")
        self.assertEqual(match_web_busy_keyword("请稍后再试"), "请稍后再试")
        self.assertEqual(match_web_busy_keyword("当前查验人数较多，请稍后"), "当前查验人数较多")
        self.assertEqual(match_web_busy_keyword("502 Bad Gateway"), "502")
        self.assertEqual(match_web_busy_keyword("503 Service Unavailable"), "503")
        self.assertEqual(match_web_busy_keyword("504 Gateway Time-out"), "504")
        # 正常发票文本中的 502 金额/号码不应误判
        self.assertEqual(match_web_busy_keyword("发票号码 1234502 金额 502.00 查验一致"), "")

        # 2. 递归扫描多级子文件夹，记录相对来源文件夹，并跳过 查验输出 / 已归档_* 目录
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "发票根目录"
            sub = root / "北京出差" / "打车"
            sub.mkdir(parents=True)
            (root / "root_invoice.ofd").write_bytes(b"ofd")
            (sub / "trip_invoice.xml").write_text("<xml/>", encoding="utf-8")
            out = root / "查验输出"
            archived_junk = out / "已归档_日期-金额"
            archived_junk.mkdir(parents=True)
            (out / "old_result.ofd").write_bytes(b"should-not-scan")
            (archived_junk / "archived.ofd").write_bytes(b"should-not-scan")
            (out / "result_查验结果.ofd").write_bytes(b"should-not-scan")

            recs = scan_invoice_folder(root, exclude_dir=out)
            self.assertEqual(len(recs), 2)
            by_name = {r.file_name: r for r in recs}
            self.assertEqual(by_name["root_invoice.ofd"].source_folder_display, "根目录")
            self.assertEqual(by_name["trip_invoice.xml"].source_folder_display, "北京出差/打车")
            self.assertEqual(by_name["trip_invoice.xml"].source_folder, "北京出差/打车")

    def test_archive_rename_and_summary_excel(self) -> None:
        from core.archive_manager import ARCHIVE_ROOT_NAME, archive_verified_invoices

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "invoices"
            sub = root / "北京出差" / "打车"
            sub.mkdir(parents=True)
            out = root / "查验输出"
            res_dir = out / "查验结果PDF"
            (res_dir / "北京出差" / "打车").mkdir(parents=True)

            src1 = root / "a.pdf"
            src1.write_bytes(b"pdf-a")
            res1 = res_dir / "a_查验结果.pdf"
            res1.write_bytes(b"res-a")

            src2 = sub / "b.pdf"
            src2.write_bytes(b"pdf-b")
            res2 = res_dir / "北京出差" / "打车" / "b_查验结果.pdf"
            res2.write_bytes(b"res-b")

            src3 = root / "c.pdf"
            src3.write_bytes(b"pdf-c")
            res3 = res_dir / "c_查验结果.pdf"
            res3.write_bytes(b"res-c")

            src4 = root / "待核对原件.pdf"
            src4.write_bytes(b"pdf-d")
            res4 = res_dir / "待核对结果.pdf"
            res4.write_bytes(b"res-d")

            rec1 = InvoiceRecord(
                file_path=str(src1), file_name=src1.name, file_hash="h1",
                invoice_type=InvoiceType.DIGITAL, invoice_number="24112000000012345678",
                issue_date="20261220", total_amount="128.50", verify_method="平台导入", elapsed_sec=8.4,
                status=VerifyStatus.SUCCESS_MATCH, result_pdf_name="查验结果PDF/a_查验结果.pdf", message="查验一致",
            )
            rec2 = InvoiceRecord(
                file_path=str(src2), file_name=src2.name, file_hash="h2",
                invoice_type=InvoiceType.DIGITAL, invoice_number="24112000000012345679",
                issue_date="20261221", total_amount="45.0", verify_method="表单输入", elapsed_sec=12.6,
                status=VerifyStatus.SUCCESS_MATCH,
                result_pdf_name="查验结果PDF/北京出差/打车/b_查验结果.pdf", message="查验一致",
                extra={"source_folder": "北京出差/打车"},
            )
            rec3 = InvoiceRecord(
                file_path=str(src3), file_name=src3.name, file_hash="h3",
                invoice_type=InvoiceType.DIGITAL, invoice_number="24112000000012345680",
                issue_date="20261220", total_amount="128.5", verify_method="平台导入", elapsed_sec=5.0,
                status=VerifyStatus.SUCCESS_MATCH, result_pdf_name="查验结果PDF/c_查验结果.pdf", message="查验一致",
            )
            rec4 = InvoiceRecord(
                file_path=str(src4), file_name=src4.name, file_hash="h4",
                invoice_type=InvoiceType.DIGITAL, invoice_number="",
                issue_date="", total_amount="",
                status=VerifyStatus.SKIPPED_SCANNED, result_pdf_name="查验结果PDF/待核对结果.pdf", message="扫描件跳过",
            )
            recs = [rec1, rec2, rec3, rec4]

            logs: list[str] = []
            archive_root = archive_verified_invoices(recs, out, log_cb=logs.append)
            self.assertEqual(archive_root, out / ARCHIVE_ROOT_NAME)
            # 原发票保持不动
            self.assertTrue(src1.is_file() and src1.read_bytes() == b"pdf-a")
            self.assertEqual((archive_root / "20261220-128.50.pdf").read_bytes(), b"pdf-a")
            self.assertEqual((archive_root / "20261220-128.50_查验.pdf").read_bytes(), b"res-a")
            # 子目录结构镜像
            self.assertTrue((archive_root / "北京出差" / "打车" / "20261221-45.00.pdf").is_file())
            self.assertTrue((archive_root / "北京出差" / "打车" / "20261221-45.00_查验.pdf").is_file())
            # 同日期金额重名成对追加 _2
            self.assertEqual((archive_root / "20261220-128.50_2.pdf").read_bytes(), b"pdf-c")
            self.assertEqual((archive_root / "20261220-128.50_2_查验.pdf").read_bytes(), b"res-c")
            # 缺少日期/金额：保留原名 + _待核对，并写入备注
            self.assertTrue((archive_root / "待核对原件_待核对.pdf").is_file())
            self.assertTrue((archive_root / "待核对结果_待核对.pdf").is_file())
            self.assertIn("_待核对", rec4.message)
            self.assertEqual(rec1.archive_original_name, "20261220-128.50.pdf")
            self.assertTrue(any("已归档 4 张" in m for m in logs))

            # 归档后顶层只剩归档目录：外层/暂存目录中不再残留任何 *_查验结果.pdf
            self.assertEqual([p.name for p in out.iterdir()], [ARCHIVE_ROOT_NAME])
            self.assertFalse(res1.exists() or res2.exists() or res3.exists() or res4.exists())
            self.assertEqual(rec1.result_pdf_name, "已归档_日期-金额/20261220-128.50_查验.pdf")
            self.assertEqual(rec2.result_pdf_name, "已归档_日期-金额/北京出差/打车/20261221-45.00_查验.pdf")

            # 总 Excel：固定单份台账，顶层只 1 份；明细新增两列 + 填入方式/耗时(秒)
            excel = export_to_excel(recs, out)
            self.assertEqual(excel.name, "查验汇总台账.xlsx")
            self.assertEqual(len(list(out.glob("查验汇总台账*.xlsx"))), 1)
            wb = load_workbook(excel)
            self.assertEqual(wb.sheetnames, ["发票查验汇总", "按文件夹汇总"])
            ws = wb["发票查验汇总"]
            headers = [ws.cell(row=1, column=c).value for c in range(1, 18)]
            self.assertEqual(headers[13:17], ["来源文件夹", "归档新文件名", "填入方式", "耗时(秒)"])
            self.assertEqual(ws.cell(row=2, column=14).value, "根目录")
            self.assertEqual(ws.cell(row=2, column=15).value, "20261220-128.50.pdf")
            self.assertEqual(ws.cell(row=2, column=16).value, "导入")
            self.assertEqual(ws.cell(row=2, column=17).value, 8.4)
            self.assertEqual(ws.cell(row=3, column=14).value, "北京出差/打车")
            self.assertEqual(ws.cell(row=3, column=15).value, "20261221-45.00.pdf")
            self.assertEqual(ws.cell(row=3, column=16).value, "填写")
            self.assertEqual(ws.cell(row=3, column=17).value, 12.6)
            self.assertEqual(ws.cell(row=4, column=15).value, "20261220-128.50_2.pdf")
            self.assertEqual(ws.cell(row=5, column=15).value, "待核对原件_待核对.pdf")
            self.assertEqual(ws.cell(row=5, column=16).value, "-")

            ws2 = wb["按文件夹汇总"]
            summary = {
                ws2.cell(row=r, column=1).value: [ws2.cell(row=r, column=c).value for c in range(2, 7)]
                for r in range(2, ws2.max_row + 1)
            }
            self.assertEqual(summary["根目录"][0], 3)
            self.assertEqual(summary["根目录"][1], 2)  # 成功
            self.assertEqual(summary["根目录"][2], 0)  # 失败
            self.assertEqual(summary["根目录"][3], 1)  # 跳过
            self.assertAlmostEqual(summary["根目录"][4], 257.0, places=2)
            self.assertEqual(summary["北京出差/打车"][0], 1)
            self.assertEqual(summary["北京出差/打车"][1], 1)
            self.assertAlmostEqual(summary["北京出差/打车"][4], 45.0, places=2)
            self.assertEqual(summary["合计"][0], 4)
            self.assertAlmostEqual(summary["合计"][4], 302.0, places=2)

            # 已归档记录再次收尾自动跳过，不重复复制、不生成 _3
            archive_verified_invoices([rec1], out)
            self.assertFalse((archive_root / "20261220-128.50_3.pdf").exists())
            self.assertEqual((archive_root / "20261220-128.50.pdf").read_bytes(), b"pdf-a")

    def test_worker_output_hierarchy_timing_and_format_helpers(self) -> None:
        from PySide6.QtCore import QCoreApplication
        from core.archive_manager import (
            ARCHIVE_ROOT_NAME,
            RESULT_PDF_DIR_NAME,
            STAGING_RESULTS_DIR_NAME,
        )
        from core.browser_worker import VerifyWorker
        from core.models import format_elapsed_short, format_total_time

        _app = QCoreApplication.instance() or QCoreApplication([])

        # 1. 时间与填入方式格式化
        self.assertEqual(format_total_time(0), "00:00")
        self.assertEqual(format_total_time(86), "01:26")
        self.assertEqual(format_total_time(3661), "01:01:01")
        self.assertEqual(format_elapsed_short(8.4), "8.4s")
        self.assertEqual(format_elapsed_short(0), "-")
        r_method = InvoiceRecord(file_path="x", file_name="x.pdf", verify_method="平台导入")
        self.assertEqual(r_method.fill_method_label, "导入")
        r_method.verify_method = "表单输入"
        self.assertEqual(r_method.fill_method_label, "填写")

        # 2. 未勾选归档：结果保留在 查验结果PDF/<相对路径>/，顶层仅 state.json、台账与子文件夹
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "查验输出"
            res_sub = out / RESULT_PDF_DIR_NAME / "北京出差" / "打车"
            res_sub.mkdir(parents=True)
            res_a = res_sub / "a_查验结果.pdf"
            res_a.write_bytes(b"res-a")
            res_b = out / RESULT_PDF_DIR_NAME / "b_查验结果.pdf"
            res_b.write_bytes(b"res-b")
            rec_a = InvoiceRecord(
                file_path="a.pdf", file_name="a.pdf", file_hash="ha",
                invoice_type=InvoiceType.DIGITAL, invoice_number="24112000000012345678",
                issue_date="20261220", total_amount="128.50", verify_method="平台导入",
                elapsed_sec=8.4, status=VerifyStatus.SUCCESS_MATCH,
                result_pdf_name="查验结果PDF/北京出差/打车/a_查验结果.pdf",
                message="查验一致", extra={"source_folder": "北京出差/打车"},
            )
            rec_b = InvoiceRecord(
                file_path="b.pdf", file_name="b.pdf", file_hash="hb",
                invoice_type=InvoiceType.DIGITAL, invoice_number="24112000000012345679",
                issue_date="20261221", total_amount="10.00", verify_method="表单输入",
                elapsed_sec=3.6, status=VerifyStatus.SUCCESS_MATCH,
                result_pdf_name="查验结果PDF/b_查验结果.pdf", message="查验一致",
                extra={"archived": True, "archive_original_name": "old.pdf"},
            )
            worker = VerifyWorker([rec_a, rec_b], out, {}, archive_enabled=False)
            logs, finished = [], []
            worker.log_message.connect(logs.append)
            worker.finished_all.connect(finished.append)
            worker._finalize_and_emit()
            self.assertEqual(
                sorted(p.name for p in out.iterdir()),
                sorted(["state.json", "查验汇总台账.xlsx", RESULT_PDF_DIR_NAME]),
            )
            self.assertTrue(res_a.is_file() and res_b.is_file())
            self.assertNotIn("archived", rec_b.extra)
            self.assertNotIn("archive_original_name", rec_b.extra)
            self.assertTrue(any("总用时: 00:12" in m for m in logs), logs)
            self.assertTrue(Path(finished[0]).is_file())

        # 3. 勾选归档：暂存结果归档改名后删除暂存目录，顶层仅 state.json、台账与 已归档_日期-金额
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "查验输出"
            staging = out / STAGING_RESULTS_DIR_NAME / "北京出差"
            staging.mkdir(parents=True)
            raw_res = staging / "a_查验结果.pdf"
            raw_res.write_bytes(b"raw-res")
            src = Path(tmp) / "a.pdf"
            src.write_bytes(b"orig-a")
            rec = InvoiceRecord(
                file_path=str(src), file_name="a.pdf", file_hash="hc",
                invoice_type=InvoiceType.DIGITAL, invoice_number="24112000000012345678",
                issue_date="20261220", total_amount="88.8", verify_method="平台导入",
                elapsed_sec=10.0, status=VerifyStatus.SUCCESS_MATCH,
                result_pdf_name="查验结果暂存/北京出差/a_查验结果.pdf",
                message="查验一致", extra={"source_folder": "北京出差"},
            )
            worker = VerifyWorker([rec], out, {}, archive_enabled=True)
            logs, finished = [], []
            worker.log_message.connect(logs.append)
            worker.finished_all.connect(finished.append)
            worker._finalize_and_emit()
            self.assertEqual(
                sorted(p.name for p in out.iterdir()),
                sorted(["state.json", "查验汇总台账.xlsx", ARCHIVE_ROOT_NAME]),
            )
            self.assertFalse((out / STAGING_RESULTS_DIR_NAME).exists())
            self.assertFalse(raw_res.exists())
            arch = out / ARCHIVE_ROOT_NAME / "北京出差"
            self.assertEqual((arch / "20261220-88.80.pdf").read_bytes(), b"orig-a")
            self.assertEqual((arch / "20261220-88.80_查验.pdf").read_bytes(), b"raw-res")
            self.assertEqual(rec.result_pdf_name, "已归档_日期-金额/北京出差/20261220-88.80_查验.pdf")
            self.assertTrue(any("总用时: 00:10" in m for m in logs), logs)
            from openpyxl import load_workbook
            wb = load_workbook(Path(finished[0]))
            ws = wb["发票查验汇总"]
            self.assertEqual(ws.cell(row=2, column=12).value, "已归档_日期-金额/北京出差/20261220-88.80_查验.pdf")
            self.assertEqual(ws.cell(row=2, column=15).value, "20261220-88.80.pdf")
            self.assertEqual(ws.cell(row=2, column=16).value, "导入")
            self.assertEqual(ws.cell(row=2, column=17).value, 10.0)
            import json
            state = json.loads((out / "state.json").read_text(encoding="utf-8"))
            saved = next(iter(state.values()))
            self.assertEqual(saved["result_pdf_name"], "已归档_日期-金额/北京出差/20261220-88.80_查验.pdf")
            self.assertEqual(saved["elapsed_sec"], 10.0)

    def test_http_fallback_when_select_missing(self) -> None:
        from unittest.mock import MagicMock, patch
        import core.captcha_solver as cs

        fake_httpx = MagicMock()
        fake_httpx.post.side_effect = ModuleNotFoundError("No module named 'select'")

        fake_resp = MagicMock()
        fake_resp.status = 200
        fake_resp.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = fake_resp
        fake_cm.__exit__.return_value = False

        with patch.object(cs, "httpx", fake_httpx), patch.object(cs.urllib.request, "urlopen", return_value=fake_cm):
            ok, ms, msg = cs.test_vision_api_connection(
                "openai_compatible", "https://api.deepseek.com", "sk-test", "deepseek-flash"
            )
            self.assertTrue(ok)
            self.assertIn("连通成功", msg)


    def test_captcha_trainer_sample_save_and_custom_onnx_loader(self) -> None:
        import csv
        import sys
        from unittest.mock import MagicMock, patch
        import core.captcha_solver as cs
        from core.captcha_dataset import save_captcha_sample

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 1. 验证样本保存目录结构与 labels.csv 命中统计
            out_dir = tmp_dir / "captcha_samples"
            proc_p, raw_p = save_captcha_sample(
                output_dir=out_dir,
                raw_bytes=b"raw-png-1",
                processed_bytes=b"proc-png-1",
                label="Ab3K",
                prompt_text="请输入验证码文字",
                local_pred="ab3k",
                llm_pred="Ab3K",
            )
            self.assertTrue(proc_p.is_file())
            self.assertTrue(raw_p.is_file())
            self.assertTrue(proc_p.name.startswith("Ab3K_"))

            save_captcha_sample(
                output_dir=out_dir,
                raw_bytes=b"raw-png-2",
                processed_bytes=b"proc-png-2",
                label="Z9P2",
                prompt_text="请输入蓝色文字",
                local_pred="29P2",
                llm_pred="Z9P2",
            )
            rows = list(csv.DictReader((out_dir / "labels.csv").open("r", encoding="utf-8-sig")))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["local_match"], "1")
            self.assertEqual(rows[1]["local_match"], "0")

            # 2. 验证 LocalColorOCRSolver 自动检测并优先加载 models/chinatax_ocr.onnx
            models_dir = tmp_dir / "models"
            models_dir.mkdir()
            solver = cs.LocalColorOCRSolver(model_dir=models_dir)
            self.assertFalse(solver.using_custom_model)

            (models_dir / "chinatax_ocr.onnx").write_bytes(b"fake-onnx")
            (models_dir / "charsets.json").write_text(
                '{"charset": [" ", "Y", "F", "B", "R"], "image": [-1, 64], "word": false, "channel": 1}',
                encoding="utf-8",
            )
            self.assertTrue(solver.using_custom_model)

            # 模拟 dddd_trainer 导出的 2D int64 输出：(1, seq)，验证归一化与 CTC 解码
            fake_out_meta = MagicMock()
            fake_out_meta.type = "tensor(int64)"
            fake_in_meta = MagicMock()
            fake_in_meta.name = "input1"
            fake_sess = MagicMock()
            fake_sess.get_inputs.return_value = [fake_in_meta]
            fake_sess.get_outputs.return_value = [fake_out_meta]
            fake_sess.run.return_value = [np.array([[0, 1, 1, 0, 2, 3, 3, 4, 0]], dtype=np.int64)]
            fake_ort = MagicMock()
            fake_ort.InferenceSession.return_value = fake_sess

            img = np.full((40, 100, 3), 255, dtype=np.uint8)
            ok, buf = cv2.imencode(".png", img)
            self.assertTrue(ok)

            with patch.dict(sys.modules, {"onnxruntime": fake_ort}):
                res = solver.solve(buf.tobytes(), "请输入验证码文字")
                self.assertEqual(res, "YFBR")
                fake_ort.InferenceSession.assert_called_once_with(
                    b"fake-onnx",
                    providers=["CPUExecutionProvider"],
                )
                # 确认传入了 (x - 0.456) / 0.224 归一化后的全白图像像素值
                fed = fake_sess.run.call_args.args[1]["input1"]
                self.assertEqual(fed.shape[2], 64)
                self.assertAlmostEqual(float(fed.mean()), (1.0 - 0.456) / 0.224, places=4)

            # 也兼容 3D logits 输出 (T, 1, C) 且不做 dddd_trainer 归一化
            solver_3d = cs.LocalColorOCRSolver(model_dir=models_dir)
            fake_out_meta_3d = MagicMock()
            fake_out_meta_3d.type = "tensor(float)"
            logits = np.full((5, 1, 5), -5.0, dtype=np.float32)
            for t, cls_id in enumerate([1, 1, 0, 4, 2]):
                logits[t, 0, cls_id] = 5.0
            fake_sess_3d = MagicMock()
            fake_sess_3d.get_inputs.return_value = [fake_in_meta]
            fake_sess_3d.get_outputs.return_value = [fake_out_meta_3d]
            fake_sess_3d.run.return_value = [logits]
            fake_ort_3d = MagicMock()
            fake_ort_3d.InferenceSession.return_value = fake_sess_3d
            with patch.dict(sys.modules, {"onnxruntime": fake_ort_3d}):
                self.assertEqual(solver_3d.solve(buf.tobytes(), "请输入验证码文字"), "YRF")
                fed_3d = fake_sess_3d.run.call_args.args[1]["input1"]
                self.assertAlmostEqual(float(fed_3d.mean()), 1.0, places=4)

            # 3. 验证训练工具仅保留 DeepSeek Flash 与 Gemini 3.8 Flash 预设且独立于内置模型
            from core.captcha_dataset import TRAINER_LLM_PRESETS, get_trainer_llm_config

            self.assertEqual(set(TRAINER_LLM_PRESETS.keys()), {"deepseek_flash", "gemini_3_8_flash"})
            self.assertEqual(TRAINER_LLM_PRESETS["deepseek_flash"]["model"], "deepseek-flash")
            self.assertEqual(TRAINER_LLM_PRESETS["gemini_3_8_flash"]["model"], "gemini-3.8-flash")
            self.assertEqual(TRAINER_LLM_PRESETS["gemini_3_8_flash"]["provider"], "gemini")

            cfg_default = get_trainer_llm_config({"captcha": {"vision_api": {}}})
            self.assertEqual(cfg_default["model"], "deepseek-flash")
            self.assertEqual(cfg_default["api_key"], "")

    def test_mixed_encoding_csv_repair_and_pending_lifecycle(self) -> None:
        import csv
        from core.captcha_dataset import (
            count_pending_samples,
            ensure_utf8_sig_csv,
            load_pending_samples,
            pending_image_paths,
            promote_pending_sample,
            save_pending_sample,
            update_pending_vote,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "captcha_samples"
            out_dir.mkdir()

            # 1. 构造历史混合编码 CSV（GB18030 + UTF-8 无 BOM），验证无损修复为 utf-8-sig
            csv_path = out_dir / "labels.csv"
            gb_part = "filename,label,prompt,local_pred,llm_pred,local_match,saved_at\r\n" \
                      "A_1.png,A,请输入验证码图片中蓝色文字,a,Qwen[原]:A,1,2026/12/19 14:55\r\n"
            u8_part = "B_2.png,B,请输入验证码图片中红色文字,b,GLM[滤]:B,1,2026-12-19 14:56:00\r\n"
            csv_path.write_bytes(gb_part.encode("gb18030") + u8_part.encode("utf-8"))

            repaired = ensure_utf8_sig_csv(csv_path)
            self.assertTrue(repaired)
            self.assertTrue((out_dir / "labels.csv.bak").is_file())
            self.assertTrue(csv_path.read_bytes().startswith(b"\xef\xbb\xbf"))
            with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["prompt"], "请输入验证码图片中蓝色文字")
            self.assertEqual(rows[1]["prompt"], "请输入验证码图片中红色文字")
            # 二次调用应直接跳过无需重写
            self.assertFalse(ensure_utf8_sig_csv(csv_path))

            # 2. 验证 pending 保存 -> 更新票数 -> 转正入正式库并清理 pending
            proc_p, raw_p, fname = save_pending_sample(
                output_dir=out_dir,
                raw_bytes=b"raw-pend-1",
                processed_bytes=b"proc-pend-1",
                prompt_text="请输入验证码图片中黄色文字",
                local_pred="wtc9",
                llm_pred="M1:WT | M2:W9",
                reason="最高票 1 < 要求 2",
            )
            self.assertTrue(proc_p.is_file())
            self.assertTrue(raw_p.is_file())
            self.assertEqual(count_pending_samples(out_dir), 1)

            update_pending_vote(out_dir, fname, llm_pred="M1:WT | M2:W9 | M3:88", reason="重投未过")
            loaded = load_pending_samples(out_dir)
            self.assertEqual(len(loaded), 1)
            self.assertIn("M3:88", loaded[0]["llm_pred"])
            self.assertEqual(loaded[0]["reason"], "重投未过")

            saved_proc, saved_raw = promote_pending_sample(out_dir, fname, "wtc9", llm_pred="人工复核")
            self.assertTrue(saved_proc.is_file())
            self.assertTrue(saved_raw.is_file())
            self.assertTrue(saved_proc.name.startswith("WTC9_"))
            self.assertEqual(count_pending_samples(out_dir), 0)
            p_proc, p_raw = pending_image_paths(out_dir, fname)
            self.assertFalse(p_proc.exists())
            self.assertFalse(p_raw.exists())

            with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                final_rows = list(csv.DictReader(f))
            self.assertEqual(len(final_rows), 3)
            self.assertEqual(final_rows[-1]["label"], "WTC9")
            self.assertEqual(final_rows[-1]["local_match"], "1")
            self.assertEqual(final_rows[-1]["llm_pred"], "人工复核")

    def test_cascade_voter_equivalence_and_keepalive_client(self) -> None:
        import itertools
        import queue
        import threading
        import types
        from unittest.mock import MagicMock, patch
        import core.captcha_solver as cs
        import captcha_trainer_tool as ctt

        class _StubSolver:
            def __init__(self, model: str, resp: str, raise_err: bool = False) -> None:
                self.model = model
                self.resp = resp
                self.raise_err = raise_err
                self.calls = 0
                self.closed = False

            def solve_timed(self, image_bytes: bytes, prompt_text: str = ""):
                self.calls += 1
                if self.raise_err:
                    raise RuntimeError("boom")
                return self.resp, 50

            def close(self) -> None:
                self.closed = True

        # 1. 穷举验证级联投票与全并发投票在 (3,2)、(4,2)、(3,3) 下胜负结果 100% 等价
        alphabet = ["AA", "BB", "CC", "", "ERR"]
        for n_models, min_votes in ((3, 2), (4, 2), (3, 3)):
            combos = itertools.product(alphabet, repeat=n_models) if n_models == 3 else (
                ("AA", "AA", "BB", "BB"),
                ("AA", "AA", "AA", "BB"),
                ("AA", "AA", "BB", "CC"),
                ("AA", "BB", "AA", "CC"),
                ("AA", "BB", "CC", "DD"),
                ("ERR", "AA", "AA", "AA"),
                ("AA", "AA", "", ""),
            )
            for combo in combos:
                s_cas = [
                    (f"M{i}", _StubSolver(f"m{i}", "" if v == "ERR" else v, raise_err=(v == "ERR")), False, 100 + i)
                    for i, v in enumerate(combo)
                ]
                s_full = [
                    (f"M{i}", _StubSolver(f"m{i}", "" if v == "ERR" else v, raise_err=(v == "ERR")), False, 100 + i)
                    for i, v in enumerate(combo)
                ]
                v_cas = ctt.PoolVoter(s_cas, min_votes=min_votes, cascade=True)
                v_full = ctt.PoolVoter(s_full, min_votes=min_votes, cascade=False)
                try:
                    disp_cas, w_cas, ok_cas, _, _, err_cas = v_cas.vote(b"r", b"p", "")
                    _, w_full, ok_full, _, _, err_full = v_full.vote(b"r", b"p", "")
                    self.assertEqual((ok_cas, w_cas), (ok_full, w_full), msg=f"n={n_models},min={min_votes},combo={combo}")
                    if all(x == "ERR" for x in combo):
                        self.assertTrue(err_cas)
                        self.assertTrue(err_full)
                    # 验证 (3,2) 前 2 个一致时确实跳过了第 3 个模型
                    if (n_models, min_votes) == (3, 2) and combo[0] == combo[1] and combo[0] not in ("", "ERR"):
                        self.assertEqual(s_cas[2][1].calls, 0)
                        self.assertIn("[略]", disp_cas)
                    # 验证 (4,2) 前 2 个一致时仍会补调第 3、4 个模型以严防 2-2 平票
                    if (n_models, min_votes) == (4, 2) and combo == ("AA", "AA", "BB", "BB"):
                        self.assertFalse(ok_cas)
                        self.assertEqual(s_cas[2][1].calls, 1)
                        self.assertEqual(s_cas[3][1].calls, 1)
                finally:
                    v_cas.close()
                    v_full.close()
            self.assertTrue(all(s[1].closed for s in s_cas))

        # 2. 验证 VisionAPISolver 在真实 httpx 模块下复用单个 Client 并正确 close()
        fake_mod = types.ModuleType("httpx")
        created_clients = []

        class _FakeClient:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.calls = 0
                self.closed = False
                created_clients.append(self)

            def post(self, url, headers=None, json=None, timeout=None):
                self.calls += 1
                resp = MagicMock(status_code=200)
                resp.json.return_value = {"choices": [{"message": {"content": "ZX9K"}}]}
                return resp

            def close(self) -> None:
                self.closed = True

        fake_mod.Client = _FakeClient
        fake_mod.Limits = lambda **kw: kw
        with patch.object(cs, "httpx", fake_mod):
            solver = cs.VisionAPISolver("openai_compatible", "https://example.com/v1", "sk-x", "m1")
            ans1, ms1 = solver.solve_timed(b"img1", "提示")
            ans2, ms2 = solver.solve_timed(b"img2", "提示")
            solver.close()
        self.assertEqual((ans1, ans2), ("ZX9K", "ZX9K"))
        self.assertGreaterEqual(ms1, 1)
        self.assertGreaterEqual(ms2, 1)
        self.assertEqual(len(created_clients), 1)
        self.assertEqual(created_clients[0].calls, 2)
        self.assertTrue(created_clients[0].closed)

        # 3. 验证异步消费者：连续 API 全失败自动暂停，且手动停止时队内剩余图无损转存 pending/
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            worker = ctt.CaptchaCollectorWorker(
                invoice_file="dummy.pdf",
                output_dir=out_dir,
                config={},
                target_count=10,
                label_mode="pool_auto",
            )
            fail_solvers = [
                ("M1", _StubSolver("m1", "", raise_err=True), False, 100),
                ("M2", _StubSolver("m2", "", raise_err=True), False, 110),
                ("M3", _StubSolver("m3", "", raise_err=True), False, 120),
            ]
            voter = ctt.PoolVoter(fail_solvers, min_votes=2, cascade=True)
            task_q: "queue.Queue" = queue.Queue()
            for i in range(6):
                worker._in_flight += 1
                task_q.put({
                    "raw_bytes": f"raw{i}".encode(),
                    "proc_bytes": f"proc{i}".encode(),
                    "prompt_text": "请输入蓝色文字",
                    "local_pred": "ab",
                    "hash": f"hash{i}",
                })
            task_q.put(None)
            t = threading.Thread(target=worker._consume_task_loop, args=(task_q, voter))
            t.start()
            t.join(timeout=5)
            voter.close()
            self.assertEqual(worker._in_flight, 0)
            self.assertEqual(worker._pending_count, 6)
            self.assertIn("连续 5 张", worker._api_paused_reason)

    def test_review_flags_lifecycle_and_prompt_routing(self) -> None:
        import csv
        import captcha_trainer_tool as ctt
        from core.captcha_dataset import (
            count_review_flags,
            delete_verified_sample,
            load_review_flags,
            save_captcha_sample,
            save_review_flags,
            update_verified_sample_label,
            verified_image_paths,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "captcha_samples"
            save_captcha_sample(out_dir, b"raw1", b"proc1", "6TU", "请输入验证码文字", local_pred="x6tu", llm_pred="M1:6TU | M2:6TU")
            save_captcha_sample(out_dir, b"raw2", b"proc2", "BAD", "请输入蓝色文字", local_pred="bad", llm_pred="M1:BAD")

            with (out_dir / "labels.csv").open("r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            fn1, fn2 = rows[0]["filename"], rows[1]["filename"]

            # 1. 写入非破坏性 review_flags.csv（不动 labels.csv）
            save_review_flags(
                out_dir,
                [
                    {
                        "filename": fn1,
                        "current_label": "6TU",
                        "suggested_label": "X6TU",
                        "severity": "HIGH",
                        "issue_type": "missing_char",
                        "reason": "漏掉首字符X",
                        "prompt": "请输入验证码文字",
                        "local_pred": "x6tu",
                        "llm_pred": "M1:6TU | M2:6TU",
                        "status": "open",
                    },
                    {
                        "filename": fn2,
                        "current_label": "BAD",
                        "suggested_label": "",
                        "severity": "HIGH",
                        "issue_type": "corrupt",
                        "reason": "无法辨认",
                        "prompt": "请输入蓝色文字",
                        "local_pred": "bad",
                        "llm_pred": "M1:BAD",
                        "status": "open",
                    },
                ],
            )
            self.assertEqual(count_review_flags(out_dir), 2)

            # 2. 更新标签 -> 自动备份 labels.csv、重命名 raw/processed、更新 local_match、移除 flag
            old_fn, new_fn = update_verified_sample_label(out_dir, fn1.lower(), "x6tu", note="人工疑点复核")
            self.assertEqual(old_fn, fn1)
            self.assertTrue(new_fn.startswith("X6TU_"))
            self.assertTrue((out_dir / "labels.csv.review_bak").is_file())
            p_proc, p_raw = verified_image_paths(out_dir, new_fn)
            self.assertIsNotNone(p_proc)
            self.assertIsNotNone(p_raw)
            self.assertEqual(count_review_flags(out_dir), 1)
            with (out_dir / "labels.csv").open("r", encoding="utf-8-sig", newline="") as f:
                updated_rows = list(csv.DictReader(f))
            self.assertEqual(updated_rows[0]["label"], "X6TU")
            self.assertEqual(updated_rows[0]["local_match"], "1")

            # 3. 删除废图 -> 从 labels.csv、raw/processed 与 review_flags.csv 中移除，并安全移入 _trash/verified/
            self.assertTrue(delete_verified_sample(out_dir, fn2))
            self.assertEqual(count_review_flags(out_dir), 0)
            self.assertEqual(load_review_flags(out_dir), [])
            p2_proc, p2_raw = verified_image_paths(out_dir, fn2)
            self.assertIsNone(p2_proc)
            self.assertIsNone(p2_raw)
            self.assertTrue((out_dir / "_trash" / "verified" / "processed" / fn2).is_file())
            self.assertTrue((out_dir / "_trash" / "verified" / "raw" / fn2).is_file())
            self.assertTrue((out_dir / "_trash" / "deleted_log.csv").is_file())
            with (out_dir / "labels.csv").open("r", encoding="utf-8-sig", newline="") as f:
                after_del = list(csv.DictReader(f))
            self.assertEqual(len(after_del), 1)

    def test_pending_flags_and_trash_lifecycle(self) -> None:
        import csv
        import captcha_trainer_tool as ctt
        from core.captcha_dataset import (
            count_pending_flags,
            count_pending_samples,
            delete_pending_sample,
            load_pending_flags,
            pending_image_paths,
            promote_pending_sample,
            save_pending_flags,
            save_pending_sample,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "captcha_samples"
            _, _, pfn1 = save_pending_sample(out_dir, b"praw1", b"pproc1", "请输入蓝色文字", local_pred="AB", llm_pred="Q:AB | G:AC")
            _, _, pfn2 = save_pending_sample(out_dir, b"praw2", b"pproc2", "请输入红色文字", local_pred="?", llm_pred="Q:XX | G:YY")
            save_pending_flags(
                out_dir,
                [
                    {
                        "filename": pfn1,
                        "tier": "suggested",
                        "suggested_label": "AB",
                        "severity": "LOW",
                        "issue_type": "local_llm_match",
                        "reason": "本地与视觉一致",
                        "prompt": "请输入蓝色文字",
                        "local_pred": "AB",
                        "llm_pred": "Q:AB | G:AC",
                        "status": "open",
                    },
                    {
                        "filename": pfn2,
                        "tier": "trash",
                        "suggested_label": "",
                        "severity": "HIGH",
                        "issue_type": "corrupt",
                        "reason": "废图",
                        "prompt": "请输入红色文字",
                        "local_pred": "?",
                        "llm_pred": "Q:XX | G:YY",
                        "status": "open",
                    },
                ],
            )
            self.assertEqual(count_pending_samples(out_dir), 2)
            self.assertEqual(count_pending_flags(out_dir), 2)

            # 1. 转正 pfn1 -> 自动清理 pending_flags 对应项
            promote_pending_sample(out_dir, pfn1, "ab")
            self.assertEqual(count_pending_samples(out_dir), 1)
            self.assertEqual(count_pending_flags(out_dir), 1)
            self.assertEqual(load_pending_flags(out_dir)[0]["filename"], pfn2)

            # 2. 删除 pfn2 -> 移入 _trash/pending/ 并记录 deleted_log.csv
            self.assertTrue(delete_pending_sample(out_dir, pfn2))
            self.assertEqual(count_pending_samples(out_dir), 0)
            self.assertEqual(count_pending_flags(out_dir), 0)
            pr, rw = pending_image_paths(out_dir, pfn2)
            self.assertFalse(pr.exists())
            self.assertFalse(rw.exists())
            self.assertTrue((out_dir / "_trash" / "pending" / "processed" / pfn2).is_file())
            self.assertTrue((out_dir / "_trash" / "pending" / "raw" / pfn2).is_file())
            with (out_dir / "_trash" / "deleted_log.csv").open("r", encoding="utf-8-sig", newline="") as f:
                logs = list(csv.DictReader(f))
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0]["pool"], "pending")
            self.assertEqual(logs[0]["filename"], pfn2)

        # 4. 验证智能路由：全部文字 / 黄色自动切原图，蓝 / 红保持过滤图
        seen = []

        class _CaptureSolver:
            model = "cap"

            def solve_timed(self, img_bytes: bytes, prompt_text: str = ""):
                seen.append((img_bytes, prompt_text))
                return "AB", 10

            def close(self) -> None:
                pass

        voter = ctt.PoolVoter([("GLM", _CaptureSolver(), True, 100)], min_votes=1, cascade=True)
        try:
            disp_all, _, _, _, _, _ = voter.vote(b"RAW", b"PROC", "请输入验证码文字")
            disp_yel, _, _, _, _, _ = voter.vote(b"RAW", b"PROC", "请输入验证码图片中黄色文字")
            disp_blu, _, _, _, _, _ = voter.vote(b"RAW", b"PROC", "请输入验证码图片中蓝色文字")
            disp_red, _, _, _, _, _ = voter.vote(b"RAW", b"PROC", "请输入验证码图片中红色文字")
        finally:
            voter.close()

        self.assertEqual(seen[0], (b"RAW", "请输入验证码文字"))
        self.assertEqual(seen[1], (b"RAW", "请输入验证码图片中黄色文字"))
        self.assertEqual(seen[2], (b"PROC", ""))
        self.assertEqual(seen[3], (b"PROC", ""))
        self.assertIn("[原]", disp_all)
        self.assertIn("[原]", disp_yel)
        self.assertIn("[滤]", disp_blu)
        self.assertIn("[滤]", disp_red)

    def test_rounded_corner_and_yellow_filter_regression(self) -> None:
        # 构造带亮白圆角/1px边框的深紫底图，验证滤波不再产生大面积黑角
        img = np.full((50, 121, 3), (140, 100, 150), dtype=np.uint8)
        img[0, :] = (235, 235, 235); img[-1, :] = (235, 235, 235)
        img[:, 0] = (235, 235, 235); img[:, -1] = (235, 235, 235)
        img[:5, :5] = (238, 238, 238); img[:5, -5:] = (238, 238, 238)
        img[-5:, :5] = (238, 238, 238); img[-5:, -5:] = (238, 238, 238)
        # 在正中画一条深色竖笔作为文字
        img[12:38, 55:60] = (30, 30, 30)
        ok, buf = cv2.imencode(".png", img)
        self.assertTrue(ok)
        out_b = filter_captcha_by_color(buf.tobytes(), None)
        out = cv2.imdecode(np.frombuffer(out_b, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        # 应当紧裁剪到中间文字区域，而不是保留整张 242x100 原框
        self.assertLess(out.shape[1], 100)

    def test_ocr_vault_and_frozen_isolation_and_config_sanitize(self) -> None:
        import os
        import sys
        import types
        from unittest.mock import patch
        import yaml
        from core import captcha_solver as cs
        from core.ocr_vault import (
            aes_gcm_decrypt,
            aes_gcm_encrypt,
            pack_vault_bytes,
            unpack_vault_bytes,
            zero_bytearray,
        )
        from scripts.pack_ocr_assets import sanitize_config_file

        # 1. 验证 Windows 原生 bcrypt.dll AES-256-GCM 往返与防篡改
        key = os.urandom(32)
        nonce = os.urandom(12)
        pt = b"invoice-onnx-payload-" * 512
        ct, tag = aes_gcm_encrypt(key, nonce, pt, aad=b"aad-v1")
        dec = aes_gcm_decrypt(key, nonce, ct, tag, aad=b"aad-v1")
        self.assertEqual(bytes(dec), pt)
        zero_bytearray(dec)
        self.assertEqual(dec, bytearray(len(pt)))

        with self.assertRaises(ValueError):
            aes_gcm_decrypt(key, nonce, bytes([ct[0] ^ 0xFF]) + ct[1:], tag, aad=b"aad-v1")
        with self.assertRaises(ValueError):
            aes_gcm_decrypt(key, nonce, ct, bytes([tag[0] ^ 0x01]) + tag[1:], aad=b"aad-v1")
        with self.assertRaises(ValueError):
            aes_gcm_decrypt(key, nonce, ct, tag, aad=b"wrong-aad")

        blob = pack_vault_bytes({"a.onnx": b"ONNXDATA", "b.json": b'{"k":1}'}, key)
        unpacked = unpack_vault_bytes(blob, key)
        self.assertEqual(bytes(unpacked["a.onnx"]), b"ONNXDATA")
        self.assertEqual(bytes(unpacked["b.json"]), b'{"k":1}')

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # 2. 验证 config.yaml 脱敏剥离 trainer_* 与全部密钥和本机路径
            dirty_cfg = tmp_dir / "dirty.yaml"
            clean_cfg = tmp_dir / "clean.yaml"
            dirty_cfg.write_text(
                yaml.safe_dump(
                    {
                        "target_url": "https://inv-veri.chinatax.gov.cn/fpcygzfw/national-invoice-check",
                        "captcha": {
                            "mode": "local_ocr",
                            "vision_api": {"api_key": "sk-secret", "custom_api_key": "sk-custom"},
                        },
                        "paths": {"last_input_dir": "E:/桌面/发票"},
                        "trainer_vision_api": {"api_key": "AQ.secret"},
                        "trainer_model_pool": [{"api_key": "sk-pool"}],
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            sanitize_config_file(dirty_cfg, clean_cfg)
            loaded = yaml.safe_load(clean_cfg.read_text(encoding="utf-8"))
            self.assertEqual(loaded["captcha"]["vision_api"]["api_key"], "")
            self.assertEqual(loaded["captcha"]["vision_api"]["custom_api_key"], "")
            self.assertEqual(loaded["paths"]["last_input_dir"], "")
            self.assertFalse(any(k.startswith("trainer_") for k in loaded))

            # 3. 验证打包态（sys.frozen=True）强制走加密资产 + 原生模块，忽略外部 models 与环境变量
            meipass_dir = tmp_dir / "_internal"
            meipass_dir.mkdir()
            vault_file = meipass_dir / "ocr_assets.dat"
            vault_file.write_bytes(b"encrypted-vault")

            fake_ext_models = tmp_dir / "models"
            fake_ext_models.mkdir()
            (fake_ext_models / "chinatax_ocr.onnx").write_bytes(b"hijack")
            (fake_ext_models / "charsets.json").write_text('{"charset":[" ","X"]}', encoding="utf-8")

            called_paths = []

            class _FakeNativeOCR:
                def classification(self, img_b: bytes, prompt: str = "") -> str:
                    return "A1B2"

            fake_native_mod = types.ModuleType("_ocr_native_runtime")
            fake_native_mod.load_native_ppocrv5 = lambda p: (called_paths.append(Path(p)), _FakeNativeOCR())[1]

            with (
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "_MEIPASS", str(meipass_dir), create=True),
                patch.dict(os.environ, {"CAPTCHA_TOOLKIT_SCRIPTS": str(tmp_dir)}),
                patch.dict(sys.modules, {"_ocr_native_runtime": fake_native_mod}),
            ):
                solver = cs.LocalColorOCRSolver(model_dir=fake_ext_models, toolkit_scripts_dir=tmp_dir)
                self.assertTrue(solver.using_ppocrv5_model)
                self.assertIsNone(solver._get_custom_ocr())
                self.assertEqual(solver.solve(b"img-bytes", "请输入红色文字"), "A1B2")
                self.assertEqual(called_paths, [vault_file])

    def test_patch_v2_result_validation_and_negative_result_guard(self) -> None:
        from core.browser_worker import _is_valid_result_text

        # 1. 正常查验详情（含当前发票号）应当放行
        valid_txt = "查验时间：2026-12-22 10:00:00 当日查验次数：1次 发票号码：26112000001234567890 价税合计：100.00"
        ok, reason = _is_valid_result_text(valid_txt, expected_invoice_number="26112000001234567890")
        self.assertTrue(ok, reason)

        # 2. 「导入查验」上传弹窗必须拦截
        import_dialog_txt = "导入查验 点击或拖拽文件到此区域上传，文件大小不超过 10MB，支持电子发票 PDF/OFD/XML"
        ok_imp, _ = _is_valid_result_text(import_dialog_txt, expected_invoice_number="26112000001234567890")
        self.assertFalse(ok_imp)

        # 3. 串票（结果中的发票号码与当前发票不匹配）必须拦截
        wrong_num_txt = "查验时间：2026-12-22 10:00:00 当日查验次数：1次 发票号码：99998888777766665555 价税合计：100.00"
        ok_wrong, _ = _is_valid_result_text(wrong_num_txt, expected_invoice_number="26112000001234567890")
        self.assertFalse(ok_wrong)

        # 4. 否定结果「查无此票」即便页面背景残留「导入查验」按钮文字，也不应被误杀
        negative_body_txt = "全国增值税发票查验平台 导入查验 查验结果：查无此票，请核对发票信息后重新输入。"
        ok_neg, neg_reason = _is_valid_result_text(
            negative_body_txt,
            expected_invoice_number="26112000001234567890",
        )
        self.assertTrue(ok_neg, neg_reason)

    def test_welcome_notice_dialog_registry_and_interception(self) -> None:
        import os
        import uuid as _uuid
        from PySide6.QtCore import QEvent, QSettings, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        from ui.welcome_notice_dialog import (
            REPO_URL,
            WelcomeNoticeDialog,
            compute_notice_ack_token,
            is_welcome_notice_acknowledged,
        )

        # 确保可在无显示或桌面环境下构造 QApplication
        app = QApplication.instance()
        if app is None:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            app = QApplication([])

        test_org = "InvoiceVerifierTestTmp"
        test_app = f"NoticeTest_{_uuid.uuid4().hex[:10]}"
        settings = QSettings(test_org, test_app)
        settings.clear()
        settings.sync()

        try:
            # 1. 首次未确认
            self.assertFalse(is_welcome_notice_acknowledged(org_name=test_org, app_name=test_app))
            tok1 = compute_notice_ack_token(machine_guid="guid-A", username="alice")
            tok2 = compute_notice_ack_token(machine_guid="guid-B", username="alice")
            self.assertEqual(len(tok1), 64)
            self.assertNotEqual(tok1, tok2)

            # 2. 3 秒倒计时期间确认按钮禁用，但支持手动点右上角 × 关闭（提前关闭不写入注册表）
            dlg = WelcomeNoticeDialog(
                countdown_seconds=3,
                org_name=test_org,
                app_name=test_app,
            )
            self.assertFalse(dlg.btn_confirm.isEnabled())
            self.assertIn("(3s)", dlg.btn_confirm.text())

            dlg._on_manual_close()
            self.assertFalse(is_welcome_notice_acknowledged(org_name=test_org, app_name=test_app))

            # 3. 复制地址按钮写入剪贴板并切换文案
            dlg2 = WelcomeNoticeDialog(
                countdown_seconds=3,
                org_name=test_org,
                app_name=test_app,
            )
            dlg2._on_copy_url()
            self.assertEqual(QApplication.clipboard().text(), REPO_URL)
            self.assertEqual(dlg2.btn_copy.text(), "已复制 ✓")

            # 4. 倒计时归零后启用按钮，点击确认写入注册表且二次不再触发
            for _ in range(3):
                dlg2._on_countdown_tick()
            self.assertTrue(dlg2.btn_confirm.isEnabled())
            self.assertEqual(dlg2.btn_confirm.text(), "我已知晓，开始使用")
            dlg2._on_confirm_clicked()
            self.assertTrue(dlg2._acknowledged)
            self.assertTrue(is_welcome_notice_acknowledged(org_name=test_org, app_name=test_app))

            # 5. 缺图时优雅降级不报错
            dlg_missing = WelcomeNoticeDialog(
                countdown_seconds=0,
                org_name=test_org,
                app_name=test_app,
                mascot_filename="nonexistent_mascot.png",
            )
            self.assertTrue(dlg_missing.lbl_mascot.isHidden())
            dlg_missing.close()
        finally:
            settings.clear()
            settings.sync()

    def test_seller_extraction_five_real_invoice_types(self) -> None:
        from core.seller_extractor import (
            extract_missing_fields_from_result_text,
            extract_seller_from_result_text,
            is_non_invoice_attachment,
        )

        # 1. 铁路电子客票 -> "中国铁路"（绝不误取购买方名称）
        rail_txt = (
            "电子发票（铁路电子客票）\n"
            "发票号码：26119000001234567890  开票日期：2026年06月16日\n"
            "购买方名称：中资检验认证有限公司\n"
            "票价：￥553.00  买票请到12306"
        )
        self.assertEqual(extract_seller_from_result_text(rail_txt), "中国铁路")

        # 2. 航空运输电子客票行程单 -> 填开单位
        air_txt = (
            "电子发票（航空运输电子客票行程单）\n"
            "发票号码：26118000001234567890\n"
            "填开单位：中国南方航空股份有限公司 填开日期：2026年12月14日\n"
            "合计 CNY 1280.00"
        )
        self.assertEqual(extract_seller_from_result_text(air_txt), "中国南方航空股份有限公司")

        # 3. 机票普通发票（双栏名称：买方 + 卖方）
        flight_normal_txt = (
            "电子发票（普通发票）\n"
            "购买方信息 销售方信息\n"
            "名称：中资检验认证有限公司 统一社会信用代码：91110000123456789X\n"
            "名称：阿斯兰航空服务（上海）有限公司 统一社会信用代码：91310000987654321Y\n"
            "项目名称 规格型号 金额\n"
            "*经纪代理服务*代订机票 1000.00"
        )
        self.assertEqual(extract_seller_from_result_text(flight_normal_txt), "阿斯兰航空服务（上海）有限公司")

        # 4. 酒店普通发票（备注含公司开户银行名称，不能误抓开户行）
        hotel_txt = (
            "电子发票（普通发票）\n"
            "名称：中资检验认证有限公司\n"
            "名称：上海赫程国际旅行社有限公司\n"
            "项目名称：*旅游服务*代订住宿费\n"
            "价税合计（小写）¥688.00\n"
            "备注：公司开户银行名称：中信银行北京崇文门支行 账号：123456789"
        )
        self.assertEqual(extract_seller_from_result_text(hotel_txt), "上海赫程国际旅行社有限公司")

        # 5. 滴滴普通发票
        didi_txt = (
            "电子发票（普通发票）\n"
            "购买方信息\n名称：中资检验认证有限公司\n"
            "销售方信息\n名称：北京滴滴出行科技有限公司 纳税人识别号：91110108MA00112233\n"
            "货物或应税劳务、服务名称：*运输服务*客运服务费\n"
            "价税合计（小写）¥33.37"
        )
        self.assertEqual(extract_seller_from_result_text(didi_txt), "北京滴滴出行科技有限公司")

        # 6. 缺失字段回填与非发票附件判定
        extra_f = extract_missing_fields_from_result_text(air_txt)
        self.assertEqual(extra_f["invoice_number"], "26118000001234567890")
        self.assertEqual(extra_f["issue_date"], "20261214")
        self.assertEqual(extra_f["total_amount"], "1280.00")

        self.assertTrue(is_non_invoice_attachment("打车33.37行程单.pdf", "高德打车行程报销单 行程明细"))
        self.assertFalse(is_non_invoice_attachment("发票.pdf", didi_txt, has_invoice_number=True))

    def test_history_store_cross_batch_dedup_analytics_and_safe_delete(self) -> None:
        from core.history_store import HistoryStore, export_history_to_excel
        from core.models import (
            FAILED_STATUSES,
            InvoiceRecord,
            InvoiceType,
            NON_INVOICE_STATUSES,
            RETRYABLE_STATUSES,
            VerifyStatus,
        )

        self.assertNotIn(VerifyStatus.NON_INVOICE, FAILED_STATUSES)
        self.assertNotIn(VerifyStatus.NON_INVOICE, RETRYABLE_STATUSES)
        self.assertIn(VerifyStatus.NON_INVOICE, NON_INVOICE_STATUSES)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "history.db"
            store = HistoryStore(db_path=db_path)

            f1 = tmp_dir / "inv1.pdf"
            f1.write_bytes(b"pdf-1")
            pdf1 = tmp_dir / "inv1_res.pdf"
            pdf1.write_bytes(b"res-1")
            pdf1_arch = tmp_dir / "archived_inv1.pdf"
            pdf1_arch.write_bytes(b"res-1-archived")

            # 批次 1：发票 A（一致，100.00，开票日 2026-11-10，查验日 2026-12-01）
            r1 = InvoiceRecord(
                file_path=str(f1),
                file_name="inv1.pdf",
                invoice_type=InvoiceType.DIGITAL,
                invoice_number="26110000000000000001",
                issue_date="20261110",
                total_amount="100.00",
                seller_name="北京滴滴出行科技有限公司",
                verify_method="平台导入",
                status=VerifyStatus.SUCCESS_MATCH,
                verify_time="2026-12-01 09:00:00",
                result_pdf_name=pdf1.name,
                elapsed_sec=4.2,
                message="查验一致",
            )
            id1 = store.record_verify_event(r1, batch_id="B1", output_dir=tmp_dir)
            # 模拟归档后回写新 PDF 路径
            store.update_result_pdf_path(id1, pdf1_arch)

            # 批次 2：同一发票 A 再次查验（重复 ×2，最新记录金额仍 100.00）
            r1_dup = InvoiceRecord(
                file_path=str(f1),
                file_name="inv1.pdf",
                invoice_type=InvoiceType.DIGITAL,
                invoice_number="26110000000000000001",
                issue_date="20261110",
                total_amount="100.00",
                seller_name="北京滴滴出行科技有限公司",
                verify_method="表单输入",
                status=VerifyStatus.SUCCESS_MATCH,
                verify_time="2026-12-05 10:00:00",
                result_pdf_name=pdf1.name,
                elapsed_sec=6.0,
                message="查验一致",
            )
            id2 = store.record_verify_event(r1_dup, batch_id="B2", output_dir=tmp_dir)

            # 批次 2：发票 B（已作废，200.00）+ 一条非发票/未解析记录 + 一条无号码查验失败
            r2 = InvoiceRecord(
                file_path=str(f1),
                file_name="inv2.pdf",
                invoice_type=InvoiceType.VAT_NORMAL,
                invoice_number="88887777",
                issue_date="20261202",
                total_amount="200.00",
                seller_name="上海赫程国际旅行社有限公司",
                verify_method="平台导入",
                status=VerifyStatus.SUCCESS_VOID,
                verify_time="2026-12-05 10:05:00",
                elapsed_sec=5.0,
                message="已作废",
            )
            store.record_verify_event(r2, batch_id="B2", output_dir=tmp_dir)

            r_non = InvoiceRecord(
                file_path=str(f1),
                file_name="打车行程单.pdf",
                invoice_type=InvoiceType.UNKNOWN,
                status=VerifyStatus.NON_INVOICE,
                verify_time="2026-12-05 10:06:00",
                elapsed_sec=1.0,
                message="非发票文件或未识别到发票要素，未提交查验",
            )
            store.record_verify_event(r_non, batch_id="B2", output_dir=tmp_dir)

            r_fail = InvoiceRecord(
                file_path=str(f1),
                file_name="broken.pdf",
                invoice_type=InvoiceType.DIGITAL,
                status=VerifyStatus.FAILED_VERIFY,
                verify_time="2026-12-05 10:07:00",
                elapsed_sec=8.0,
                message="超时",
            )
            store.record_verify_event(r_fail, batch_id="B2", output_dir=tmp_dir)

            # 1. 跨批次重复统计、相邻归组排序与归档路径回写检查
            q_all = store.query_history()
            inv_seq = [row["invoice_number"] for row in q_all["rows"]]
            # 同一发票号码（26110000000000000001）的两次跨批次查验必须紧贴排在一起
            a_indices = [i for i, v in enumerate(inv_seq) if v == "26110000000000000001"]
            self.assertEqual(len(a_indices), 2)
            self.assertEqual(a_indices[1] - a_indices[0], 1)

            q_dup = store.query_history(only_duplicates=True)
            self.assertEqual(q_dup["total"], 2)
            self.assertTrue(all(row["dup_count"] == 2 for row in q_dup["rows"]))
            by_id = {row["id"]: row for row in q_dup["rows"]}
            self.assertEqual(Path(by_id[id1]["result_pdf_path"]).name, pdf1_arch.name)

            # 2. 按开票日期筛选（只命中 2026-11 月的发票 A 两条流水）
            q_issue = store.query_history(date_field="issue_date", start_date="2026-11-01", end_date="2026-11-30")
            self.assertEqual(q_issue["total"], 2)

            # 3. 统计分析：范围内去重（发票 A 只算 1 张 100.00，B 算 1 张异常作废，fail 算 1 张失败，non_invoice 不入分母）
            ana = store.get_analytics(date_field="verify_time", start_date="2026-12-01", end_date="2026-12-31")
            self.assertEqual(ana["unique_invoice_count"], 3)  # A + B + broken(fail)
            self.assertAlmostEqual(ana["valid_total_amount"], 100.0, places=2)
            self.assertEqual(ana["abnormal_total"], 1)
            self.assertEqual(ana["void_count"], 1)
            self.assertEqual(ana["dup_warning_count"], 2)
            self.assertEqual(ana["non_invoice_count"], 1)
            self.assertEqual(ana["total_runs"], 4)  # 排除 non_invoice 后的有效总流水
            self.assertEqual(ana["success_runs"], 3)
            self.assertAlmostEqual(ana["success_rate"], 75.0, places=1)  # 3/4

            # 4. 导出 Excel 台账
            xlsx = export_history_to_excel(store.query_all_filtered(), tmp_dir / "hist.xlsx")
            self.assertTrue(xlsx.is_file())

            # 5. 删除仅删库记录，绝不删除磁盘原发票与 PDF 文件
            deleted = store.delete_records([id1, id2])
            self.assertEqual(deleted, 2)
            self.assertTrue(f1.is_file())
            self.assertTrue(pdf1.is_file())
            self.assertTrue(pdf1_arch.is_file())

    def test_save_page_as_pdf_tall_fixed_modal_no_truncation(self) -> None:
        """回归验证：超过 900px 视口高度的 fixed 弹窗（如旅客运输发票）导出 PDF 不得被视口截断下半截。"""
        import pymupdf
        from PIL import Image
        from playwright.sync_api import sync_playwright
        from core.browser_worker import _save_page_as_pdf

        html = """<!doctype html>
        <html>
        <head>
        <meta charset="utf-8" />
        <style>
            html, body { margin: 0; padding: 0; height: 100%; overflow: hidden; background: #222; font-family: "Microsoft YaHei", sans-serif; }
            .site-header { height: 110px; background: #1e293b; color: #fff; padding: 20px; }
            .t-dialog__ctx {
                position: fixed; inset: 0; background: rgba(0,0,0,0.55);
                overflow: auto; display: flex; align-items: flex-start; justify-content: center;
                padding: 40px 0; z-index: 1000;
            }
            .t-dialog {
                width: 1080px; background: #ffffff; border-radius: 8px;
                box-shadow: 0 8px 30px rgba(0,0,0,0.25); padding: 20px 28px; box-sizing: border-box;
            }
            .t-dialog__header { display: flex; justify-content: space-between; font-size: 16px; font-weight: 700; padding-bottom: 12px; border-bottom: 1px solid #e2e8f0; }
            .t-dialog__body { max-height: 680px; overflow-y: auto; padding-top: 12px; }
            .inv-box { border: 2px solid #9e520a; padding: 16px; }
            .section-tall { height: 340px; border-bottom: 1px solid #9e520a; display: flex; align-items: center; justify-content: center; }
            .section-remark { height: 220px; border-top: 1px solid #9e520a; padding: 12px; font-size: 14px; color: #111; }
            .issuer-row { margin-top: 16px; font-size: 14px; color: #111; }
            .special-tip { margin-top: 18px; padding: 12px; background: #fff; color: #dc2626; font-size: 15px; font-weight: 700; border: 2px solid #dc2626; }
            .t-dialog__footer { margin-top: 16px; text-align: center; }
            .float-notice { position: fixed; right: 20px; bottom: 20px; width: 260px; height: 140px; background: #334155; color: #fff; z-index: 2000; padding: 12px; }
        </style>
        </head>
        <body>
            <div class="site-header">国家税务总局全国增值税发票查验平台</div>
            <div class="t-dialog__ctx">
                <div class="t-dialog">
                    <div class="t-dialog__header">
                        <span>发票详情</span>
                        <span class="t-dialog__close">×</span>
                    </div>
                    <div class="t-dialog__body">
                        <div style="display:flex; justify-content:space-between; margin-bottom:12px;">
                            <span>当日查验次数：第1次 &nbsp; 查验时间：2026-12-22 17:44:38</span>
                            <button type="button">打印</button>
                        </div>
                        <div class="inv-box">
                            <div class="section-tall">电子发票（普通发票）· 购买方与销售方信息（高度占位 340px）</div>
                            <div class="section-tall">旅客运输服务 · 出行人/出发地/到达地表格（高度占位 340px）</div>
                            <div style="padding:12px 0; font-weight:700;">价税合计（大写） 贰拾叁圆壹角整 &nbsp;&nbsp; （小写）¥23.10</div>
                            <div class="section-remark">备注：收款人：测试员 复核人：测试复核</div>
                        </div>
                        <div class="issuer-row">开票人：测试开票员</div>
                        <div class="special-tip">特别提示：本平台仅提供所查询发票票面信息的查验结果。若发现发票查验结果与实际交易不符，有权拒收并举报。</div>
                    </div>
                    <div class="t-dialog__footer">
                        <button type="button" id="btn-close">关闭</button>
                    </div>
                </div>
            </div>
            <div class="float-notice">提示：首次使用本平台，请拨打 12366</div>
        </body>
        </html>"""

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "tall_invoice_result.pdf"
            with sync_playwright() as p:
                browser = None
                for channel in ("msedge", "chrome", None):
                    try:
                        kwargs = {"headless": True}
                        if channel:
                            kwargs["channel"] = channel
                        browser = p.chromium.launch(**kwargs)
                        break
                    except Exception:
                        continue
                if browser is None:
                    self.skipTest("No Chromium/Edge/Chrome browser available for Playwright PDF test")
                try:
                    ctx = browser.new_context(viewport={"width": 1366, "height": 900})
                    page = ctx.new_page()
                    page.set_content(html, wait_until="load")
                    _save_page_as_pdf(page, page.locator(".t-dialog"), pdf_path)

                    # 验证 DOM 恢复：关闭按钮与外层弹窗必须完整恢复可见
                    self.assertTrue(page.locator("#btn-close").is_visible())
                    self.assertTrue(page.locator(".site-header").is_visible())
                    ctx_pos = page.locator(".t-dialog__ctx").evaluate("el => window.getComputedStyle(el).position")
                    self.assertEqual(ctx_pos, "fixed")
                finally:
                    browser.close()

            self.assertTrue(pdf_path.is_file())
            doc = pymupdf.open(str(pdf_path))
            try:
                self.assertEqual(len(doc), 1)
                pix = doc[0].get_pixmap(dpi=150)
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            finally:
                doc.close()

            # 1. 导出结果高度必须完整突破 900px 视口限制（含 340+340+220+备注+开票人+特别提示+留白）
            self.assertGreater(img.height, 1100, f"PDF 仍疑似被视口高度截断，实际像素高度仅 {img.height}")

            # 2. 四角留白区域必须为纯白（确认深色顶栏、灰底遮罩、右下角深灰提示窗均已剔除）
            for pt in ((5, 5), (img.width - 6, 5), (img.width - 6, img.height - 6)):
                r, g, b = img.getpixel(pt)
                self.assertTrue(r > 245 and g > 245 and b > 245, f"角落像素非纯白: {pt} -> {(r, g, b)}")

            # 3. 最底部 15% 区域内必须真实存在红色「特别提示」边框/文字像素，证明下半截未被切白
            bottom_start = int(img.height * 0.85)
            red_pixels = 0
            for y in range(bottom_start, img.height):
                for x in range(0, img.width, 2):
                    r, g, b = img.getpixel((x, y))
                    if r > 180 and g < 80 and b < 80:
                        red_pixels += 1
            self.assertGreater(red_pixels, 200, f"底部未检测到红色「特别提示」内容（red_pixels={red_pixels}），疑似仍被截断")


if __name__ == "__main__":
    unittest.main()
