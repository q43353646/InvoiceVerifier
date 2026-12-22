from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

FLUENT_QSS = """
/* 国家税务局发票自动查验工具 v1.4.0 - Windows 11 浅色 Fluent 卡片风 */
QMainWindow, QDialog {
    background-color: #F3F6FB;
    font-family: "Microsoft YaHei", "Microsoft YaHei UI", "PingFang SC", sans-serif;
    font-size: 13px;
    color: #0F172A;
}

QWidget#CentralWidget {
    background-color: #F3F6FB;
}

/* 通用白色圆角卡片 */
QFrame#Card {
    background-color: #FFFFFF;
    border: 1px solid #E5EAF2;
    border-radius: 12px;
}

QFrame#ToolbarCard {
    background-color: #FFFFFF;
    border: 1px solid #E5EAF2;
    border-radius: 12px;
}

/* 顶部工具名称与介绍卡片 */
QFrame#HeaderCard {
    background-color: #FFFFFF;
    border: 1px solid #E5EAF2;
    border-radius: 12px;
}

QLabel#AppHeaderTitle {
    font-size: 16px;
    font-weight: 700;
    color: #0F172A;
}

QLabel#VersionBadge {
    background-color: #E0F2FE;
    color: #0284C7;
    border: 1px solid #BAE6FD;
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}

QLabel#AppHeaderDesc {
    font-size: 11.5px;
    color: #64748B;
}

QLabel#AppHeaderNote {
    font-size: 11px;
    color: #8A725A;
}

QLabel#CardTitle {
    font-size: 13px;
    font-weight: 700;
    color: #1E293B;
}

QLabel#MutedHint {
    font-size: 11.5px;
    color: #64748B;
}

QLabel#RuleHint {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    padding: 7px 10px;
    color: #475569;
    font-size: 12px;
}

/* 分组框（设置弹窗） */
QGroupBox {
    background-color: #FFFFFF;
    border: 1px solid #E5EAF2;
    border-radius: 10px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 700;
    color: #1E293B;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 6px;
    background-color: #F3F6FB;
    color: #1E293B;
}

/* 输入框与下拉框 */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 5px 9px;
    color: #0F172A;
    min-height: 18px;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus {
    border: 1.5px solid #1E88E5;
}

QDateEdit:disabled {
    background-color: #F8FAFC;
    color: #94A3B8;
    border-color: #E2E8F0;
}

QDateEdit#FluentDateEdit {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 4px 8px;
    color: #0F172A;
    font-size: 12.5px;
    min-height: 20px;
}

QDateEdit#FluentDateEdit:hover {
    border-color: #94A3B8;
}

QDateEdit#FluentDateEdit:focus {
    border: 1.5px solid #10B981;
}

QDateEdit#FluentDateEdit::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    background: transparent;
}

/* 全局浅色 Fluent 悬浮提示框（彻底修复 Windows 深色模式下 Tooltip 变黑方框） */
QToolTip {
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 6px 10px;
    font-family: "Microsoft YaHei", "Microsoft YaHei UI", sans-serif;
    font-size: 12px;
}

/* 现代浅色 Fluent 弹出日历 */
QCalendarWidget#FluentCalendar {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 12px;
}

QCalendarWidget#FluentCalendar QWidget#qt_calendar_navigationbar {
    background-color: #F8FAFC;
    border-bottom: 1px solid #E2E8F0;
    min-height: 36px;
    padding: 2px 6px;
}

QCalendarWidget#FluentCalendar QToolButton {
    background-color: transparent;
    color: #0F172A;
    border: none;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 13px;
    font-weight: 600;
}

QCalendarWidget#FluentCalendar QToolButton:hover {
    background-color: #ECFDF5;
    color: #059669;
}

QCalendarWidget#FluentCalendar QToolButton#qt_calendar_prevmonth,
QCalendarWidget#FluentCalendar QToolButton#qt_calendar_nextmonth {
    font-size: 18px;
    font-weight: 700;
    min-width: 26px;
    padding: 0px 4px;
    color: #475569;
}

QCalendarWidget#FluentCalendar QToolButton::menu-indicator {
    image: none;
    width: 0px;
}

QCalendarWidget#FluentCalendar QSpinBox {
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 2px 6px;
    font-size: 12.5px;
    font-weight: 600;
    selection-background-color: #DCFCE7;
    selection-color: #065F46;
}

QCalendarWidget#FluentCalendar QMenu {
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 4px;
}

QCalendarWidget#FluentCalendar QMenu::item {
    padding: 5px 14px;
    border-radius: 4px;
}

QCalendarWidget#FluentCalendar QMenu::item:selected {
    background-color: #ECFDF5;
    color: #059669;
}

QCalendarWidget#FluentCalendar QAbstractItemView:enabled {
    background-color: #FFFFFF;
    color: #1E293B;
    font-size: 12.5px;
    outline: 0;
    selection-background-color: #10B981;
    selection-color: #FFFFFF;
}

QCalendarWidget#FluentCalendar QAbstractItemView:disabled {
    color: #CBD5E1;
}

QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border: 1.5px solid #94A3B8;
    border-radius: 4px;
    background-color: #FFFFFF;
}

QCheckBox::indicator:hover {
    border-color: #10B981;
}

QCheckBox::indicator:checked {
    background-color: #10B981;
    border: 1.5px solid #059669;
}

QLineEdit:read-only, QLineEdit#DirLockEdit {
    background-color: #F1F5F9;
    border: 1px solid #E2E8F0;
    color: #64748B;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

/* 通用按钮 */
QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 6px 14px;
    color: #334155;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #F1F5F9;
    border-color: #94A3B8;
}

QPushButton:pressed {
    background-color: #E2E8F0;
}

QPushButton:disabled {
    background-color: #F8FAFC;
    color: #94A3B8;
    border-color: #E2E8F0;
}

/* 主操作按钮：蓝青渐变 */
QPushButton#PrimaryBtn {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1E88E5, stop:1 #0EA5E9);
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 7px 16px;
    font-weight: 600;
}

QPushButton#PrimaryBtn:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1976D2, stop:1 #0284C7);
}

QPushButton#PrimaryBtn:disabled {
    background-color: #BFDBFE;
    color: #EFF6FF;
}

/* 扫描按钮：蓝描边 */
QPushButton#ScanBtn {
    background-color: #FFFFFF;
    color: #1E88E5;
    border: 1px solid #60A5FA;
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton#ScanBtn:hover {
    background-color: #EFF6FF;
    border-color: #1E88E5;
}

QPushButton#ScanBtn:disabled {
    background-color: #F8FAFC;
    color: #94A3B8;
    border-color: #E2E8F0;
}

/* 重跑失败：柔和琥珀黄 */
QPushButton#RetryBtn {
    background-color: #FFFBEB;
    color: #B45309;
    border: 1px solid #FDE68A;
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton#RetryBtn:hover {
    background-color: #FEF3C7;
}

QPushButton#RetryBtn:disabled {
    background-color: #F8FAFC;
    color: #94A3B8;
    border-color: #E2E8F0;
}

/* 停止按钮 */
QPushButton#StopBtn {
    background-color: #FFF1F2;
    color: #BE123C;
    border: 1px solid #FECDD3;
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton#StopBtn:hover {
    background-color: #FFE4E6;
}

QPushButton#StopBtn:disabled {
    background-color: #F8FAFC;
    color: #94A3B8;
    border-color: #E2E8F0;
}

/* 连接测试按钮 */
QPushButton#TestConnBtn {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1E88E5, stop:1 #0EA5E9);
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 7px 16px;
    font-weight: 600;
}

QPushButton#TestConnBtn:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1976D2, stop:1 #0284C7);
}

QPushButton#TestConnBtn:disabled {
    background-color: #BFDBFE;
    color: #EFF6FF;
}

/* 小号次要按钮 */
QPushButton#PresetBtn {
    background-color: #F8FAFC;
    color: #475569;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 11.5px;
    font-weight: 500;
}

QPushButton#PresetBtn:hover {
    background-color: #EFF6FF;
    color: #1E88E5;
    border-color: #93C5FD;
}

/* 首页验证码识别方式卡片 */
QPushButton#ModeCard {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    padding: 0px;
    text-align: left;
    color: #334155;
    font-weight: 500;
}

QPushButton#ModeCard:hover {
    background-color: #F1F5F9;
    border-color: #CBD5E1;
}

QPushButton#ModeCard:checked {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #EFF6FF, stop:1 #ECFEFF);
    border: 1.5px solid #1E88E5;
    color: #0C4A6E;
    font-weight: 600;
}

QPushButton#ModePillManual {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 12px;
    padding: 4px 12px;
    font-size: 11.5px;
    color: #475569;
    font-weight: 500;
}

QPushButton#ModePillManual:hover {
    background-color: #F1F5F9;
}

QPushButton#ModePillManual:checked {
    background-color: #FFFBEB;
    border: 1.5px solid #D97706;
    color: #92400E;
    font-weight: 600;
}

/* 状态筛选胶囊组 */
QWidget#FilterGroup {
    background-color: #F1F5F9;
    border-radius: 10px;
}

QPushButton#FilterPill {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    color: #64748B;
}

QPushButton#FilterPill:hover {
    color: #0F172A;
    background-color: #E2E8F0;
}

QPushButton#FilterPill:checked {
    background-color: #FFFFFF;
    color: #0F172A;
    font-weight: 600;
    border: 1px solid #E2E8F0;
}

/* 问号提示圆点 */
QLabel#HelpDot {
    background-color: #F1F5F9;
    border: 1px solid #CBD5E1;
    border-radius: 9px;
    color: #64748B;
    font-size: 11px;
    font-weight: 700;
}

/* 琥珀黄繁忙徽章 */
QLabel#BusyBadge {
    background-color: #FEF3C7;
    border: 1px solid #FDE68A;
    border-radius: 10px;
    color: #D97706;
    font-size: 12px;
    font-weight: 700;
    padding: 4px 10px;
}

/* 提示与连接状态横幅 */
QLabel#LlmTipBanner {
    background-color: #EFF6FF;
    border: 1px solid #BFDBFE;
    border-radius: 8px;
    padding: 8px 10px;
    color: #1E40AF;
    font-weight: 600;
    font-size: 12px;
}

QLabel#ConnStatusIdle {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    padding: 8px 10px;
    color: #64748B;
    font-size: 12px;
}

QLabel#ConnStatusOk {
    background-color: #ECFDF5;
    border: 1px solid #A7F3D0;
    border-radius: 8px;
    padding: 8px 10px;
    color: #15803D;
    font-size: 12px;
}

QLabel#ConnStatusErr {
    background-color: #FFF1F2;
    border: 1px solid #FECDD3;
    border-radius: 8px;
    padding: 8px 10px;
    color: #9F1239;
    font-size: 12px;
}

/* 表格 */
QTableWidget {
    background-color: #FFFFFF;
    alternate-background-color: #FAFBFD;
    border: 1px solid #E5EAF2;
    border-radius: 12px;
    gridline-color: #F1F5F9;
    color: #0F172A;
    selection-background-color: #EFF6FF;
    selection-color: #1E3A8A;
}

QTableWidget::item {
    padding: 6px 8px;
    color: #0F172A;
}

QHeaderView::section {
    background-color: #F8FAFC;
    color: #475569;
    font-weight: 600;
    font-size: 12px;
    padding: 9px 8px;
    border: none;
    border-bottom: 1px solid #E2E8F0;
}

/* 进度条 */
QProgressBar {
    background-color: #E2E8F0;
    border: none;
    border-radius: 5px;
    height: 10px;
    text-align: center;
    color: transparent;
}

QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1E88E5, stop:1 #0EA5E9);
    border-radius: 5px;
}

/* 深色圆角运行日志栏 */
QFrame#LogCard {
    background-color: #1E293B;
    border: 1px solid #0F172A;
    border-radius: 12px;
}

QLabel#LogTitle {
    color: #E2E8F0;
    font-weight: 700;
    font-size: 12px;
}

QPlainTextEdit#LogConsole {
    background-color: transparent;
    color: #CBD5E1;
    border: none;
    font-family: "Consolas", "Cascadia Mono", "Courier New", monospace;
    font-size: 12px;
    padding: 1px 4px;
}

QPushButton#LogActionBtn {
    background-color: #334155;
    color: #CBD5E1;
    border: 1px solid #475569;
    border-radius: 6px;
    padding: 3px 10px;
    font-size: 11.5px;
}

QPushButton#LogActionBtn:hover {
    background-color: #475569;
    color: #FFFFFF;
}

/* 设置页 Tab 切换 */
QTabWidget#ApiSourceTabs::pane {
    border: 1px solid #E5EAF2;
    border-radius: 8px;
    background-color: #FFFFFF;
    padding: 8px 8px 4px 8px;
    top: -1px;
}

QTabWidget#ApiSourceTabs > QTabBar::tab {
    background-color: #F1F5F9;
    color: #475569;
    border: 1px solid #E2E8F0;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    padding: 6px 14px;
    margin-right: 4px;
    font-weight: 600;
}

QTabWidget#ApiSourceTabs > QTabBar::tab:hover {
    background-color: #E2E8F0;
    color: #0F172A;
}

QTabWidget#ApiSourceTabs > QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #1E88E5;
    border-color: #CBD5E1;
}

/* 完成弹窗 */
QLabel#DoneTitle {
    font-size: 16px;
    font-weight: 700;
    color: #0F172A;
}

QLabel#DoneSummary {
    font-size: 13px;
    color: #334155;
    line-height: 1.5;
}

QLabel#DonePath {
    font-size: 11.5px;
    color: #64748B;
}

/* 左侧固定工作台导航栏 */
QFrame#LeftSidebar {
    background-color: #F8FAFC;
    border-right: 1px solid #E5E7EB;
}

QLabel#SidebarBrandTitle {
    font-size: 13.5px;
    font-weight: 700;
    color: #0F172A;
    background: transparent;
}

QLabel#SidebarBrandVer {
    font-size: 11px;
    font-weight: 600;
    color: #059669;
    background: transparent;
}

QPushButton#NavItemBtn {
    background-color: transparent;
    color: #475569;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 8px;
    padding: 10px 12px;
    text-align: left;
    font-size: 13px;
    font-weight: 500;
}

QPushButton#NavItemBtn:hover {
    background-color: #F1F5F9;
    color: #0F172A;
}

QPushButton#NavItemBtn:checked {
    background-color: #ECFDF5;
    color: #059669;
    font-weight: 700;
    border-left: 3px solid #10B981;
}

QPushButton#SidebarFooterLink {
    background-color: transparent;
    color: #64748B;
    border: none;
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 11.5px;
    font-weight: 500;
    text-align: left;
}

QPushButton#SidebarFooterLink:hover {
    background-color: #EFF6FF;
    color: #2563EB;
}

/* 新增页面标题与辅助按钮 */
QLabel#PageTitle {
    font-size: 17px;
    font-weight: 700;
    color: #0F172A;
    background: transparent;
}

QPushButton#HomeStartBtn, QPushButton#EmeraldBtn {
    background-color: #10B981;
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 7px 15px;
    font-weight: 600;
}

QPushButton#HomeStartBtn:hover, QPushButton#EmeraldBtn:hover {
    background-color: #059669;
}

QPushButton#DupToggleBtn {
    background-color: #F8FAFC;
    color: #475569;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#DupToggleBtn:hover {
    background-color: #FFFBEB;
    border-color: #FCD34D;
    color: #B45309;
}

QPushButton#DupToggleBtn:checked {
    background-color: #FEF3C7;
    color: #B45309;
    border: 1.5px solid #F59E0B;
}

QPushButton#InlineLinkBtn {
    background-color: transparent;
    color: #2563EB;
    border: none;
    padding: 0px 2px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#InlineLinkBtn:hover {
    color: #1D4ED8;
    text-decoration: underline;
}

QPushButton#TableLinkBtn {
    background-color: #F8FAFC;
    color: #2563EB;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 600;
}

QPushButton#TableLinkBtn:hover {
    background-color: #EFF6FF;
    border-color: #93C5FD;
}

QPushButton#TableLinkBtn:disabled {
    background-color: #F8FAFC;
    color: #CBD5E1;
    border-color: #F1F5F9;
}

QTextBrowser#ReadmeBrowser {
    background-color: #FFFFFF;
    color: #334155;
    border: none;
}
"""


def apply_fluent_theme(app: QApplication) -> None:
    """应用 Windows 11 浅色 Fluent 风格全局样式表，并锁定浅色调色板以防深色模式下出现白底白字。"""
    app.setStyle("Fusion")

    # Qt 6.5+ 锁定浅色配色方案（避免 Windows 深色模式把默认文本/弹窗变成白字黑框）
    try:
        hints = app.styleHints()
        if hasattr(hints, "setColorScheme") and hasattr(Qt, "ColorScheme"):
            hints.setColorScheme(Qt.ColorScheme.Light)
    except Exception:
        pass

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor("#F3F6FB"))
    palette.setColor(QPalette.WindowText, QColor("#0F172A"))
    palette.setColor(QPalette.Base, QColor("#FFFFFF"))
    palette.setColor(QPalette.AlternateBase, QColor("#FAFBFD"))
    palette.setColor(QPalette.ToolTipBase, QColor("#FFFFFF"))
    palette.setColor(QPalette.ToolTipText, QColor("#0F172A"))
    palette.setColor(QPalette.Text, QColor("#0F172A"))
    palette.setColor(QPalette.Button, QColor("#FFFFFF"))
    palette.setColor(QPalette.ButtonText, QColor("#0F172A"))
    palette.setColor(QPalette.BrightText, QColor("#DC2626"))
    palette.setColor(QPalette.Highlight, QColor("#EFF6FF"))
    palette.setColor(QPalette.HighlightedText, QColor("#1E3A8A"))
    palette.setColor(QPalette.PlaceholderText, QColor("#94A3B8"))
    palette.setColor(QPalette.Link, QColor("#1E88E5"))
    # 禁用态文字颜色也明确指定，防止深色模式反白
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor("#94A3B8"))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#94A3B8"))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#94A3B8"))
    app.setPalette(palette)

    app.setStyleSheet(FLUENT_QSS)
