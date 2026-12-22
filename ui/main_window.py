from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.archive_manager import ARCHIVE_ROOT_NAME
from core.browser_worker import VerifyWorker
from core.config_manager import (
    VISION_PRESET_CUSTOM,
    get_vision_preset,
    load_config,
    resolve_vision_api_credentials,
    save_config,
)
from core.excel_exporter import StateManager
from core.history_store import HistoryStore
from core.models import (
    FAILED_STATUSES,
    NON_INVOICE_STATUSES,
    SKIPPED_STATUSES,
    TERMINAL_SUCCESS_STATUSES,
    InvoiceRecord,
    VerifyStatus,
    format_elapsed_short,
    format_total_time,
)
from core.pdf_parser import parse_invoice_pdf, scan_invoice_folder
from ui.analytics_page import AnalyticsPage
from ui.branding import asset_path, load_hidpi_pixmap, make_app_icon
from ui.captcha_dialog import CaptchaDialog
from ui.history_page import HistoryPage
from ui.home_readme_page import HomeReadmePage
from ui.settings_dialog import SettingsDialog
from ui.welcome_notice_dialog import show_welcome_notice_if_needed, show_welcome_notice_preview
from ui.widgets import DoneDialog, EmptyStateOverlay, MethodTag, StatusPill, wrap_pill_widget

APP_TITLE = "国家税务局发票自动查验工具"
APP_VERSION = "v1.4.0"
ARCHIVE_TOOLTIP = (
    "保留原发票不动，在查验输出目录下新建归档文件夹，按原文件夹结构复制改名后的原件与查验截图"
)


class MainWindow(QMainWindow):
    NAV_HOME = 0
    NAV_VERIFY = 1
    NAV_HISTORY = 2
    NAV_ANALYTICS = 3

    def __init__(self, history_store: Optional[HistoryStore] = None) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_TITLE} {APP_VERSION}")
        self.setWindowIcon(make_app_icon())
        self.resize(1380, 860)
        self.setMinimumSize(1180, 760)

        self.config = load_config()
        self.history_store = history_store if history_store is not None else HistoryStore()
        self.records: List[InvoiceRecord] = []
        self.worker: Optional[VerifyWorker] = None
        self.active_filter: str = "all"
        self.llm_conn_badge_text: str = "未测试"
        self._log_expanded: bool = False
        self._welcome_notice_checked: bool = False
        self._custom_reverify_output_dir: Optional[str] = None

        self._build_ui()
        self._load_last_paths()
        self._sync_mode_cards_from_config()
        self._update_stats()
        self._update_empty_state()
        self._append_log("[系统] 等待选择发票文件夹，就绪...")

    # ------------------------------------------------------------------
    # 界面构建
    # ------------------------------------------------------------------
    def _make_mode_card(self, title: str, subtitle: str) -> QPushButton:
        btn = QPushButton()
        btn.setObjectName("ModeCard")
        btn.setCheckable(True)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setMinimumHeight(68)
        btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QVBoxLayout(btn)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(2)
        lbl_title = QLabel(title)
        lbl_title.setStyleSheet(
            "background: transparent; font-size: 13px; font-weight: 700; color: #1E293B;"
        )
        lbl_sub = QLabel(subtitle)
        lbl_sub.setStyleSheet("background: transparent; font-size: 10px; color: #64748B;")
        lbl_title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lbl_sub.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay.addWidget(lbl_title)
        lay.addWidget(lbl_sub)
        return btn

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("CentralWidget")
        self.setCentralWidget(central)
        shell_layout = QHBoxLayout(central)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        # 左侧固定工作台导航栏（176px）
        sidebar = QFrame()
        sidebar.setObjectName("LeftSidebar")
        sidebar.setFixedWidth(176)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(12, 16, 12, 12)
        sb_lay.setSpacing(6)

        # 品牌区
        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        lbl_sb_icon = QLabel()
        lbl_sb_icon.setStyleSheet("background: transparent;")
        sb_pix = load_hidpi_pixmap(asset_path("app_icon.png"), 30, self)
        if not sb_pix.isNull():
            lbl_sb_icon.setPixmap(sb_pix)
            lbl_sb_icon.setFixedSize(32, 32)
        brand_row.addWidget(lbl_sb_icon, 0, Qt.AlignVCenter)

        brand_txt = QVBoxLayout()
        brand_txt.setSpacing(1)
        lbl_sb_title = QLabel("发票自动查验工具")
        lbl_sb_title.setObjectName("SidebarBrandTitle")
        lbl_sb_ver = QLabel(APP_VERSION)
        lbl_sb_ver.setObjectName("SidebarBrandVer")
        brand_txt.addWidget(lbl_sb_title)
        brand_txt.addWidget(lbl_sb_ver)
        brand_row.addLayout(brand_txt, 1)
        sb_lay.addLayout(brand_row)
        sb_lay.addSpacing(14)

        # 4 个导航项
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[int, QPushButton] = {}
        for nav_idx, nav_label in (
            (self.NAV_HOME, "首页"),
            (self.NAV_VERIFY, "发票查验"),
            (self.NAV_HISTORY, "查验历史"),
            (self.NAV_ANALYTICS, "统计分析"),
        ):
            nb = QPushButton(nav_label)
            nb.setObjectName("NavItemBtn")
            nb.setCheckable(True)
            nb.setCursor(Qt.PointingHandCursor)
            nb.setFixedHeight(38)
            if nav_idx == self.NAV_VERIFY:
                nb.setChecked(True)
            nb.clicked.connect(lambda _=False, idx=nav_idx: self._switch_nav_page(idx))
            self.nav_group.addButton(nb, nav_idx)
            self.nav_buttons[nav_idx] = nb
            sb_lay.addWidget(nb)

        sb_lay.addStretch(1)

        div_line = QFrame()
        div_line.setFixedHeight(1)
        div_line.setStyleSheet("background-color: #E2E8F0; border: none;")
        sb_lay.addWidget(div_line)
        sb_lay.addSpacing(4)

        self.btn_sidebar_opensource = QPushButton("开源免费 · GitHub")
        self.btn_sidebar_opensource.setObjectName("SidebarFooterLink")
        self.btn_sidebar_opensource.setCursor(Qt.PointingHandCursor)
        self.btn_sidebar_opensource.setToolTip("查看开源免费声明与 GitHub 官方仓库")
        self.btn_sidebar_opensource.clicked.connect(self._open_opensource_notice_preview)
        sb_lay.addWidget(self.btn_sidebar_opensource)

        shell_layout.addWidget(sidebar)

        # 右侧多页堆叠内容区
        self.pages = QStackedWidget()
        shell_layout.addWidget(self.pages, 1)

        # Page 0: 首页（README）
        self.home_page = HomeReadmePage(APP_TITLE, APP_VERSION, parent=self)
        self.home_page.start_verify_requested.connect(lambda: self._switch_nav_page(self.NAV_VERIFY))
        self.pages.addWidget(self.home_page)

        # Page 1: 发票查验（保留完整原有功能页面）
        verify_page = QWidget()
        verify_page.setObjectName("CentralWidget")
        layout = QVBoxLayout(verify_page)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 14, 16, 14)

        # 0. 顶部品牌工具名称与介绍卡片
        header_card = QFrame()
        header_card.setObjectName("HeaderCard")
        header_layout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(16, 13, 16, 13)
        header_layout.setSpacing(14)

        self.lbl_header_icon = QLabel()
        self.lbl_header_icon.setStyleSheet("background: transparent;")
        self.lbl_header_icon.setAlignment(Qt.AlignCenter)
        self.lbl_header_icon.setScaledContents(False)
        pix_icon = load_hidpi_pixmap(asset_path("app_icon.png"), 54, self)
        if not pix_icon.isNull():
            self.lbl_header_icon.setPixmap(pix_icon)
            icon_dpr = pix_icon.devicePixelRatio() or 1.0
            self.lbl_header_icon.setFixedSize(
                max(1, int(round(pix_icon.width() / icon_dpr))),
                max(1, int(round(pix_icon.height() / icon_dpr))),
            )
        else:
            self.lbl_header_icon.setFixedSize(54, 54)
        header_layout.addWidget(self.lbl_header_icon, 0, Qt.AlignVCenter)

        header_text_col = QVBoxLayout()
        header_text_col.setSpacing(4)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        lbl_app_title = QLabel(APP_TITLE)
        lbl_app_title.setObjectName("AppHeaderTitle")
        lbl_app_ver = QLabel(APP_VERSION)
        lbl_app_ver.setObjectName("VersionBadge")
        title_row.addWidget(lbl_app_title)
        title_row.addWidget(lbl_app_ver)
        title_row.addStretch(1)
        header_text_col.addLayout(title_row)

        lbl_desc1 = QLabel("批量解析标准格式的电子发票与扫描件发票进行全自动查验。")
        lbl_desc1.setObjectName("AppHeaderDesc")
        header_text_col.addWidget(lbl_desc1)
        lbl_desc2 = QLabel(
            "本地使用 PP-OCRv5 ONNX 模型识别，模型经过约 1.2w 张真实验证码样本训练，"
            "实测 1k 个新样本测试集正确结果 942 个，准确率超 94%。"
        )
        lbl_desc2.setObjectName("AppHeaderDesc")
        lbl_desc2.setWordWrap(True)
        header_text_col.addWidget(lbl_desc2)

        lbl_desc3 = QLabel(
            "自动查验支持最小化浏览器后台操作，但会降低查验速度，"
            "浏览器前台打开约4秒查验1张，最小化后台约17秒1张"
        )
        lbl_desc3.setObjectName("AppHeaderNote")
        lbl_desc3.setWordWrap(True)
        header_text_col.addWidget(lbl_desc3)

        header_layout.addLayout(header_text_col, stretch=1)
        layout.addWidget(header_card)

        # 1. 顶部并排两张等高卡片
        top_grid = QHBoxLayout()
        top_grid.setSpacing(12)

        # 左侧：目录配置卡片
        dir_card = QFrame()
        dir_card.setObjectName("Card")
        dir_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        dir_layout = QVBoxLayout(dir_card)
        dir_layout.setContentsMargins(16, 14, 16, 14)
        dir_layout.setSpacing(10)

        dir_head = QHBoxLayout()
        lbl_dir_title = QLabel("目录配置")
        lbl_dir_title.setObjectName("CardTitle")
        lbl_dir_hint = QLabel("自动保存上次路径")
        lbl_dir_hint.setObjectName("MutedHint")
        dir_head.addWidget(lbl_dir_title)
        dir_head.addStretch(1)
        dir_head.addWidget(lbl_dir_hint)
        dir_layout.addLayout(dir_head)

        row_in = QHBoxLayout()
        row_in.setSpacing(8)
        lbl_in = QLabel("发票文件夹")
        lbl_in.setFixedWidth(84)
        lbl_in.setStyleSheet("color: #334155; font-weight: 500;")
        self.edit_in_dir = QLineEdit()
        self.edit_in_dir.setPlaceholderText("请选择存放电子发票的本地文件夹（支持子文件夹递归）...")
        self.edit_in_dir.setClearButtonEnabled(True)
        self.btn_browse_in = QPushButton("浏览...")
        self.btn_browse_in.setFixedWidth(78)
        self.btn_browse_in.clicked.connect(self._choose_input_dir)
        row_in.addWidget(lbl_in)
        row_in.addWidget(self.edit_in_dir, stretch=1)
        row_in.addWidget(self.btn_browse_in)
        dir_layout.addLayout(row_in)

        row_out = QHBoxLayout()
        row_out.setSpacing(8)
        lbl_out = QLabel("结果输出目录")
        lbl_out.setFixedWidth(84)
        lbl_out.setStyleSheet("color: #334155; font-weight: 500;")
        self.edit_out_dir = QLineEdit()
        self.edit_out_dir.setObjectName("DirLockEdit")
        self.edit_out_dir.setReadOnly(True)
        self.edit_out_dir.setFocusPolicy(Qt.NoFocus)
        self.edit_out_dir.setPlaceholderText("🔒 自动生成：<发票文件夹>\\查验输出（自动锁定）")
        self.btn_open_out = QPushButton("打开目录")
        self.btn_open_out.setFixedWidth(78)
        self.btn_open_out.clicked.connect(self._open_output_dir)
        row_out.addWidget(lbl_out)
        row_out.addWidget(self.edit_out_dir, stretch=1)
        row_out.addWidget(self.btn_open_out)
        dir_layout.addLayout(row_out)
        dir_layout.addStretch(1)

        # 右侧：验证码识别方式卡片
        mode_card = QFrame()
        mode_card.setObjectName("Card")
        mode_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        mode_layout = QVBoxLayout(mode_card)
        mode_layout.setContentsMargins(16, 14, 16, 14)
        mode_layout.setSpacing(10)

        mode_head = QHBoxLayout()
        lbl_mode_title = QLabel("验证码识别方式")
        lbl_mode_title.setObjectName("CardTitle")
        self.btn_mode_manual = QPushButton("人工输入")
        self.btn_mode_manual.setObjectName("ModePillManual")
        self.btn_mode_manual.setCheckable(True)
        self.btn_mode_manual.setCursor(Qt.PointingHandCursor)
        mode_head.addWidget(lbl_mode_title)
        mode_head.addStretch(1)
        mode_head.addWidget(self.btn_mode_manual)
        mode_layout.addLayout(mode_head)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(8)
        self.btn_mode_local = self._make_mode_card(
            "ONNX小模型识别，默认", "PP-OCRv5 ONNX · 零费用 · 准确率超 94%"
        )
        self.btn_mode_llm = self._make_mode_card(
            "视觉大模型 API", "DeepSeek Flash 预设 · 自定义 API"
        )
        self.btn_mode_local.setCursor(Qt.PointingHandCursor)
        self.btn_mode_llm.setCursor(Qt.PointingHandCursor)

        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.btn_mode_local)
        self.mode_group.addButton(self.btn_mode_llm)
        self.mode_group.addButton(self.btn_mode_manual)

        self.btn_mode_local.clicked.connect(lambda: self._switch_captcha_mode("local_ocr"))
        self.btn_mode_llm.clicked.connect(lambda: self._switch_captcha_mode("vision_api"))
        self.btn_mode_manual.clicked.connect(lambda: self._switch_captcha_mode("manual_only"))

        cards_row.addWidget(self.btn_mode_local, stretch=1)
        cards_row.addWidget(self.btn_mode_llm, stretch=1)
        mode_layout.addLayout(cards_row)

        mode_foot = QHBoxLayout()
        mode_foot.setSpacing(8)
        self.lbl_mode_hint = QLabel("当前策略：ONNX小模型识别，默认")
        self.lbl_mode_hint.setObjectName("MutedHint")
        self.btn_settings = QPushButton("设置与连接测试")
        self.btn_settings.setObjectName("PresetBtn")
        self.btn_settings.setCursor(Qt.PointingHandCursor)
        self.btn_settings.clicked.connect(self._open_settings)
        mode_foot.addWidget(self.lbl_mode_hint, stretch=1)
        mode_foot.addWidget(self.btn_settings)
        mode_layout.addLayout(mode_foot)
        mode_layout.addStretch(1)

        top_grid.addWidget(dir_card, stretch=1)
        top_grid.addWidget(mode_card, stretch=1)
        layout.addLayout(top_grid)

        # 2. 中间操作栏（圆角白底工具条）
        toolbar_card = QFrame()
        toolbar_card.setObjectName("ToolbarCard")
        toolbar = QHBoxLayout(toolbar_card)
        toolbar.setContentsMargins(14, 10, 14, 10)
        toolbar.setSpacing(8)

        self.btn_scan = QPushButton("1. 扫描解析发票")
        self.btn_scan.setObjectName("ScanBtn")
        self.btn_start = QPushButton("2. 开始批量查验")
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_retry = QPushButton("仅重跑失败项")
        self.btn_retry.setObjectName("RetryBtn")
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("StopBtn")
        self.btn_stop.setEnabled(False)

        self.btn_scan.clicked.connect(self._scan_pdfs)
        self.btn_start.clicked.connect(lambda: self._start_verify(retry_failed_only=False))
        self.btn_retry.clicked.connect(lambda: self._start_verify(retry_failed_only=True))
        self.btn_stop.clicked.connect(self._stop_verify)

        toolbar.addWidget(self.btn_scan)
        toolbar.addWidget(self.btn_start)
        toolbar.addWidget(self.btn_retry)
        toolbar.addWidget(self.btn_stop)

        self.chk_archive = QCheckBox("查验后一键改名归档（日期-金额）")
        self.chk_archive.setChecked(False)
        self.chk_archive.setToolTip(ARCHIVE_TOOLTIP)
        self.chk_archive.setCursor(Qt.PointingHandCursor)
        toolbar.addWidget(self.chk_archive)

        lbl_help = QLabel("?")
        lbl_help.setObjectName("HelpDot")
        lbl_help.setFixedSize(18, 18)
        lbl_help.setAlignment(Qt.AlignCenter)
        lbl_help.setToolTip(ARCHIVE_TOOLTIP)
        lbl_help.setCursor(Qt.WhatsThisCursor)
        toolbar.addWidget(lbl_help)
        toolbar.addStretch(1)

        filter_wrap = QWidget()
        filter_wrap.setObjectName("FilterGroup")
        filter_layout = QHBoxLayout(filter_wrap)
        filter_layout.setContentsMargins(3, 3, 3, 3)
        filter_layout.setSpacing(2)

        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: dict[str, QPushButton] = {}
        for key, label in (("all", "全部"), ("success", "成功"), ("failed", "失败"), ("pending", "待查验")):
            fb = QPushButton(label)
            fb.setObjectName("FilterPill")
            fb.setCheckable(True)
            fb.setCursor(Qt.PointingHandCursor)
            if key == "all":
                fb.setChecked(True)
            fb.clicked.connect(lambda _checked=False, k=key: self._set_table_filter(k))
            self.filter_group.addButton(fb)
            self.filter_buttons[key] = fb
            filter_layout.addWidget(fb)
        toolbar.addWidget(filter_wrap)

        layout.addWidget(toolbar_card)

        # 3. 中央主表格区
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(
            [
                "文件名",
                "来源文件夹",
                "识别票种",
                "开票日期",
                "金额/校验码",
                "填入方式",
                "耗时",
                "当前状态",
                "备注/结果",
            ]
        )
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignCenter)
        self.table.horizontalHeader().setMinimumSectionSize(64)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        for col in (2, 3, 4):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.Fixed)
        self.table.setColumnWidth(5, 82)
        header.setSectionResizeMode(6, QHeaderView.Fixed)
        self.table.setColumnWidth(6, 74)
        header.setSectionResizeMode(7, QHeaderView.Fixed)
        self.table.setColumnWidth(7, 126)
        header.setSectionResizeMode(8, QHeaderView.Stretch)

        self.empty_overlay = EmptyStateOverlay(self.table.viewport())
        self.empty_overlay.setGeometry(self.table.viewport().rect())
        self.table.viewport().installEventFilter(self)
        layout.addWidget(self.table, stretch=1)

        # 4. 进度条与状态提示卡片
        prog_card = QFrame()
        prog_card.setObjectName("Card")
        prog_row = QHBoxLayout(prog_card)
        prog_row.setContentsMargins(16, 10, 16, 10)
        prog_row.setSpacing(10)

        self.progress = QProgressBar()
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        self.progress.setMinimumWidth(160)

        self.busy_wrap = QWidget()
        busy_lay = QHBoxLayout(self.busy_wrap)
        busy_lay.setContentsMargins(0, 0, 0, 0)
        busy_lay.setSpacing(6)
        self.lbl_mascot_wait = QLabel()
        self.lbl_mascot_wait.setStyleSheet("background: transparent;")
        self.lbl_mascot_wait.setScaledContents(False)
        pix_wait = load_hidpi_pixmap(asset_path("mascot_waiting.png"), 36, self)
        if not pix_wait.isNull():
            self.lbl_mascot_wait.setPixmap(pix_wait)
        self.lbl_busy_badge = QLabel("网页繁忙：固定等待 90s（剩余 --s，可随时停止）")
        self.lbl_busy_badge.setObjectName("BusyBadge")
        busy_lay.addWidget(self.lbl_mascot_wait)
        busy_lay.addWidget(self.lbl_busy_badge)
        self.busy_wrap.setVisible(False)

        self.lbl_pct = QLabel("0%")
        self.lbl_pct.setStyleSheet("font-weight: 700; color: #334155; font-size: 13px;")
        self.lbl_pct.setFixedWidth(44)
        self.lbl_pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.lbl_stats = QLabel("总用时: 00:00  |  总计: 0  |  成功: 0  |  失败: 0  |  跳过: 0")
        self.lbl_stats.setStyleSheet("font-weight: 600; color: #475569;")

        prog_row.addWidget(self.progress, stretch=1)
        prog_row.addWidget(self.busy_wrap)
        prog_row.addWidget(self.lbl_pct)
        prog_row.addWidget(self.lbl_stats)
        layout.addWidget(prog_card)

        # 5. 底部深色运行日志栏（默认折叠单行）
        log_card = QFrame()
        log_card.setObjectName("LogCard")
        log_vbox = QVBoxLayout(log_card)
        log_vbox.setContentsMargins(12, 8, 12, 8)
        log_vbox.setSpacing(4)

        log_head = QHBoxLayout()
        log_head.setSpacing(6)
        lbl_log_title = QLabel("▣  运行日志")
        lbl_log_title.setObjectName("LogTitle")
        self.btn_log_toggle = QPushButton("展开 ▾")
        self.btn_log_toggle.setObjectName("LogActionBtn")
        self.btn_log_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_log_toggle.clicked.connect(self._toggle_log_panel)
        btn_copy_log = QPushButton("复制")
        btn_copy_log.setObjectName("LogActionBtn")
        btn_copy_log.setCursor(Qt.PointingHandCursor)
        btn_copy_log.clicked.connect(self._copy_logs)
        btn_clear_log = QPushButton("清空")
        btn_clear_log.setObjectName("LogActionBtn")
        btn_clear_log.setCursor(Qt.PointingHandCursor)
        btn_clear_log.clicked.connect(self._clear_logs)
        log_head.addWidget(lbl_log_title)
        log_head.addStretch(1)
        log_head.addWidget(self.btn_log_toggle)
        log_head.addWidget(btn_copy_log)
        log_head.addWidget(btn_clear_log)
        log_vbox.addLayout(log_head)

        self.log_box = QPlainTextEdit()
        self.log_box.setObjectName("LogConsole")
        self.log_box.setReadOnly(True)
        self.log_box.setFixedHeight(30)
        self.log_box.document().setDocumentMargin(2)
        self.log_box.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log_box.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.log_box.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.log_box.setPlaceholderText("运行日志将实时显示在这里...")
        log_vbox.addWidget(self.log_box)
        layout.addWidget(log_card)

        self.pages.addWidget(verify_page)

        # Page 2: 查验历史
        self.history_page = HistoryPage(self.history_store, parent=self)
        self.history_page.reverify_requested.connect(self._load_reverify_queue_from_history)
        self.pages.addWidget(self.history_page)

        # Page 3: 统计分析
        self.analytics_page = AnalyticsPage(self.history_store, parent=self)
        self.analytics_page.jump_to_duplicate_history.connect(self._on_jump_to_duplicate_history)
        self.pages.addWidget(self.analytics_page)

        # 启动默认停留在「发票查验」页
        self.pages.setCurrentIndex(self.NAV_VERIFY)

    def _switch_nav_page(self, page_idx: int) -> None:
        btn = self.nav_buttons.get(page_idx)
        if btn is not None:
            btn.setChecked(True)
        self.pages.setCurrentIndex(page_idx)
        if page_idx == self.NAV_HISTORY:
            self.history_page.refresh_data()
        elif page_idx == self.NAV_ANALYTICS:
            self.analytics_page.refresh_data()
        elif page_idx == self.NAV_VERIFY:
            self._update_empty_state()

    def _open_opensource_notice_preview(self) -> None:
        show_welcome_notice_preview(self)

    def _on_jump_to_duplicate_history(
        self,
        date_field: str,
        start_date: str,
        end_date: str,
        preset_key: str = "",
    ) -> None:
        self.history_page.apply_external_filter(
            date_field=date_field,
            start_date=start_date,
            end_date=end_date,
            only_duplicates=True,
            preset_key=preset_key or None,
        )
        btn = self.nav_buttons.get(self.NAV_HISTORY)
        if btn is not None:
            btn.setChecked(True)
        self.pages.setCurrentIndex(self.NAV_HISTORY)

    def _load_reverify_queue_from_history(self, file_paths: List[str]) -> None:
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.warning(self, "正在查验中", "当前已有正在运行的查验任务，请先等待结束或点击停止后再重查。")
            return

        existing_files = [Path(p).resolve() for p in file_paths if p and Path(p).is_file()]
        if not existing_files:
            QMessageBox.information(self, "提示", "所选历史记录的原发票文件均已移动或不存在。")
            return

        parents = [p.parent for p in existing_files]
        unique_parents = list(dict.fromkeys(parents))
        if len(unique_parents) == 1:
            base_dir = unique_parents[0]
            self._custom_reverify_output_dir = None
        else:
            try:
                base_dir = Path(os.path.commonpath([str(d) for d in unique_parents]))
                self._custom_reverify_output_dir = None
            except ValueError:
                base_dir = unique_parents[0]
                self._custom_reverify_output_dir = str(base_dir / "查验输出_重查")

        self.edit_in_dir.setText(str(base_dir))
        self._sync_output_dir_display()

        reverify_records: List[InvoiceRecord] = []
        skipped_non_inv = 0
        for fpath in existing_files:
            rec = parse_invoice_pdf(fpath, config=self.config)
            if rec.status in NON_INVOICE_STATUSES:
                skipped_non_inv += 1
                continue
            try:
                rel_dir = fpath.parent.relative_to(base_dir)
                rec.extra["source_folder"] = "" if str(rel_dir) == "." else rel_dir.as_posix()
            except ValueError:
                rec.extra["source_folder"] = fpath.parent.name
            if rec.is_verify_ready() or fpath.suffix.lower() in (".pdf", ".ofd", ".xml"):
                rec.status = VerifyStatus.PENDING
                rec.message = "来自查验历史：待重新查验"
            reverify_records.append(rec)

        if not reverify_records:
            QMessageBox.information(self, "无法加入队列", "所选文件均被识别为非发票/未解析，无法提交查验。")
            return

        self.records = reverify_records
        self._switch_nav_page(self.NAV_VERIFY)
        self._render_table()
        self._update_stats()
        self.progress.setValue(0)
        self.lbl_pct.setText("0%")
        self._set_busy_ui(None)
        extra_tip = f"（已自动跳过 {skipped_non_inv} 份非发票）" if skipped_non_inv else ""
        self._append_log(
            f"[历史重查] 已加载 {len(reverify_records)} 份发票到查验队列{extra_tip}，请点击「2. 开始批量查验」重新查验。"
        )

    # ------------------------------------------------------------------
    # 目录与路径
    # ------------------------------------------------------------------
    def _input_dir(self) -> str:
        return self.edit_in_dir.text().strip()

    def _output_dir(self) -> str:
        if self._custom_reverify_output_dir:
            return self._custom_reverify_output_dir
        in_dir = self._input_dir()
        return str(Path(in_dir) / "查验输出") if in_dir else ""

    def _sync_output_dir_display(self) -> None:
        out_dir = self._output_dir()
        if out_dir:
            self.edit_out_dir.setText(f"🔒 {out_dir}（自动锁定）")
            self.edit_out_dir.setToolTip(
                f"结果输出目录固定为：{out_dir}\n（由所选发票文件夹自动生成，不可手动修改）"
            )
        else:
            self.edit_out_dir.setText("")
            self.edit_out_dir.setPlaceholderText("🔒 自动生成：<发票文件夹>\\查验输出（自动锁定）")
            self.edit_out_dir.setToolTip("选择发票文件夹后自动生成 <发票文件夹>\\查验输出")

    def _load_last_paths(self) -> None:
        paths = self.config.get("paths", {})
        last_input = str(paths.get("last_input_dir", "") or "").strip()
        if last_input:
            self.edit_in_dir.setText(last_input)
        self.edit_in_dir.textChanged.connect(self._sync_output_dir_display)
        self._sync_output_dir_display()

    def _choose_input_dir(self) -> None:
        start_dir = self._input_dir() or ""
        d = QFileDialog.getExistingDirectory(self, "选择发票文件夹", start_dir)
        if d:
            self._custom_reverify_output_dir = None
            self.edit_in_dir.setText(d)
            self._sync_output_dir_display()
            self.config.setdefault("paths", {})["last_input_dir"] = d
            save_config(self.config)
            self._append_log(f"[目录] 已选择发票文件夹: {d}")

    def _open_output_dir(self) -> None:
        out_dir = self._output_dir()
        if not out_dir or not os.path.exists(out_dir):
            QMessageBox.information(self, "提示", "输出目录尚不存在，请先运行扫描或查验。")
            return
        if sys.platform.startswith("win"):
            os.startfile(out_dir)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", out_dir])
        else:
            subprocess.Popen(["xdg-open", out_dir])

    # ------------------------------------------------------------------
    # 识别模式切换
    # ------------------------------------------------------------------
    def _sync_mode_cards_from_config(self) -> None:
        cap = self.config.get("captcha", {})
        mode = cap.get("mode", "local_ocr")
        retries = int(cap.get("max_auto_retries", 3))
        _provider, _url, api_key, model = resolve_vision_api_credentials(self.config)
        preset = get_vision_preset(self.config)

        if mode == "vision_api":
            self.btn_mode_llm.setChecked(True)
            if preset == VISION_PRESET_CUSTOM:
                tag = f"自定义 API（{model}）" + (" · 已填 Key" if api_key else " · 未填 Key")
            else:
                tag = "DeepSeek Flash 预设" + (" · 已填 Key" if api_key else " · 未填 Key")
            self.lbl_mode_hint.setText(f"当前策略：视觉大模型 API（{tag}，重试上限 {retries} 次）")
        elif mode == "manual_only":
            self.btn_mode_manual.setChecked(True)
            self.lbl_mode_hint.setText("当前策略：纯人工输入（查验时弹窗输入验证码）")
        else:
            self.btn_mode_local.setChecked(True)
            self.lbl_mode_hint.setText(f"当前策略：ONNX小模型识别，默认（重试上限 {retries} 次）")

    def _switch_captcha_mode(self, mode: str) -> None:
        self.config.setdefault("captcha", {})["mode"] = mode
        save_config(self.config)
        self._sync_mode_cards_from_config()
        labels = {
            "local_ocr": "ONNX小模型识别，默认",
            "vision_api": "视觉大模型 API",
            "manual_only": "人工输入",
        }
        self._append_log(f"[模式切换] 首页已切换验证码识别方式 → {labels.get(mode, mode)}")

    # ------------------------------------------------------------------
    # 表格筛选与空状态
    # ------------------------------------------------------------------
    def _set_table_filter(self, filter_key: str) -> None:
        self.active_filter = filter_key
        self._apply_table_filter()

    def _apply_table_filter(self) -> None:
        for row, rec in enumerate(self.records):
            if self.active_filter == "all":
                show = True
            elif self.active_filter == "success":
                show = rec.status in TERMINAL_SUCCESS_STATUSES
            elif self.active_filter == "failed":
                show = rec.status in FAILED_STATUSES
            else:  # pending
                show = rec.status in (VerifyStatus.PENDING, VerifyStatus.RUNNING)
            self.table.setRowHidden(row, not show)

    def _update_empty_state(self) -> None:
        if self.records:
            self.empty_overlay.hide()
        else:
            self.empty_overlay.setGeometry(self.table.viewport().rect())
            self.empty_overlay.show()
            self.empty_overlay.raise_()

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        if watched is self.table.viewport() and event.type() == QEvent.Resize:
            self.empty_overlay.setGeometry(self.table.viewport().rect())
        return super().eventFilter(watched, event)

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------
    def _append_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.appendPlainText(f"[{ts}] {msg}")
        sb = self.log_box.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _toggle_log_panel(self) -> None:
        self._log_expanded = not self._log_expanded
        if self._log_expanded:
            self.log_box.setFixedHeight(150)
            self.log_box.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self.log_box.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self.btn_log_toggle.setText("收起 ▴")
        else:
            self.log_box.setFixedHeight(30)
            self.log_box.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.log_box.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.btn_log_toggle.setText("展开 ▾")
        sb = self.log_box.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _copy_logs(self) -> None:
        QApplication.clipboard().setText(self.log_box.toPlainText())
        self._append_log("[系统] 运行日志已复制到剪贴板。")

    def _clear_logs(self) -> None:
        self.log_box.clear()

    # ------------------------------------------------------------------
    # 扫描与查验流程
    # ------------------------------------------------------------------
    def _scan_pdfs(self) -> None:
        self._custom_reverify_output_dir = None
        in_dir = self._input_dir()
        if not in_dir or not Path(in_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的发票文件夹。")
            return
        out_dir = self._output_dir()
        self.config.setdefault("paths", {})["last_input_dir"] = in_dir
        save_config(self.config)

        self._append_log(f"正在递归扫描目录: {in_dir}")
        self.records = scan_invoice_folder(in_dir, exclude_dir=out_dir, config=self.config)
        state_mgr = StateManager(out_dir)
        state_mgr.apply_resume_state(self.records)

        self._render_table()
        self._update_stats()
        self.progress.setValue(0)
        self.lbl_pct.setText("0%")
        self._set_busy_ui(None)

        scanned_ok = sum(1 for r in self.records if r.extra.get("scanned_source"))
        subfolder_count = len({r.source_folder_display for r in self.records})
        msg_extra = f"（其中扫描件自动识别成功 {scanned_ok} 份）" if scanned_ok else ""
        if self.records:
            self._append_log(
                f"扫描完成，共发现 {len(self.records)} 份发票文件，覆盖 {subfolder_count} 个来源文件夹{msg_extra}。"
            )
        else:
            self._append_log("扫描完成，未发现可解析的电子发票文件（PDF/OFD/XML/图片）。")

    def _render_table(self) -> None:
        self.table.setRowCount(len(self.records))
        for row, rec in enumerate(self.records):
            self._update_table_row(row, rec)
        self._apply_table_filter()
        self._update_empty_state()

    @staticmethod
    def _status_pill_state(rec: InvoiceRecord) -> Tuple[str, str]:
        if rec.extra.get("busy_waiting"):
            return "amber", "等待繁忙 90s"
        st = rec.status
        if st in TERMINAL_SUCCESS_STATUSES:
            label = "成功" if st == VerifyStatus.SUCCESS_MATCH else st.value
            return "success", label
        if st == VerifyStatus.RUNNING:
            return "running", "查验中"
        if st in FAILED_STATUSES:
            return "fail", st.value
        if st in NON_INVOICE_STATUSES:
            return "neutral", st.value
        if st in SKIPPED_STATUSES:
            return "pending", st.value
        return "pending", st.value

    def _update_table_row(self, row: int, rec: InvoiceRecord) -> None:
        if row < 0 or row >= self.table.rowCount():
            return
        texts = [
            rec.file_name,
            rec.source_folder_display,
            rec.invoice_type.value,
            rec.issue_date,
            rec.get_verify_amount_or_code(),
            "",
            format_elapsed_short(rec.elapsed_sec),
            "",
            rec.message,
        ]
        for col, text in enumerate(texts):
            if col in (5, 7):
                continue
            item = QTableWidgetItem(str(text or ""))
            if col in (1, 2, 3, 4, 6):
                item.setTextAlignment(Qt.AlignCenter)
            if col == 0:
                item.setForeground(QColor("#0F172A"))
            elif col == 1:
                item.setForeground(QColor("#475569"))
            elif col == 2:
                item.setForeground(QColor("#1E293B"))
            elif col == 3:
                item.setForeground(QColor("#334155"))
            elif col == 4:
                item.setForeground(QColor("#0F172A"))
            elif col == 6:
                item.setForeground(QColor("#475569"))
            elif col == 8:
                item.setForeground(QColor("#64748B"))
            if text:
                item.setToolTip(str(text))
            self.table.setItem(row, col, item)

        if rec.verify_method == "平台导入":
            method_text, method_variant = "导入", "import"
        elif rec.verify_method == "表单输入":
            method_text, method_variant = "填写", "form"
        else:
            method_text, method_variant = "-", "none"
        self.table.setCellWidget(
            row, 5, wrap_pill_widget(MethodTag(method_text, method_variant))
        )

        variant, label = self._status_pill_state(rec)
        pill = StatusPill(label, variant)
        self.table.setCellWidget(row, 7, wrap_pill_widget(pill))
        self._apply_table_filter()

    def _update_stats(self) -> None:
        total = len(self.records)
        success = sum(1 for r in self.records if r.status in TERMINAL_SUCCESS_STATUSES)
        skipped = sum(
            1 for r in self.records if r.status in SKIPPED_STATUSES or r.status in NON_INVOICE_STATUSES
        )
        failed = sum(1 for r in self.records if r.status in FAILED_STATUSES)
        pending = sum(1 for r in self.records if r.status in (VerifyStatus.PENDING, VerifyStatus.RUNNING))
        total_elapsed = sum(max(0.0, float(r.elapsed_sec or 0.0)) for r in self.records)
        self.lbl_stats.setText(
            f"总用时: {format_total_time(total_elapsed)}  |  总计: {total}  |  成功: {success}  |  "
            f"失败: {failed}  |  跳过: {skipped}"
        )
        self.filter_buttons["all"].setText(f"全部 {total}")
        self.filter_buttons["success"].setText(f"成功 {success}")
        self.filter_buttons["failed"].setText(f"失败 {failed}")
        self.filter_buttons["pending"].setText(f"待查验 {pending}")

    def _set_running_ui(self, running: bool) -> None:
        self.btn_scan.setEnabled(not running)
        self.btn_start.setEnabled(not running)
        self.btn_retry.setEnabled(not running)
        self.btn_settings.setEnabled(not running)
        self.btn_mode_local.setEnabled(not running)
        self.btn_mode_llm.setEnabled(not running)
        self.btn_mode_manual.setEnabled(not running)
        self.chk_archive.setEnabled(not running)
        self.edit_in_dir.setEnabled(not running)
        self.btn_browse_in.setEnabled(not running)
        self.btn_stop.setEnabled(running)

    def _start_verify(self, retry_failed_only: bool) -> None:
        in_dir = self._input_dir()
        if not in_dir or not Path(in_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的发票文件夹。")
            return
        if not self.records:
            self._scan_pdfs()
            if not self.records:
                return

        out_dir = self._output_dir()
        self.config.setdefault("paths", {})["last_input_dir"] = in_dir
        save_config(self.config)

        for rec in self.records:
            rec.extra["busy_waiting"] = False

        self.progress.setValue(0)
        self.lbl_pct.setText("0%")
        self._set_busy_ui(None)
        self._set_running_ui(True)
        archive_on = self.chk_archive.isChecked()
        self._append_log(
            f"[任务] 开始批量查验（共 {len(self.records)} 张，"
            f"一键改名归档：{'开启' if archive_on else '未勾选'}）"
        )

        self.worker = VerifyWorker(
            records=self.records,
            output_dir=out_dir,
            config=self.config,
            retry_failed_only=retry_failed_only,
            source_root=in_dir,
            archive_enabled=archive_on,
            history_store=self.history_store,
            parent=self,
        )
        self.worker.log_message.connect(self._append_log)
        self.worker.record_updated.connect(self._on_record_updated)
        self.worker.progress_updated.connect(self._on_progress_updated)
        self.worker.captcha_required.connect(self._on_captcha_required)
        self.worker.finished_all.connect(self._on_finished_all)
        self.worker.fatal_error.connect(self._on_fatal_error)
        self.worker.busy_state_changed.connect(self._on_busy_state_changed)
        self.worker.start()

    def _stop_verify(self) -> None:
        if self.worker and self.worker.isRunning():
            self._append_log("正在停止查验任务，请稍候...")
            self.worker.request_stop()

    def _set_busy_ui(self, remaining: Optional[int]) -> None:
        if remaining is not None and remaining > 0:
            self.lbl_busy_badge.setText(
                f"网页繁忙：固定等待 90s（剩余 {remaining}s，可随时停止）"
            )
            self.busy_wrap.setVisible(True)
        else:
            self.busy_wrap.setVisible(False)

    def _on_busy_state_changed(self, row: int, remaining: int) -> None:
        self._set_busy_ui(remaining if remaining > 0 else None)
        if remaining > 0 and 0 <= row < len(self.records):
            rec = self.records[row]
            rec.extra["busy_waiting"] = True
        elif remaining <= 0 and 0 <= row < len(self.records):
            self.records[row].extra["busy_waiting"] = False

    def _on_record_updated(self, row: int, rec: InvoiceRecord) -> None:
        self._update_table_row(row, rec)
        self._update_stats()

    def _on_progress_updated(self, done: int, total: int) -> None:
        if total > 0:
            pct = int(done * 100 / total)
            self.progress.setValue(pct)
            self.lbl_pct.setText(f"{pct}%")

    def _on_captcha_required(self, img_bytes: bytes, prompt_text: str, file_name: str) -> None:
        dlg = CaptchaDialog(img_bytes, prompt_text, file_name, parent=self)
        dlg.exec()
        if self.worker:
            self.worker.provide_manual_captcha(dlg.action, dlg.code)

    def _on_finished_all(self, excel_path: str) -> None:
        self._set_running_ui(False)
        self._set_busy_ui(None)
        self._render_table()
        self._update_stats()
        self.progress.setValue(100)
        self.lbl_pct.setText("100%")

        total = len(self.records)
        success = sum(1 for r in self.records if r.status in TERMINAL_SUCCESS_STATUSES)
        failed = sum(1 for r in self.records if r.status in FAILED_STATUSES)
        skipped = sum(
            1 for r in self.records if r.status in SKIPPED_STATUSES or r.status in NON_INVOICE_STATUSES
        )
        total_elapsed = sum(max(0.0, float(r.elapsed_sec or 0.0)) for r in self.records)
        summary_lines = [
            f"总计 {total} 张 ｜ 成功 {success} 张 ｜ 失败 {failed} 张 ｜ 跳过 {skipped} 张 ｜ "
            f"总用时 {format_total_time(total_elapsed)}"
        ]
        archive_dir = ""
        if self.chk_archive.isChecked():
            archived = sum(1 for r in self.records if r.extra.get("archived"))
            pending_check = sum(1 for r in self.records if r.extra.get("archive_pending_check"))
            summary_lines.append(
                f"已改名归档 {archived} 张（其中待核对 {pending_check} 张，原发票保持不动）"
            )
            archive_dir = str(Path(self._output_dir()) / ARCHIVE_ROOT_NAME)
        else:
            summary_lines.append("未勾选一键改名归档：查验结果 PDF 已归入「查验结果PDF」子文件夹")

        dlg = DoneDialog(
            summary_lines,
            excel_path=excel_path,
            archive_dir=archive_dir,
            parent=self,
        )
        dlg.exec()

    def _on_fatal_error(self, err_msg: str) -> None:
        self._set_running_ui(False)
        self._set_busy_ui(None)
        self._append_log(f"[严重错误] {err_msg}")
        QMessageBox.critical(self, "运行出错", err_msg)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._welcome_notice_checked:
            self._welcome_notice_checked = True
            QTimer.singleShot(0, self._maybe_show_welcome_notice)

    def _maybe_show_welcome_notice(self) -> None:
        if not self.isVisible():
            return
        show_welcome_notice_if_needed(self)

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.config, parent=self)
        if dlg.exec():
            self.config = dlg.config
            save_config(self.config)
            if dlg.last_conn_ok is True:
                ms = dlg.last_conn_latency_ms or 0
                self.llm_conn_badge_text = f"已连通 {ms}ms"
            elif dlg.last_conn_ok is False:
                self.llm_conn_badge_text = "连接异常"
            self._sync_mode_cards_from_config()
            self._append_log("设置已保存。")
