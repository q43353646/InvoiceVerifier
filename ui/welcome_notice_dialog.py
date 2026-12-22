from __future__ import annotations

import getpass
import hashlib
import sys
import uuid
from typing import Optional

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.branding import asset_path, load_hidpi_pixmap

REPO_URL = "https://github.com/q43353646/InvoiceVerifier"
NOTICE_SETTINGS_ORG = "InvoiceVerifier"
NOTICE_SETTINGS_APP = "OpenSourceNotice"
NOTICE_ACK_KEY = "ack_token"
NOTICE_SALT = "InvoiceVerifier_Notice_v1"

_GITHUB_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="48" height="48">'
    b'<path fill="#0F172A" d="M12 0.5C5.65 0.5 0.5 5.65 0.5 12c0 5.08 3.29 9.39 7.86 10.91'
    b'.58.11.79-.25.79-.56 0-.28-.01-1.02-.02-2-3.2.7-3.88-1.54-3.88-1.54-.52-1.33-1.28-1.69-1.28-1.69'
    b'-1.05-.72.08-.7.08-.7 1.16.08 1.77 1.19 1.77 1.19 1.03 1.77 2.71 1.26 3.37.96.1-.75.4-1.26.73-1.55'
    b'-2.55-.29-5.24-1.28-5.24-5.69 0-1.26.45-2.28 1.19-3.09-.12-.29-.52-1.47.11-3.06 0 0 .97-.31 3.18 1.18'
    b'.92-.26 1.91-.39 2.89-.39.98 0 1.97.13 2.89.39 2.21-1.49 3.18-1.18 3.18-1.18.63 1.59.23 2.77.11 3.06'
    b'.74.81 1.19 1.83 1.19 3.09 0 4.42-2.69 5.39-5.26 5.68.41.36.78 1.06.78 2.14 0 1.55-.01 2.8-.01 3.18'
    b' 0 .31.21.68.8.56C20.21 21.39 23.5 17.08 23.5 12 23.5 5.65 18.35 0.5 12 0.5z"/>'
    b"</svg>"
)


def get_machine_guid() -> str:
    """读取本机 Windows Cryptography MachineGuid（只读，无需管理员）；失败或非 Windows 降级为 uuid.getnode()。"""
    if sys.platform.startswith("win"):
        try:
            import winreg

            access = winreg.KEY_READ
            if hasattr(winreg, "KEY_WOW64_64KEY"):
                access |= winreg.KEY_WOW64_64KEY
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                access,
            ) as key:
                value, _ = winreg.QueryValueEx(key, "MachineGuid")
                guid = str(value or "").strip()
                if guid:
                    return guid
        except Exception:
            pass
    return str(uuid.getnode())


def compute_notice_ack_token(
    machine_guid: Optional[str] = None,
    username: Optional[str] = None,
    salt: str = NOTICE_SALT,
) -> str:
    """基于本机环境特征生成防迁移确认哈希（SHA-256）。"""
    guid = (machine_guid if machine_guid is not None else get_machine_guid()).strip()
    if username is not None:
        user = username
    else:
        try:
            user = getpass.getuser()
        except Exception:
            user = "unknown"
    raw = f"{guid}:{user}:{salt}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_welcome_notice_acknowledged(
    org_name: str = NOTICE_SETTINGS_ORG,
    app_name: str = NOTICE_SETTINGS_APP,
) -> bool:
    """校验本机注册表（QSettings）是否已记录与当前机器匹配的确认哈希。"""
    try:
        settings = QSettings(org_name, app_name)
        stored = str(settings.value(NOTICE_ACK_KEY, "") or "").strip()
        return bool(stored) and stored == compute_notice_ack_token()
    except Exception:
        return False


def mark_welcome_notice_acknowledged(
    org_name: str = NOTICE_SETTINGS_ORG,
    app_name: str = NOTICE_SETTINGS_APP,
) -> str:
    """将当前机器特征哈希写入本机注册表（严禁写入 config.yaml）。"""
    token = compute_notice_ack_token()
    settings = QSettings(org_name, app_name)
    settings.setValue(NOTICE_ACK_KEY, token)
    settings.sync()
    return token


def _make_github_icon_pixmap(logical_size: int = 24, widget: Optional[QWidget] = None) -> QPixmap:
    dpr = 1.0
    try:
        if widget is not None and hasattr(widget, "devicePixelRatioF"):
            d = float(widget.devicePixelRatioF())
            if d > 0:
                dpr = d
    except Exception:
        pass
    px_size = max(16, int(round(logical_size * dpr)))

    pix = QPixmap()
    if pix.loadFromData(_GITHUB_SVG, "SVG") and not pix.isNull():
        scaled = pix.scaled(px_size, px_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        scaled.setDevicePixelRatio(dpr)
        return scaled

    fallback = QPixmap(px_size, px_size)
    fallback.fill(Qt.transparent)
    painter = QPainter(fallback)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#0F172A"))
    painter.drawEllipse(0, 0, px_size, px_size)
    painter.setPen(QColor("#FFFFFF"))
    font = painter.font()
    font.setBold(True)
    font.setPixelSize(max(9, int(px_size * 0.48)))
    painter.setFont(font)
    painter.drawText(fallback.rect(), Qt.AlignCenter, "G")
    painter.end()
    fallback.setDevicePixelRatio(dpr)
    return fallback


class WindowDimOverlay(QWidget):
    """覆盖在主窗口之上的半透明暗色遮罩层，随主窗口尺寸自动同步。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WA_NoSystemBackground, False)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(15, 23, 42, 89))  # rgba(15, 23, 42, 0.35)
        painter.end()

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        if watched is self.parent() and event.type() == QEvent.Resize:
            parent_w = self.parentWidget()
            if parent_w is not None:
                self.setGeometry(parent_w.rect())
        return super().eventFilter(watched, event)

    def detach(self) -> None:
        parent_w = self.parentWidget()
        if parent_w is not None:
            parent_w.removeEventFilter(self)
        self.hide()
        self.deleteLater()


class WelcomeNoticeDialog(QDialog):
    """首次启动开源免费强提示弹窗（Windows 11 Fluent 风格）。"""

    CARD_WIDTH = 480
    SHADOW_MARGIN = 18

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        countdown_seconds: int = 3,
        org_name: str = NOTICE_SETTINGS_ORG,
        app_name: str = NOTICE_SETTINGS_APP,
        mascot_filename: str = "mascot_welcome.png",
        persist_ack: bool = True,
    ) -> None:
        super().__init__(parent)
        self._remaining = max(0, int(countdown_seconds))
        self._acknowledged = False
        self._org_name = org_name
        self._app_name = app_name
        self._mascot_filename = mascot_filename
        self._persist_ack = bool(persist_ack)

        self.setWindowModality(Qt.ApplicationModal)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedWidth(self.CARD_WIDTH + self.SHADOW_MARGIN * 2)

        self._build_ui()

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)

        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(self._reset_copy_button_text)

        self._sync_confirm_button()
        if self._remaining > 0:
            self._countdown_timer.start()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(
            self.SHADOW_MARGIN,
            self.SHADOW_MARGIN,
            self.SHADOW_MARGIN,
            self.SHADOW_MARGIN,
        )
        outer.setSpacing(0)

        card = QFrame()
        card.setObjectName("WelcomeNoticeCard")
        card.setFixedWidth(self.CARD_WIDTH)
        card.setStyleSheet(
            """
            QFrame#WelcomeNoticeCard {
                background-color: #FFFFFF;
                border: 1px solid #E5E7EB;
                border-radius: 16px;
            }
            QFrame#WelcomeHero {
                background: qlineargradient(
                    x1:0, y1:0, x2:0, y2:1,
                    stop:0 #ECFDF5, stop:1 #FFFFFF
                );
                border: none;
                border-top-left-radius: 15px;
                border-top-right-radius: 15px;
            }
            QWidget#WelcomeContent {
                background: transparent;
            }
            QPushButton#WelcomeCloseBtn {
                background-color: rgba(255, 255, 255, 0.78);
                color: #64748B;
                border: 1px solid #E2E8F0;
                border-radius: 14px;
                font-size: 16px;
                font-weight: 600;
                padding: 0px;
            }
            QPushButton#WelcomeCloseBtn:hover {
                background-color: #F1F5F9;
                color: #0F172A;
                border-color: #CBD5E1;
            }
            QLabel#WelcomeBadge {
                background-color: #DCFCE7;
                color: #15803D;
                border: none;
                border-radius: 11px;
                padding: 4px 12px;
                font-size: 12px;
                font-weight: 700;
            }
            QLabel#WelcomeTitle {
                color: #0F172A;
                font-size: 20px;
                font-weight: 700;
                background: transparent;
            }
            QLabel#WelcomeBody {
                color: #475569;
                font-size: 13px;
                background: transparent;
            }
            QFrame#WelcomeRepoCard {
                background-color: #F8FAFC;
                border: 1px solid #E2E8F0;
                border-radius: 10px;
            }
            QLabel#WelcomeRepoSub {
                color: #64748B;
                font-size: 12px;
                background: transparent;
            }
            QLabel#WelcomeRepoUrl {
                color: #2563EB;
                font-size: 12.5px;
                font-weight: 500;
                background: transparent;
            }
            QPushButton#WelcomeCopyBtn {
                background-color: #FFFFFF;
                color: #334155;
                border: 1px solid #CBD5E1;
                border-radius: 6px;
                padding: 3px 10px;
                font-size: 11.5px;
                font-weight: 500;
            }
            QPushButton#WelcomeCopyBtn:hover {
                background-color: #F1F5F9;
                border-color: #94A3B8;
            }
            QPushButton#WelcomeOpenBtn {
                background-color: #EFF6FF;
                color: #2563EB;
                border: 1px solid #BFDBFE;
                border-radius: 6px;
                padding: 3px 10px;
                font-size: 11.5px;
                font-weight: 600;
            }
            QPushButton#WelcomeOpenBtn:hover {
                background-color: #DBEAFE;
                border-color: #93C5FD;
            }
            QPushButton#WelcomeConfirmBtn {
                background-color: #10B981;
                color: #FFFFFF;
                border: none;
                border-radius: 10px;
                font-size: 14px;
                font-weight: 700;
            }
            QPushButton#WelcomeConfirmBtn:hover {
                background-color: #059669;
            }
            QPushButton#WelcomeConfirmBtn:pressed {
                background-color: #047857;
            }
            QPushButton#WelcomeConfirmBtn:disabled {
                background-color: #A7F3D0;
                color: #065F46;
                border: none;
            }
            """
        )

        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(15, 23, 42, 46))
        card.setGraphicsEffect(shadow)

        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 22)
        card_layout.setSpacing(0)

        # 1. 顶部视觉区（浅薄荷绿 -> 纯白垂直渐变 + 右上角手动关闭按钮 + 吉祥物 PNG）
        hero = QFrame()
        hero.setObjectName("WelcomeHero")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(14, 12, 14, 6)
        hero_layout.setSpacing(0)

        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.addStretch(1)
        self.btn_close = QPushButton("×")
        self.btn_close.setObjectName("WelcomeCloseBtn")
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setToolTip("关闭窗口")
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self._on_manual_close)
        top_bar.addWidget(self.btn_close)
        hero_layout.addLayout(top_bar)

        self.lbl_mascot = QLabel()
        self.lbl_mascot.setAlignment(Qt.AlignCenter)
        self.lbl_mascot.setStyleSheet("background: transparent;")
        pix = load_hidpi_pixmap(asset_path(self._mascot_filename), 136, self)
        if not pix.isNull():
            hero.setFixedHeight(180)
            self.lbl_mascot.setPixmap(pix)
            hero_layout.addWidget(self.lbl_mascot, alignment=Qt.AlignCenter)
        else:
            hero.setFixedHeight(46)
            self.lbl_mascot.hide()
        card_layout.addWidget(hero)

        # 2. 主体内容区（用 objectName 限定透明，避免子控件背景被通配规则覆盖）
        content = QWidget()
        content.setObjectName("WelcomeContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(24, 6, 24, 0)
        content_layout.setSpacing(10)

        # 状态徽章
        self.lbl_badge = QLabel("开源免费 · 谨防倒卖")
        self.lbl_badge.setObjectName("WelcomeBadge")
        self.lbl_badge.setAlignment(Qt.AlignCenter)
        content_layout.addWidget(self.lbl_badge, alignment=Qt.AlignHCenter)

        # 主标题
        self.lbl_title = QLabel("欢迎使用发票自动查验工具")
        self.lbl_title.setObjectName("WelcomeTitle")
        self.lbl_title.setAlignment(Qt.AlignCenter)
        content_layout.addWidget(self.lbl_title)

        # 声明正文（行高 1.6、居中自动换行）
        self.lbl_body = QLabel(
            '<div style="line-height: 160%; text-align: center;">'
            "本工具完全开源免费，不以任何形式收取费用。<br>"
            "如您通过付费渠道获取，请立即申请退款并谨防受骗。"
            "</div>"
        )
        self.lbl_body.setObjectName("WelcomeBody")
        self.lbl_body.setTextFormat(Qt.RichText)
        self.lbl_body.setWordWrap(True)
        self.lbl_body.setAlignment(Qt.AlignCenter)
        content_layout.addWidget(self.lbl_body)

        content_layout.addSpacing(4)

        # 3. GitHub 仓库信息卡（首行图标+副标签+双按钮，次行完整单行 URL 防截断）
        repo_card = QFrame()
        repo_card.setObjectName("WelcomeRepoCard")
        repo_vbox = QVBoxLayout(repo_card)
        repo_vbox.setContentsMargins(14, 12, 14, 12)
        repo_vbox.setSpacing(8)

        repo_top = QHBoxLayout()
        repo_top.setContentsMargins(0, 0, 0, 0)
        repo_top.setSpacing(8)

        lbl_gh_icon = QLabel()
        lbl_gh_icon.setStyleSheet("background: transparent;")
        lbl_gh_icon.setPixmap(_make_github_icon_pixmap(20, self))
        lbl_gh_icon.setFixedSize(22, 22)
        lbl_gh_icon.setAlignment(Qt.AlignCenter)
        repo_top.addWidget(lbl_gh_icon, alignment=Qt.AlignVCenter)

        lbl_repo_sub = QLabel("GitHub 官方开源仓库")
        lbl_repo_sub.setObjectName("WelcomeRepoSub")
        repo_top.addWidget(lbl_repo_sub, alignment=Qt.AlignVCenter)
        repo_top.addStretch(1)

        self.btn_copy = QPushButton("复制地址")
        self.btn_copy.setObjectName("WelcomeCopyBtn")
        self.btn_copy.setFixedHeight(26)
        self.btn_copy.setMinimumWidth(72)
        self.btn_copy.setCursor(Qt.PointingHandCursor)
        self.btn_copy.clicked.connect(self._on_copy_url)

        self.btn_open = QPushButton("前往仓库")
        self.btn_open.setObjectName("WelcomeOpenBtn")
        self.btn_open.setFixedHeight(26)
        self.btn_open.setMinimumWidth(72)
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.clicked.connect(self._on_open_repo)

        repo_top.addWidget(self.btn_copy)
        repo_top.addWidget(self.btn_open)
        repo_vbox.addLayout(repo_top)

        self.lbl_repo_url = QLabel(REPO_URL)
        self.lbl_repo_url.setObjectName("WelcomeRepoUrl")
        self.lbl_repo_url.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_repo_url.setCursor(Qt.IBeamCursor)
        repo_vbox.addWidget(self.lbl_repo_url)

        content_layout.addWidget(repo_card)
        content_layout.addSpacing(8)

        # 4. 底部全宽主确认按钮
        self.btn_confirm = QPushButton()
        self.btn_confirm.setObjectName("WelcomeConfirmBtn")
        self.btn_confirm.setFixedHeight(42)
        self.btn_confirm.setCursor(Qt.PointingHandCursor)
        self.btn_confirm.clicked.connect(self._on_confirm_clicked)
        content_layout.addWidget(self.btn_confirm)

        card_layout.addWidget(content)
        outer.addWidget(card)
        self.adjustSize()

    def _sync_confirm_button(self) -> None:
        if self._remaining > 0:
            self.btn_confirm.setEnabled(False)
            self.btn_confirm.setText(f"我已知晓，开始使用 ({self._remaining}s)")
        else:
            self.btn_confirm.setEnabled(True)
            self.btn_confirm.setText("我已知晓，开始使用")

    def _on_countdown_tick(self) -> None:
        if self._remaining > 0:
            self._remaining -= 1
        if self._remaining <= 0:
            self._countdown_timer.stop()
        self._sync_confirm_button()

    def _on_copy_url(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(REPO_URL)
        self.btn_copy.setText("已复制 ✓")
        self._copy_reset_timer.start()

    def _reset_copy_button_text(self) -> None:
        self.btn_copy.setText("复制地址")

    def _on_open_repo(self) -> None:
        QDesktopServices.openUrl(QUrl(REPO_URL))

    def _on_confirm_clicked(self) -> None:
        if self._remaining > 0:
            return
        if self._persist_ack:
            mark_welcome_notice_acknowledged(org_name=self._org_name, app_name=self._app_name)
        self._acknowledged = True
        self._countdown_timer.stop()
        self._copy_reset_timer.stop()
        self.accept()

    def _on_manual_close(self) -> None:
        """支持右上角「×」或 Esc 手动关闭；倒计时已结束则视为已阅并记录，否则仅本次关闭。"""
        if self._remaining <= 0 and self._persist_ack:
            mark_welcome_notice_acknowledged(org_name=self._org_name, app_name=self._app_name)
            self._acknowledged = True
        self._countdown_timer.stop()
        self._copy_reset_timer.stop()
        self.reject()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._countdown_timer.stop()
        self._copy_reset_timer.stop()
        super().closeEvent(event)


def show_welcome_notice_if_needed(
    parent: QWidget,
    *,
    countdown_seconds: int = 3,
    org_name: str = NOTICE_SETTINGS_ORG,
    app_name: str = NOTICE_SETTINGS_APP,
) -> bool:
    """
    校验首次启动开源声明是否已在当前机器确认；未确认时在主窗口叠半透明暗色遮罩并弹出声明窗口。
    返回 True 表示本次弹出了弹窗，False 表示已确认跳过。
    """
    if is_welcome_notice_acknowledged(org_name=org_name, app_name=app_name):
        return False

    overlay = WindowDimOverlay(parent)
    overlay.show()
    overlay.raise_()
    try:
        dlg = WelcomeNoticeDialog(
            parent,
            countdown_seconds=countdown_seconds,
            org_name=org_name,
            app_name=app_name,
        )
        parent_center = parent.frameGeometry().center()
        dlg_rect = dlg.frameGeometry()
        dlg_rect.moveCenter(parent_center)
        dlg.move(dlg_rect.topLeft())
        dlg.exec()
    finally:
        overlay.detach()
    return True


def show_welcome_notice_preview(parent: QWidget) -> None:
    """主动查看开源声明弹窗（免 3 秒倒计时，可随时关闭，不修改注册表）。"""
    overlay = WindowDimOverlay(parent)
    overlay.show()
    overlay.raise_()
    try:
        dlg = WelcomeNoticeDialog(
            parent,
            countdown_seconds=0,
            persist_ack=False,
        )
        parent_center = parent.frameGeometry().center()
        dlg_rect = dlg.frameGeometry()
        dlg_rect.moveCenter(parent_center)
        dlg.move(dlg_rect.topLeft())
        dlg.exec()
    finally:
        overlay.detach()
