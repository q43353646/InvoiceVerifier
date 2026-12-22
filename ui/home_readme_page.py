from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.branding import asset_path, load_hidpi_pixmap
from ui.welcome_notice_dialog import REPO_URL, _make_github_icon_pixmap


class HomeReadmePage(QWidget):
    """左侧工作台「首页」：面向便携版 .exe 的原生 Windows 11 Fluent 卡片式使用指南。"""

    start_verify_requested = Signal()

    def __init__(self, app_title: str, app_version: str, parent=None) -> None:
        super().__init__(parent)
        self._app_title = app_title
        self._app_version = app_version
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(self._reset_copy_btn)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        body = QWidget()
        body.setStyleSheet(".QWidget { background: transparent; }")
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 0, 4, 8)
        root.setSpacing(14)

        # 1. 顶部英雄欢迎卡片（浅薄荷绿到纯白柔和渐变 + 吉祥物）
        hero = QFrame()
        hero.setObjectName("HomeHeroCard")
        hero.setStyleSheet(
            """
            QFrame#HomeHeroCard {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 #ECFDF5, stop:0.55 #F8FAFC, stop:1 #FFFFFF
                );
                border: 1px solid #D1FAE5;
                border-radius: 14px;
            }
            """
        )
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(22, 18, 24, 18)
        hero_lay.setSpacing(18)

        lbl_mascot = QLabel()
        lbl_mascot.setStyleSheet("background: transparent;")
        lbl_mascot.setAlignment(Qt.AlignCenter)
        pix = load_hidpi_pixmap(asset_path("mascot_welcome.png"), 104, self)
        if pix.isNull():
            pix = load_hidpi_pixmap(asset_path("app_icon.png"), 64, self)
        if not pix.isNull():
            lbl_mascot.setPixmap(pix)
        hero_lay.addWidget(lbl_mascot, 0, Qt.AlignVCenter)

        hero_txt = QVBoxLayout()
        hero_txt.setSpacing(6)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        lbl_pill = QLabel("开源免费 · 纯本地离线")
        lbl_pill.setStyleSheet(
            "background-color:#DCFCE7; color:#15803D; border-radius:10px; "
            "padding:3px 10px; font-size:11.5px; font-weight:700;"
        )
        lbl_ver = QLabel(self._app_version)
        lbl_ver.setObjectName("VersionBadge")
        badge_row.addWidget(lbl_pill)
        badge_row.addWidget(lbl_ver)
        badge_row.addStretch(1)
        hero_txt.addLayout(badge_row)

        lbl_title = QLabel(self._app_title)
        lbl_title.setStyleSheet("color:#0F172A; font-size:20px; font-weight:700; background:transparent;")
        hero_txt.addWidget(lbl_title)

        lbl_desc = QLabel(
            "递归扫描 PDF / OFD / XML 与图片扫描件，自动驱动浏览器对接国家税务总局查验平台，"
            "导出纯白查验结果 PDF、总 Excel 台账、支持一键改名归档与跨批次统计分析。"
        )
        lbl_desc.setWordWrap(True)
        lbl_desc.setStyleSheet("color:#475569; font-size:13px; background:transparent;")
        hero_txt.addWidget(lbl_desc)
        hero_lay.addLayout(hero_txt, 1)

        self.btn_start = QPushButton("开始查验发票 →")
        self.btn_start.setObjectName("HomeStartBtn")
        self.btn_start.setFixedHeight(42)
        self.btn_start.setMinimumWidth(156)
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_start.clicked.connect(self.start_verify_requested.emit)
        hero_lay.addWidget(self.btn_start, 0, Qt.AlignVCenter)
        root.addWidget(hero)

        # 2. 三步快速上手卡片区
        sec1 = QLabel("三步快速上手")
        sec1.setStyleSheet("color:#0F172A; font-size:14.5px; font-weight:700; background:transparent; padding-left:2px;")
        root.addWidget(sec1)

        steps_row = QHBoxLayout()
        steps_row.setSpacing(12)
        steps_data = (
            (
                "01",
                "选择文件夹并扫描",
                "点击左侧「发票查验」→ 浏览选择存放发票的本地目录（支持任意层级子文件夹），点击「1. 扫描解析发票」。",
                "自动跳过非发票附件（如打车行程单、消费明细），输出目录自动锁定为 <发票文件夹>\\查验输出。",
            ),
            (
                "02",
                "一键批量自动查验",
                "点击「2. 开始批量查验」，默认使用内置 PP-OCRv5 离线模型自动过验证码（准确率超 94%，零费用）。",
                "前台运行约 4 秒/张；遇网页繁忙自动等待 90 秒重试；连续 3 次识别失败会自动弹出人工输入兜底框。",
            ),
            (
                "03",
                "台账归档与统计复盘",
                "查验完成自动生成纯白查验结果 PDF 与唯一一份「查验汇总台账.xlsx」，勾选归档可按 日期-金额 自动改名副本。",
                "所有记录自动沉淀至「查验历史」与「统计分析」，支持跨批次重复查验预警（重复 ×N）与一键导出。",
            ),
        )
        for num, title, line1, line2 in steps_data:
            steps_row.addWidget(self._make_step_card(num, title, line1, line2), 1)
        root.addLayout(steps_row)

        # 3. 核心能力与便携版使用贴士（两列等宽卡片）
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        left_card = self._make_bullet_card(
            "核心功能亮点",
            [
                ("纯净查验报告 PDF", "自动裁剪纯白「发票详情」卡片，去除灰色遮罩、广告浮窗及打印关闭按钮，四周留白整洁可直接报销打印。"),
                ("防误判与精准销方", "强校验结果页发票号码防止串票；精准提取铁路电子客票（中国铁路）、航空行程单及普专票销售方名称。"),
                ("跨批次重复查验预警", "独立保存历史流水，跨不同文件夹与批次自动标出重复查验次数，帮助财务第一时间拦截重复报销。"),
                ("断点续跑与原件安全", "已查验成功项自动记录在 state.json 断点跳过；一键改名归档与删除历史记录均绝不改动/删除原发票文件。"),
            ],
        )

        right_card = self._make_bullet_card(
            "便携版（.exe）使用贴士",
            [
                ("请完整解压后运行", "运行 InvoiceVerifier.exe 时依赖同级的 _internal 与 assets 文件夹，切勿把 .exe 单独拖到桌面运行。"),
                ("运行速度与窗口模式", "默认保持浏览器前台窗口运行（约 4 秒/张）；可在设置中改最小化至任务栏运行（受系统节流约 17 秒/张）。"),
                ("可选视觉大模型 API", "默认离线 OCR 即可满足绝大部分场景；如需极端验证码更高准确率，可在「设置与连接测试」中自填 API Key。"),
                ("平台页面改版校准", "若税务局网页元素调整导致提示找不到输入框，可在「设置与连接测试 → 打开 selectors.yaml」快速更新选择器。"),
            ],
        )
        bottom_row.addWidget(left_card, 1)
        bottom_row.addWidget(right_card, 1)
        root.addLayout(bottom_row)

        # 4. 底部输出结构速览条
        footer_card = QFrame()
        footer_card.setObjectName("Card")
        flay = QHBoxLayout(footer_card)
        flay.setContentsMargins(16, 12, 16, 12)
        flay.setSpacing(12)
        lbl_f_tag = QLabel("输出目录速览")
        lbl_f_tag.setStyleSheet(
            "background-color:#EFF6FF; color:#1D4ED8; border-radius:6px; "
            "padding:3px 9px; font-size:11.5px; font-weight:700;"
        )
        lbl_f_txt = QLabel(
            "未勾选归档：查验输出\\查验结果PDF\\<原相对目录>\\  ｜  "
            "勾选一键归档：查验输出\\已归档_日期-金额\\<原相对目录>\\（成对保存 YYYYMMDD-金额 与 _查验 副本）  ｜  "
            "顶层仅保留 state.json 与 查验汇总台账.xlsx。"
        )
        lbl_f_txt.setWordWrap(True)
        lbl_f_txt.setStyleSheet("color:#475569; font-size:12px; background:transparent;")
        flay.addWidget(lbl_f_tag, 0, Qt.AlignVCenter)
        flay.addWidget(lbl_f_txt, 1)
        root.addWidget(footer_card)

        # 5. GitHub 官方开源项目专属美化卡片（不裸露纯 URL）
        gh_card = QFrame()
        gh_card.setObjectName("HomeGithubCard")
        gh_card.setStyleSheet(
            """
            QFrame#HomeGithubCard {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 #F8FAFC, stop:1 #EFF6FF
                );
                border: 1px solid #DBEAFE;
                border-radius: 12px;
            }
            QPushButton#HomeGhCopyBtn {
                background-color: #FFFFFF;
                color: #334155;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
                padding: 6px 14px;
                font-size: 12.5px;
                font-weight: 600;
            }
            QPushButton#HomeGhCopyBtn:hover {
                background-color: #F1F5F9;
                border-color: #94A3B8;
            }
            QPushButton#HomeGhOpenBtn {
                background-color: #0F172A;
                color: #FFFFFF;
                border: none;
                border-radius: 8px;
                padding: 6px 16px;
                font-size: 12.5px;
                font-weight: 600;
            }
            QPushButton#HomeGhOpenBtn:hover {
                background-color: #1E293B;
            }
            """
        )
        gh_lay = QHBoxLayout(gh_card)
        gh_lay.setContentsMargins(18, 14, 18, 14)
        gh_lay.setSpacing(14)

        gh_icon_wrap = QLabel()
        gh_icon_wrap.setObjectName("HomeGhIcon")
        gh_icon_wrap.setFixedSize(44, 44)
        gh_icon_wrap.setAlignment(Qt.AlignCenter)
        gh_icon_wrap.setStyleSheet(
            "QLabel#HomeGhIcon { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 22px; }"
        )
        gh_icon_wrap.setPixmap(_make_github_icon_pixmap(24, self))
        gh_lay.addWidget(gh_icon_wrap, 0, Qt.AlignVCenter)

        gh_txt_col = QVBoxLayout()
        gh_txt_col.setSpacing(3)
        gh_top = QHBoxLayout()
        gh_top.setSpacing(8)
        lbl_gh_name = QLabel("q43353646 / InvoiceVerifier")
        lbl_gh_name.setStyleSheet("QLabel { color:#0F172A; font-size:14px; font-weight:700; background:transparent; }")
        lbl_gh_badge = QLabel("GitHub 官方开源仓库")
        lbl_gh_badge.setStyleSheet(
            "QLabel { background-color:#DCFCE7; color:#15803D; border-radius:8px; "
            "padding:2px 8px; font-size:11px; font-weight:700; }"
        )
        gh_top.addWidget(lbl_gh_name)
        gh_top.addWidget(lbl_gh_badge)
        gh_top.addStretch(1)
        gh_txt_col.addLayout(gh_top)

        lbl_gh_sub = QLabel("完全开源免费 · 欢迎前往获取最新便携发行版、反馈使用建议或点亮 Star 支持项目")
        lbl_gh_sub.setWordWrap(True)
        lbl_gh_sub.setStyleSheet("QLabel { color:#475569; font-size:12px; background:transparent; }")
        gh_txt_col.addWidget(lbl_gh_sub)
        gh_lay.addLayout(gh_txt_col, 1)

        self.btn_gh_copy = QPushButton("复制链接")
        self.btn_gh_copy.setObjectName("HomeGhCopyBtn")
        self.btn_gh_copy.setFixedHeight(34)
        self.btn_gh_copy.setCursor(Qt.PointingHandCursor)
        self.btn_gh_copy.clicked.connect(self._on_copy_repo)

        self.btn_gh_open = QPushButton("前往 GitHub →")
        self.btn_gh_open.setObjectName("HomeGhOpenBtn")
        self.btn_gh_open.setFixedHeight(34)
        self.btn_gh_open.setCursor(Qt.PointingHandCursor)
        self.btn_gh_open.clicked.connect(self._on_open_repo)

        gh_lay.addWidget(self.btn_gh_copy, 0, Qt.AlignVCenter)
        gh_lay.addWidget(self.btn_gh_open, 0, Qt.AlignVCenter)
        root.addWidget(gh_card)

        root.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

    def _on_copy_repo(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(REPO_URL)
        self.btn_gh_copy.setText("已复制 ✓")
        self._copy_reset_timer.start()

    def _reset_copy_btn(self) -> None:
        self.btn_gh_copy.setText("复制链接")

    def _on_open_repo(self) -> None:
        QDesktopServices.openUrl(QUrl(REPO_URL))

    @staticmethod
    def _make_step_card(num: str, title: str, line1: str, line2: str) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        badge = QLabel(num)
        badge.setFixedSize(26, 26)
        badge.setAlignment(Qt.AlignCenter)
        badge.setStyleSheet(
            "background-color:#ECFDF5; color:#059669; border:1px solid #A7F3D0; "
            "border-radius:13px; font-size:12px; font-weight:700;"
        )
        lbl_t = QLabel(title)
        lbl_t.setStyleSheet("color:#0F172A; font-size:14px; font-weight:700; background:transparent;")
        head.addWidget(badge)
        head.addWidget(lbl_t, 1)
        lay.addLayout(head)

        lbl_1 = QLabel(line1)
        lbl_1.setWordWrap(True)
        lbl_1.setStyleSheet("color:#334155; font-size:12.5px; background:transparent;")
        lay.addWidget(lbl_1)

        lbl_2 = QLabel(line2)
        lbl_2.setWordWrap(True)
        lbl_2.setStyleSheet("color:#64748B; font-size:12px; background:transparent;")
        lay.addWidget(lbl_2)
        lay.addStretch(1)
        return card

    @staticmethod
    def _make_bullet_card(title: str, items: list[tuple[str, str]]) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)

        lbl_title = QLabel(title)
        lbl_title.setObjectName("CardTitle")
        lay.addWidget(lbl_title)

        for head_txt, desc_txt in items:
            row = QVBoxLayout()
            row.setSpacing(2)
            lbl_h = QLabel(f"·  {head_txt}")
            lbl_h.setStyleSheet("color:#0F172A; font-size:12.5px; font-weight:700; background:transparent;")
            lbl_d = QLabel(desc_txt)
            lbl_d.setWordWrap(True)
            lbl_d.setStyleSheet("color:#475569; font-size:12px; padding-left:14px; background:transparent;")
            row.addWidget(lbl_h)
            row.addWidget(lbl_d)
            lay.addLayout(row)
        lay.addStretch(1)
        return card
