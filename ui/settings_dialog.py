from __future__ import annotations

import os
import subprocess
import sys
from copy import deepcopy
from typing import Any, Dict, Optional

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.captcha_solver import test_vision_api_connection
from core.config_manager import (
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    DEEPSEEK_PROVIDER,
    DEFAULT_SELECTORS_PATH,
    VISION_PRESET_CUSTOM,
    VISION_PRESET_DEEPSEEK,
    get_vision_preset,
)
from ui.branding import make_app_icon


class LlmConnTestWorker(QThread):
    """非阻塞大模型连通性测试线程，避免点击测试时卡顿界面。"""

    finished_test = Signal(bool, int, str)

    def __init__(
        self,
        provider: str,
        base_url: str,
        api_key: str,
        model: str,
        timeout_sec: int = 12,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.provider = provider
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self.timeout_sec = timeout_sec

    def run(self) -> None:
        ok, latency_ms, msg = test_vision_api_connection(
            provider=self.provider,
            base_url=self.base_url,
            api_key=self.api_key,
            model=self.model,
            timeout_sec=self.timeout_sec,
        )
        self.finished_test.emit(ok, latency_ms, msg)


class SettingsDialog(QDialog):
    """设置面板：ONNX小模型识别，默认 / 视觉大模型 API（DeepSeek Flash 预设 + 自定义 API）、连接测试与防风控限速。"""

    def __init__(self, config: Dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("查验设置")
        self.setWindowIcon(make_app_icon())
        self.setMinimumWidth(600)
        self.config = deepcopy(config)
        self._test_worker: Optional[LlmConnTestWorker] = None
        self.last_conn_ok: Optional[bool] = None
        self.last_conn_latency_ms: Optional[int] = None

        root = QVBoxLayout(self)
        root.setSpacing(8)
        root.setContentsMargins(14, 12, 14, 12)

        # 1. 验证码识别引擎
        cap_group = QGroupBox("验证码识别策略")
        cap_form = QFormLayout(cap_group)
        cap_form.setSpacing(6)

        self.combo_mode = QComboBox()
        self.combo_mode.addItem("ONNX小模型识别，默认", "local_ocr")
        self.combo_mode.addItem("视觉大模型 API 识别（DeepSeek Flash 预设 / 自定义 API）", "vision_api")
        self.combo_mode.addItem("纯人工输入（不自动识别）", "manual_only")

        cap_cfg = self.config.get("captcha", {})
        idx = self.combo_mode.findData(cap_cfg.get("mode", "local_ocr"))
        if idx >= 0:
            self.combo_mode.setCurrentIndex(idx)
        cap_form.addRow("识别模式：", self.combo_mode)

        self.spin_retries = QSpinBox()
        self.spin_retries.setRange(1, 20)
        self.spin_retries.setValue(int(cap_cfg.get("max_auto_retries", 3)))
        cap_form.addRow("自动重试上限（次）：", self.spin_retries)

        root.addWidget(cap_group)

        # 2. 视觉大模型 API 配置（DeepSeek Flash 预设 + 自定义 API，双 Tab，不内置任何密钥）
        self.api_group = QGroupBox("视觉大模型 API 配置")
        api_vbox = QVBoxLayout(self.api_group)
        api_vbox.setSpacing(7)
        api_cfg = cap_cfg.get("vision_api", {}) or {}

        lbl_tip = QLabel("可选备用引擎：填入自己的 API Key 即可使用（不内置任何密钥）")
        lbl_tip.setObjectName("LlmTipBanner")
        lbl_tip.setWordWrap(True)
        api_vbox.addWidget(lbl_tip)

        self.api_tabs = QTabWidget()
        self.api_tabs.setObjectName("ApiSourceTabs")

        # Tab 0：DeepSeek Flash（预设）
        self.preset_panel = QWidget()
        preset_form = QFormLayout(self.preset_panel)
        preset_form.setContentsMargins(4, 6, 4, 4)
        preset_form.setSpacing(7)

        self.edit_preset_base_url = QLineEdit(DEEPSEEK_BASE_URL)
        self.edit_preset_base_url.setReadOnly(True)
        self.edit_preset_base_url.setToolTip("DeepSeek Flash 预设固定接口地址")
        preset_form.addRow("接口地址：", self.edit_preset_base_url)

        self.edit_preset_model = QLineEdit(DEEPSEEK_MODEL)
        self.edit_preset_model.setReadOnly(True)
        self.edit_preset_model.setToolTip("DeepSeek Flash 预设固定模型名称")
        preset_form.addRow("模型名称：", self.edit_preset_model)

        preset_key_row = QHBoxLayout()
        preset_key_row.setSpacing(6)
        self.edit_preset_key = QLineEdit()
        self.edit_preset_key.setEchoMode(QLineEdit.Password)
        self.edit_preset_key.setPlaceholderText("填入你自己的 DeepSeek API Key（sk-...）")
        self.btn_toggle_preset_key = QPushButton("显示")
        self.btn_toggle_preset_key.setFixedWidth(56)
        self.btn_toggle_preset_key.clicked.connect(
            lambda: self._toggle_key_visibility(self.edit_preset_key, self.btn_toggle_preset_key)
        )
        preset_key_row.addWidget(self.edit_preset_key, stretch=1)
        preset_key_row.addWidget(self.btn_toggle_preset_key)
        preset_form.addRow("API Key：", preset_key_row)
        self.api_tabs.addTab(self.preset_panel, "DeepSeek Flash（预设）")

        # Tab 1：自定义 API
        self.custom_panel = QWidget()
        custom_vbox = QVBoxLayout(self.custom_panel)
        custom_vbox.setContentsMargins(4, 6, 4, 4)
        custom_vbox.setSpacing(7)

        api_form = QFormLayout()
        api_form.setSpacing(7)

        self.combo_provider = QComboBox()
        self.combo_provider.addItem("OpenAI 兼容接口（DeepSeek / GLM 等）", "openai_compatible")
        self.combo_provider.addItem("Google Gemini REST API", "gemini")
        self.combo_provider.addItem("Anthropic Claude Vision API", "anthropic")
        p_idx = self.combo_provider.findData(api_cfg.get("provider", "openai_compatible"))
        if p_idx >= 0:
            self.combo_provider.setCurrentIndex(p_idx)
        api_form.addRow("接口协议：", self.combo_provider)

        self.edit_base_url = QLineEdit(str(api_cfg.get("base_url", DEEPSEEK_BASE_URL) or DEEPSEEK_BASE_URL))
        self.edit_base_url.setPlaceholderText(DEEPSEEK_BASE_URL)
        api_form.addRow("Base URL：", self.edit_base_url)

        self.edit_model = QLineEdit(str(api_cfg.get("model", DEEPSEEK_MODEL) or DEEPSEEK_MODEL))
        self.edit_model.setPlaceholderText(DEEPSEEK_MODEL)
        api_form.addRow("模型名称：", self.edit_model)

        custom_key_row = QHBoxLayout()
        custom_key_row.setSpacing(6)
        self.edit_custom_key = QLineEdit()
        self.edit_custom_key.setEchoMode(QLineEdit.Password)
        self.edit_custom_key.setPlaceholderText("填写自定义 API 的 API Key")
        self.btn_toggle_custom_key = QPushButton("显示")
        self.btn_toggle_custom_key.setFixedWidth(56)
        self.btn_toggle_custom_key.clicked.connect(
            lambda: self._toggle_key_visibility(self.edit_custom_key, self.btn_toggle_custom_key)
        )
        custom_key_row.addWidget(self.edit_custom_key, stretch=1)
        custom_key_row.addWidget(self.btn_toggle_custom_key)
        api_form.addRow("API Key：", custom_key_row)

        custom_vbox.addLayout(api_form)
        self.api_tabs.addTab(self.custom_panel, "自定义 API")

        root.addWidget(self.api_group)

        # 初始化 Tab 与 Key 输入值
        cur_preset = get_vision_preset(self.config)
        saved_preset_key = str(api_cfg.get("api_key", "") or "")
        saved_custom_key = str(api_cfg.get("custom_api_key", "") or "")
        if cur_preset == VISION_PRESET_CUSTOM and not saved_custom_key:
            saved_custom_key = saved_preset_key
        self.edit_preset_key.setText(saved_preset_key if cur_preset == VISION_PRESET_DEEPSEEK else "")
        self.edit_custom_key.setText(saved_custom_key)
        self.api_tabs.setCurrentIndex(1 if cur_preset == VISION_PRESET_CUSTOM else 0)
        api_vbox.addWidget(self.api_tabs)

        # 连接测试按钮行
        test_row = QHBoxLayout()
        self.lbl_mode_state = QLabel("")
        self.lbl_mode_state.setObjectName("MutedHint")
        self.btn_test_conn = QPushButton("测试连接")
        self.btn_test_conn.setObjectName("TestConnBtn")
        self.btn_test_conn.clicked.connect(self._on_test_connection)
        test_row.addWidget(self.lbl_mode_state, stretch=1)
        test_row.addWidget(self.btn_test_conn)
        api_vbox.addLayout(test_row)

        # 连接测试结果状态框
        self.lbl_conn_result = QLabel("提示：点击「测试连接」可发送最小探测请求，验证当前大模型配置是否连通。")
        self.lbl_conn_result.setObjectName("ConnStatusIdle")
        self.lbl_conn_result.setWordWrap(True)
        api_vbox.addWidget(self.lbl_conn_result)

        root.addWidget(self.api_group)

        # 3. 浏览器与防风控限速
        browser_group = QGroupBox("浏览器与防风控限速")
        b_form = QFormLayout(browser_group)
        b_form.setSpacing(6)
        b_cfg = self.config.get("browser", {})

        self.combo_window_mode = QComboBox()
        self.combo_window_mode.addItem("前台显示运行（推荐）", "normal")
        self.combo_window_mode.addItem("最小化至任务栏运行（后台运行，速度较慢）", "minimized")
        self.combo_window_mode.addItem("完全后台静默运行（无窗口，不占任务栏）", "headless")
        cur_wmode = "headless" if b_cfg.get("headless", False) else b_cfg.get("window_mode", "normal")
        w_idx = self.combo_window_mode.findData(cur_wmode)
        if w_idx >= 0:
            self.combo_window_mode.setCurrentIndex(w_idx)
        b_form.addRow("浏览器运行方式：", self.combo_window_mode)

        self.chk_platform_import = QCheckBox("优先通过国税平台「导入」自动填表（失败时自动回退本地解析）")
        self.chk_platform_import.setChecked(bool(b_cfg.get("prefer_platform_import", True)))
        b_form.addRow(self.chk_platform_import)

        self.spin_delay_min = QDoubleSpinBox()
        self.spin_delay_min.setRange(0.5, 30.0)
        self.spin_delay_min.setSingleStep(0.5)
        self.spin_delay_min.setValue(float(b_cfg.get("delay_min_sec", 3.0)))
        b_form.addRow("最小查验间隔（秒）：", self.spin_delay_min)

        self.spin_delay_max = QDoubleSpinBox()
        self.spin_delay_max.setRange(1.0, 60.0)
        self.spin_delay_max.setSingleStep(0.5)
        self.spin_delay_max.setValue(float(b_cfg.get("delay_max_sec", 6.0)))
        b_form.addRow("最大查验间隔（秒）：", self.spin_delay_max)

        lbl_busy_rule = QLabel("每次固定等待 90 秒（最多重试 3 次）")
        lbl_busy_rule.setObjectName("RuleHint")
        lbl_busy_rule.setWordWrap(True)
        b_form.addRow("网页繁忙策略：", lbl_busy_rule)

        root.addWidget(browser_group)

        # 底部按钮
        btn_row = QHBoxLayout()
        btn_selectors = QPushButton("打开 selectors.yaml（选择器校准）")
        btn_selectors.clicked.connect(self._open_selectors_file)
        btn_cancel = QPushButton("取消")
        btn_save = QPushButton("保存设置")
        btn_save.setObjectName("PrimaryBtn")

        btn_cancel.clicked.connect(self.reject)
        btn_save.clicked.connect(self._on_save)

        btn_row.addWidget(btn_selectors)
        btn_row.addStretch()
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

        # 监听参数变动
        self.combo_mode.currentIndexChanged.connect(self._sync_enabled_state)
        self.api_tabs.currentChanged.connect(lambda _i: self._reset_conn_status())
        self.combo_provider.currentIndexChanged.connect(self._reset_conn_status)
        self.edit_base_url.textChanged.connect(self._reset_conn_status)
        self.edit_model.textChanged.connect(self._reset_conn_status)
        self.edit_preset_key.textChanged.connect(self._reset_conn_status)
        self.edit_custom_key.textChanged.connect(self._reset_conn_status)

        self._sync_enabled_state()

    def _set_conn_banner(self, obj_name: str, text: str) -> None:
        self.lbl_conn_result.setObjectName(obj_name)
        self.lbl_conn_result.setText(text)
        self.lbl_conn_result.style().unpolish(self.lbl_conn_result)
        self.lbl_conn_result.style().polish(self.lbl_conn_result)

    def _toggle_key_visibility(self, edit: QLineEdit, btn: QPushButton) -> None:
        if edit.echoMode() == QLineEdit.Password:
            edit.setEchoMode(QLineEdit.Normal)
            btn.setText("隐藏")
        else:
            edit.setEchoMode(QLineEdit.Password)
            btn.setText("显示")

    def _reset_conn_status(self) -> None:
        self.last_conn_ok = None
        self.last_conn_latency_ms = None
        self._set_conn_banner(
            "ConnStatusIdle",
            "参数已变更，点击「测试连接」验证当前大模型配置是否连通。",
        )

    def _sync_enabled_state(self) -> None:
        mode = self.combo_mode.currentData()
        self.spin_retries.setEnabled(mode != "manual_only")
        if mode == "vision_api":
            self.lbl_mode_state.setText("当前状态：视觉大模型模式已启用")
        else:
            self.lbl_mode_state.setText("当前状态：ONNX小模型识别，默认（视觉 API 为备用配置，可提前填写并测试连接）")

    def _on_test_connection(self) -> None:
        if self._test_worker and self._test_worker.isRunning():
            return

        if self.api_tabs.currentIndex() == 0:
            provider = DEEPSEEK_PROVIDER
            base_url = DEEPSEEK_BASE_URL
            model = DEEPSEEK_MODEL
            api_key = self.edit_preset_key.text().strip()
        else:
            provider = str(self.combo_provider.currentData() or "openai_compatible")
            base_url = self.edit_base_url.text().strip()
            model = self.edit_model.text().strip()
            api_key = self.edit_custom_key.text().strip()

        self.btn_test_conn.setEnabled(False)
        self.btn_test_conn.setText("测试中...")
        self._set_conn_banner("ConnStatusIdle", f"正在向 {base_url or '(空地址)'} 发送探测请求，请稍候...")

        self._test_worker = LlmConnTestWorker(
            provider=provider,
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_sec=12,
            parent=self,
        )
        self._test_worker.finished_test.connect(self._on_test_finished)
        self._test_worker.start()

    def _on_test_finished(self, ok: bool, latency_ms: int, detail: str) -> None:
        self.btn_test_conn.setEnabled(True)
        self.btn_test_conn.setText("重新测试")
        self.last_conn_ok = ok
        self.last_conn_latency_ms = latency_ms
        if ok:
            self._set_conn_banner("ConnStatusOk", f"✔ {detail}")
        else:
            self._set_conn_banner("ConnStatusErr", f"✘ {detail}")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._test_worker and self._test_worker.isRunning():
            self._test_worker.quit()
            self._test_worker.wait(500)
        super().closeEvent(event)

    def _open_selectors_file(self) -> None:
        path = str(DEFAULT_SELECTORS_PATH)
        if not os.path.exists(path):
            QMessageBox.warning(self, "提示", f"未找到文件：{path}")
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", f"请手动编辑文件：\n{path}\n错误：{exc}")

    def _on_save(self) -> None:
        d_min = self.spin_delay_min.value()
        d_max = self.spin_delay_max.value()
        if d_max < d_min:
            d_max = d_min

        self.config["captcha"]["mode"] = self.combo_mode.currentData()
        self.config["captcha"]["max_auto_retries"] = self.spin_retries.value()
        old_v_cfg = self.config.get("captcha", {}).get("vision_api", {}) or {}
        self.config.setdefault("captcha", {})["vision_api"] = {
            "preset": VISION_PRESET_DEEPSEEK if self.api_tabs.currentIndex() == 0 else VISION_PRESET_CUSTOM,
            "provider": self.combo_provider.currentData() or "openai_compatible",
            "base_url": self.edit_base_url.text().strip() or DEEPSEEK_BASE_URL,
            "model": self.edit_model.text().strip() or DEEPSEEK_MODEL,
            "api_key": self.edit_preset_key.text().strip(),
            "custom_api_key": self.edit_custom_key.text().strip(),
            "timeout_sec": int(old_v_cfg.get("timeout_sec", 45)),
        }

        w_mode = str(self.combo_window_mode.currentData() or "normal")
        self.config["browser"]["window_mode"] = w_mode
        self.config["browser"]["headless"] = (w_mode == "headless")
        self.config["browser"]["prefer_platform_import"] = self.chk_platform_import.isChecked()
        self.config["browser"]["delay_min_sec"] = d_min
        self.config["browser"]["delay_max_sec"] = d_max
        self.accept()
