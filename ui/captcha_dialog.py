from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)


class CaptchaDialog(QDialog):
    """人工兜底验证码输入弹窗：显示放大后的验证码图与颜色要求提示。"""

    def __init__(self, img_bytes: bytes, prompt_text: str, file_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("人工验证码兜底")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setMinimumWidth(400)

        self.action: str = "skip"
        self.code: str = ""

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        lbl_file = QLabel(f"当前发票：{file_name}")
        lbl_file.setStyleSheet("font-weight: 700; color: #1E3A8A;")
        layout.addWidget(lbl_file)

        prompt_display = prompt_text or "请查看下图并输入验证码字符"
        lbl_prompt = QLabel(f"页面提示：{prompt_display}")
        lbl_prompt.setStyleSheet(
            "background-color: #FFFBEB; color: #92400E; padding: 8px 10px; "
            "border: 1px solid #FDE68A; border-radius: 8px; font-weight: 600;"
        )
        lbl_prompt.setWordWrap(True)
        layout.addWidget(lbl_prompt)

        lbl_img = QLabel()
        lbl_img.setAlignment(Qt.AlignCenter)
        lbl_img.setStyleSheet(
            "border: 1px solid #CBD5E1; border-radius: 8px; background: #FFFFFF; padding: 8px;"
        )
        pix = QPixmap()
        pix.loadFromData(img_bytes)
        if not pix.isNull():
            scaled = pix.scaledToHeight(90, Qt.SmoothTransformation)
            lbl_img.setPixmap(scaled)
        else:
            lbl_img.setText("验证码图片加载失败，请点击换一张")
        layout.addWidget(lbl_img)

        self.edit_code = QLineEdit()
        self.edit_code.setPlaceholderText("请输入验证码后按回车提交...")
        self.edit_code.setStyleSheet("font-size: 16px; padding: 8px 10px;")
        self.edit_code.returnPressed.connect(self._on_submit)
        layout.addWidget(self.edit_code)

        btn_row = QHBoxLayout()
        btn_refresh = QPushButton("换一张")
        btn_skip = QPushButton("跳过此发票")
        btn_submit = QPushButton("确认提交")
        btn_submit.setObjectName("PrimaryBtn")
        btn_submit.setDefault(True)

        btn_refresh.clicked.connect(self._on_refresh)
        btn_skip.clicked.connect(self._on_skip)
        btn_submit.clicked.connect(self._on_submit)

        btn_row.addWidget(btn_refresh)
        btn_row.addWidget(btn_skip)
        btn_row.addStretch()
        btn_row.addWidget(btn_submit)
        layout.addLayout(btn_row)

        self.edit_code.setFocus()

    def _on_submit(self) -> None:
        text = self.edit_code.text().strip()
        if not text:
            self.edit_code.setFocus()
            return
        self.action = "submit"
        self.code = text
        self.accept()

    def _on_refresh(self) -> None:
        self.action = "refresh"
        self.code = ""
        self.accept()

    def _on_skip(self) -> None:
        self.action = "skip"
        self.code = ""
        self.reject()
