from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Tuple

import yaml

# 兼容源码运行与 PyInstaller 打包后的 exe 运行（确保配置文件留在 exe 同级目录可热改）
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent

DEFAULT_CONFIG_PATH = BASE_DIR / "config.yaml"
DEFAULT_SELECTORS_PATH = BASE_DIR / "selectors.yaml"

# 预设视觉大模型：DeepSeek Flash（不内置任何密钥，用户自行填入 API Key）
VISION_PRESET_DEEPSEEK = "deepseek_flash"
VISION_PRESET_CUSTOM = "custom"
DEEPSEEK_PROVIDER = "openai_compatible"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"

DEFAULT_CONFIG: Dict[str, Any] = {
    "target_url": "https://inv-veri.chinatax.gov.cn/fpcygzfw/national-invoice-check",
    "browser": {
        "headless": False,
        "window_mode": "normal",  # normal（前台显示，默认） | minimized | headless
        "prefer_platform_import": True,
        "timeout_ms": 20000,
        "slow_mo_ms": 80,
        "delay_min_sec": 3.0,
        "delay_max_sec": 6.0,
    },
    "captcha": {
        "mode": "local_ocr",  # local_ocr | vision_api | manual_only
        "max_auto_retries": 3,
        "vision_api": {
            "preset": VISION_PRESET_DEEPSEEK,  # deepseek_flash（预设） | custom（自定义 API）
            "provider": "openai_compatible",  # openai_compatible | gemini | anthropic（自定义 Tab 使用）
            "base_url": DEEPSEEK_BASE_URL,
            "model": DEEPSEEK_MODEL,
            "api_key": "",  # DeepSeek Flash 预设的 API Key
            "custom_api_key": "",  # 自定义 API 的 API Key
            "timeout_sec": 45,
        },
    },
    "paths": {
        "last_input_dir": "",
    },
}


def _resolve_assets_dir() -> Path:
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(Path(meipass) / "assets")
        candidates.append(BASE_DIR / "assets")
    else:
        candidates.append(BASE_DIR / "assets")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


ASSETS_DIR = _resolve_assets_dir()


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    if not path.exists():
        save_config(DEFAULT_CONFIG, path)
        return deepcopy(DEFAULT_CONFIG)
    with path.open("r", encoding="utf-8") as f:
        loaded = yaml.safe_load(f) or {}
    return deep_merge(DEFAULT_CONFIG, loaded)


def save_config(config: Dict[str, Any], path: Path = DEFAULT_CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)


def load_selectors(path: Path = DEFAULT_SELECTORS_PATH) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"未找到页面选择器配置文件: {path}")
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def get_vision_preset(config: Dict[str, Any]) -> str:
    """读取当前视觉大模型预设：deepseek_flash（默认）或 custom。"""
    api_cfg = (config or {}).get("captcha", {}).get("vision_api", {}) or {}
    preset = str(api_cfg.get("preset", "") or "").strip().lower()
    if preset in (VISION_PRESET_DEEPSEEK, VISION_PRESET_CUSTOM):
        return preset
    # 兼容旧版配置：key_source 为 custom 时视为自定义 API
    legacy_source = str(api_cfg.get("key_source", "") or "").strip().lower()
    if legacy_source == "custom":
        return VISION_PRESET_CUSTOM
    return VISION_PRESET_DEEPSEEK


def resolve_vision_api_credentials(
    config: Dict[str, Any] | None,
) -> Tuple[str, str, str, str]:
    """
    统一解析当前生效的视觉大模型凭据，返回 (provider, base_url, api_key, model)。
    - preset == deepseek_flash（默认）：固定使用 DeepSeek 官方接口与 deepseek-flash 模型，仅取用户自己的 API Key；
    - preset == custom：使用用户自定义的协议、Base URL、模型名与自定义 API Key。
    不内置任何密钥。
    """
    api_cfg = (config or {}).get("captcha", {}).get("vision_api", {}) or {}
    preset = get_vision_preset(config or {})
    if preset == VISION_PRESET_CUSTOM:
        provider = str(api_cfg.get("provider", "openai_compatible") or "openai_compatible").strip()
        base_url = str(api_cfg.get("base_url", DEEPSEEK_BASE_URL) or DEEPSEEK_BASE_URL).strip()
        model = str(api_cfg.get("model", DEEPSEEK_MODEL) or DEEPSEEK_MODEL).strip()
        api_key = str(api_cfg.get("custom_api_key", "") or "").strip()
        if not api_key:
            # 兼容旧版配置：自定义模式下曾直接把 Key 存在 api_key 字段
            api_key = str(api_cfg.get("api_key", "") or "").strip()
        return provider, base_url, api_key, model

    api_key = str(api_cfg.get("api_key", "") or "").strip()
    return DEEPSEEK_PROVIDER, DEEPSEEK_BASE_URL, api_key, DEEPSEEK_MODEL
