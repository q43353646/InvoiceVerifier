from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.branding import asset_path, load_hidpi_pixmap, make_app_icon

_PILL_STYLES = {
    "success": "background-color:#DCFCE7; color:#16A34A; border:1px solid #BBF7D0;",
    "amber": "background-color:#FEF3C7; color:#D97706; border:1px solid #FDE68A;",
    "fail": "background-color:#FEE2E2; color:#DC2626; border:1px solid #FECACA;",
    "pending": "background-color:#F1F5F9; color:#64748B; border:1px solid #E2E8F0;",
    "neutral": "background-color:#F1F5F9; color:#64748B; border:1px solid #CBD5E1;",
    "running": "background-color:#E0F2FE; color:#0284C7; border:1px solid #BAE6FD;",
    # 表格「填入方式」小标签：导入（蓝底）/ 填写（浅灰底）
    "import": "background-color:#DBEAFE; color:#1D4ED8; border:1px solid #BFDBFE;",
    "form": "background-color:#F1F5F9; color:#475569; border:1px solid #E2E8F0;",
    "none": "background-color:transparent; color:#94A3B8; border:1px solid transparent;",
}


class MethodTag(QLabel):
    """表格「填入方式」列的小号彩色圆角标签：导入（蓝底）/ 填写（浅灰底）。"""

    def __init__(self, text: str = "", variant: str = "none", parent=None) -> None:
        super().__init__(text, parent)
        self.setObjectName("MethodTag")
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.set_state(text, variant)

    def set_state(self, text: str, variant: str) -> None:
        self.setText(text)
        base = (
            "border-radius:8px; padding:1px 8px; font-size:11px; "
            "font-weight:600; "
        )
        self.setStyleSheet(f"QLabel#MethodTag {{ {base}{_PILL_STYLES.get(variant, _PILL_STYLES['none'])} }}")


class StatusPill(QLabel):
    """表格「当前状态」列使用的彩色圆角胶囊徽章。"""

    def __init__(self, text: str = "", variant: str = "pending", parent=None) -> None:
        super().__init__(text, parent)
        self.setObjectName("StatusPill")
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.set_state(text, variant)

    def set_state(self, text: str, variant: str) -> None:
        self.setText(text)
        base = (
            "border-radius:10px; padding:3px 10px; font-size:11.5px; "
            "font-weight:600; "
        )
        self.setStyleSheet(f"QLabel#StatusPill {{ {base}{_PILL_STYLES.get(variant, _PILL_STYLES['pending'])} }}")


def wrap_pill_widget(pill: QLabel) -> QWidget:
    holder = QWidget()
    holder.setStyleSheet(".QWidget { background: transparent; }")
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addStretch(1)
    lay.addWidget(pill)
    lay.addStretch(1)
    return holder


class EmptyStateOverlay(QWidget):
    """表格空状态：居中显示绿衣服小人 + 引导文案（不遮挡表头，数据出现后自动隐藏）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("EmptyStateOverlay")
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setStyleSheet("background: transparent;")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 8, 16, 16)
        lay.setSpacing(8)
        lay.addStretch(1)

        self.lbl_mascot = QLabel()
        self.lbl_mascot.setAlignment(Qt.AlignCenter)
        self.lbl_mascot.setStyleSheet("background: transparent;")
        self.lbl_mascot.setScaledContents(False)
        pix = load_hidpi_pixmap(asset_path("mascot_empty.png"), 150, self)
        if not pix.isNull():
            self.lbl_mascot.setPixmap(pix)
        lay.addWidget(self.lbl_mascot)

        self.lbl_text = QLabel("请选择发票文件夹，点击「1. 扫描解析发票」开始")
        self.lbl_text.setAlignment(Qt.AlignCenter)
        self.lbl_text.setStyleSheet(
            "color:#64748B; font-size:13px; background: transparent;"
        )
        lay.addWidget(self.lbl_text)
        lay.addStretch(1)


class DoneDialog(QDialog):
    """全部发票查验完成弹窗：左侧绿衣服小人，右侧完成统计摘要。"""

    def __init__(
        self,
        summary_lines: list[str],
        excel_path: str = "",
        archive_dir: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("查验完成")
        self.setWindowIcon(make_app_icon())
        self.setFixedWidth(600)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(14)

        body = QHBoxLayout()
        body.setSpacing(16)

        lbl_mascot = QLabel()
        lbl_mascot.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        lbl_mascot.setStyleSheet("background: transparent;")
        lbl_mascot.setScaledContents(False)
        pix = load_hidpi_pixmap(asset_path("mascot_done.png"), 96, self)
        if not pix.isNull():
            lbl_mascot.setPixmap(pix)
            done_dpr = pix.devicePixelRatio() or 1.0
            logical_w = max(1, int(round(pix.width() / done_dpr)))
            lbl_mascot.setFixedWidth(max(logical_w, 96))
        body.addWidget(lbl_mascot, 0, Qt.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(8)
        lbl_title = QLabel("全部发票查验完成")
        lbl_title.setObjectName("DoneTitle")
        text_col.addWidget(lbl_title)

        lbl_summary = QLabel("\n".join(summary_lines))
        lbl_summary.setObjectName("DoneSummary")
        lbl_summary.setWordWrap(True)
        lbl_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        text_col.addWidget(lbl_summary)

        if archive_dir:
            lbl_archive = QLabel(f"归档目录：{archive_dir}")
            lbl_archive.setObjectName("DonePath")
            lbl_archive.setWordWrap(True)
            lbl_archive.setTextInteractionFlags(Qt.TextSelectableByMouse)
            text_col.addWidget(lbl_archive)

        if excel_path:
            lbl_excel = QLabel(f"汇总台账：{excel_path}")
            lbl_excel.setObjectName("DonePath")
            lbl_excel.setWordWrap(True)
            lbl_excel.setTextInteractionFlags(Qt.TextSelectableByMouse)
            text_col.addWidget(lbl_excel)

        text_col.addStretch(1)
        body.addLayout(text_col, 1)
        root.addLayout(body)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_ok = QPushButton("确定")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.setDefault(True)
        btn_ok.setMinimumWidth(96)
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_ok)
        root.addLayout(btn_row)
