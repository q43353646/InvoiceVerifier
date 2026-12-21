from __future__ import annotations

import base64
import json
import re
import ssl
import threading
import time
import types
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from core.config_manager import BASE_DIR, resolve_vision_api_credentials

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except ImportError:
    cv2 = None
    np = None

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None


class BaseCaptchaSolver(ABC):
    """可插拔验证码识别器基类。"""

    @abstractmethod
    def solve(self, image_bytes: bytes, prompt_text: str = "") -> str:
        """
        根据验证码图片字节与页面颜色提示文案，返回识别结果字符串。
        无法识别时返回空字符串。
        """


def detect_target_color(prompt_text: str) -> Optional[str]:
    """从页面提示文案（如“请输入验证码图片中蓝色文字”）中解析目标颜色。"""
    if not prompt_text:
        return None
    if "红" in prompt_text:
        return "red"
    if "蓝" in prompt_text:
        return "blue"
    if "黄" in prompt_text:
        return "yellow"
    if "绿" in prompt_text:
        return "green"
    return None


def _remove_small_components(mask: "np.ndarray", min_area: int = 6) -> "np.ndarray":
    """去除孤立椒盐噪点。"""
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    cleaned = np.zeros_like(mask)
    for i in range(1, num_labels):
        if stats[i, cv2.CC_STAT_AREA] >= min_area:
            cleaned[labels == i] = 255
    return cleaned


def filter_captcha_by_color(image_bytes: bytes, target_color: Optional[str]) -> bytes:
    """
    基于国税局实机验证码校准的“去框去圆角 + 局部背景差分 + 软灰度保边”分离算法（v1.6.1）：
    - 裁去最外圈 1px 网页截图边框，并在中值滤波前将四周亮色圆角底边像素中和为内部中位底色，
      消除深色/饱和底色验证码在四角产生的粗黑三角伪影；
    - 全部文字模式：提取相对局部底色的暗度，空心字与浅灰描边完整无断笔；
    - 蓝/红/黄文字模式：联合绝对色差与相对局部底色的色度偏移（黄色补齐相对色度以防浅黄字被抹除）；
    - 仅剔除亮绿干扰线与孤立椒盐噪点，输出纯白底平滑灰度图。
    """
    if cv2 is None or np is None:
        return image_bytes

    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return image_bytes

    h0, w0 = img.shape[:2]
    if h0 >= 30 and w0 >= 60:
        img = img[1:-1, 1:-1].copy()
    h, w = img.shape[:2]

    gray_raw = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    med_bgr = np.median(
        img[min(4, h // 4):max(5, h - min(4, h // 4)), min(6, w // 4):max(7, w - min(6, w // 4))],
        axis=(0, 1),
    ).astype(np.uint8)
    med_gray = float(cv2.cvtColor(med_bgr.reshape(1, 1, 3), cv2.COLOR_BGR2GRAY)[0, 0])

    cz = min(10, h // 4, w // 4)
    rim_zone = np.zeros((h, w), dtype=bool)
    rim_zone[:cz, :cz] = True
    rim_zone[:cz, -cz:] = True
    rim_zone[-cz:, :cz] = True
    rim_zone[-cz:, -cz:] = True
    rim_zone[0, :] = True
    rim_zone[-1, :] = True
    rim_zone[:, 0] = True
    rim_zone[:, -1] = True
    # 仅中和比内部背景明显更亮的白色圆角/边框像素，不影响贴边深色文字
    corner_bg = rim_zone & ((gray_raw.astype(np.float32) - med_gray) > 25) & (gray_raw > 185)
    img_for_bg = img.copy()
    img_for_bg[corner_bg] = med_bgr

    b = img[:, :, 0].astype(np.float32)
    g = img[:, :, 1].astype(np.float32)
    r = img[:, :, 2].astype(np.float32)
    gray = gray_raw.astype(np.float32)

    # 大核中值滤波估计平滑局部背景（忽略细字符笔画与小噪点）
    k = max(15, (min(h, w) // 3) | 1)
    if k > 31:
        k = 31
    bg = cv2.medianBlur(img_for_bg, k)
    bg_b = bg[:, :, 0].astype(np.float32)
    bg_g = bg[:, :, 1].astype(np.float32)
    bg_r = bg[:, :, 2].astype(np.float32)
    bg_gray = cv2.cvtColor(bg, cv2.COLOR_BGR2GRAY).astype(np.float32)

    # 亮绿干扰线掩膜（高绿低红低蓝）
    green_line = (g > 135) & ((g - r) > 45) & ((g - b) > 45)

    if target_color == "blue":
        rel_br = (b - r) - (bg_b - bg_r)
        rel_bg = (b - g) - (bg_b - bg_g)
        darkness = bg_gray - gray
        is_blue_rel = (rel_br > 32) & (rel_bg > 22) & ((b - r) > 25) & (b > 95)
        is_blue_dark = (rel_br > 18) & (rel_bg > 12) & (darkness > 25) & ((b - r) > 35) & (b > 90)
        mask = ((is_blue_rel | is_blue_dark) & (~green_line)).astype(np.uint8) * 255
        strength = np.maximum(rel_br * 1.1, darkness * 0.9)
        intensity = (255 - np.clip(strength * 2.4, 0, 255)).astype(np.uint8)
    elif target_color == "red":
        rel_rg = (r - g) - (bg_r - bg_g)
        rel_rb = (r - b) - (bg_r - bg_b)
        darkness = bg_gray - gray
        is_red_rel = (rel_rg > 32) & (rel_rb > 25) & ((r - g) > 28) & (r > 105)
        is_red_dark = (rel_rg > 18) & (rel_rb > 15) & (darkness > 25) & ((r - g) > 35) & (r > 100)
        mask = ((is_red_rel | is_red_dark) & (~green_line)).astype(np.uint8) * 255
        strength = np.maximum(np.minimum(rel_rg, rel_rb) * 1.15, darkness * 0.9)
        intensity = (255 - np.clip(strength * 2.4, 0, 255)).astype(np.uint8)
    elif target_color == "yellow":
        rel_rb = (r - b) - (bg_r - bg_b)
        rel_gb = (g - b) - (bg_g - bg_b)
        is_yellow_abs = (r > 140) & (g > 130) & (b < 115) & ((r - b) > 55) & ((g - b) > 45) & (np.abs(r - g) < 60)
        is_yellow_rel = (
            (rel_rb > 35) & (rel_gb > 30) & (r > 125) & (g > 115) & (np.abs(r - g) < 55) & ((r - b) > 35) & ((g - b) > 25)
        )
        mask = ((is_yellow_abs | is_yellow_rel) & (~green_line)).astype(np.uint8) * 255
        strength = np.maximum(np.minimum(r, g) - b, np.minimum(rel_rb, rel_gb) * 1.2)
        intensity = (255 - np.clip(strength * 2.2, 0, 255)).astype(np.uint8)
    elif target_color == "green":
        mask = ((g > 120) & ((g - r) > 40) & ((g - b) > 40)).astype(np.uint8) * 255
        intensity = (255 - np.clip((g - np.maximum(r, b)) * 2.4, 0, 255)).astype(np.uint8)
    else:
        darkness = bg_gray - gray
        mask = ((darkness > 26) & (gray < 180) & (~green_line)).astype(np.uint8) * 255
        intensity = (255 - np.clip(darkness * 2.6, 0, 255)).astype(np.uint8)

    mask[corner_bg] = 0

    # 自适应去椒盐噪点（面积阈值随图尺寸自适应，保留完整字符笔画同时清除周边散点）
    min_area = max(8, int(h * w * 0.0005))
    cleaned = _remove_small_components(mask, min_area=min_area)

    out_gray = np.full(gray.shape, 255, dtype=np.uint8)
    out_gray[cleaned > 0] = intensity[cleaned > 0]
    out = cv2.cvtColor(out_gray, cv2.COLOR_GRAY2BGR)

    ys, xs = np.where(cleaned > 0)
    if len(xs) > 0 and len(ys) > 0:
        pad = 10
        x1 = max(0, int(xs.min()) - pad)
        y1 = max(0, int(ys.min()) - pad)
        x2 = min(out.shape[1], int(xs.max()) + pad + 1)
        y2 = min(out.shape[0], int(ys.max()) + pad + 1)
        out = out[y1:y2, x1:x2]

    out = cv2.resize(out, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    ok, encoded = cv2.imencode(".png", out)
    return encoded.tobytes() if ok else image_bytes


class _CustomOnnxOCR:
    """直接用 onnxruntime 推理自定义 ONNX，规避 ddddocr 1.6.1 的 2D int64 输出与归一化 bug。"""

    def __init__(self, onnx_path: Path, charsets_path: Path) -> None:
        if cv2 is None or np is None:
            raise RuntimeError("未安装 opencv-python / numpy，无法加载自定义 ONNX 模型")
        try:
            import onnxruntime as ort  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "未安装 onnxruntime，请运行 pip install onnxruntime"
            ) from exc

        meta = json.loads(charsets_path.read_text(encoding="utf-8"))
        self.charset = meta.get("charset", [])
        self.resize = meta.get("image", [-1, 64])
        self.word = bool(meta.get("word", False))
        self.channel = int(meta.get("channel", 1))
        # 用 bytes 载入，避免 Windows 中文路径触发 ORT C++ 读盘失败
        self.session = ort.InferenceSession(
            onnx_path.read_bytes(),
            providers=["CPUExecutionProvider"],
        )
        self.input_name = self.session.get_inputs()[0].name
        out_meta = self.session.get_outputs()[0]
        # dddd_trainer 导出的 ONNX 输出为 2D int64 索引序列，训练归一化为 (0.456, 0.224)
        self.is_dddd_trainer = "int" in (out_meta.type or "").lower()

    def _preprocess(self, image_bytes: bytes):
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        flag = cv2.IMREAD_GRAYSCALE if self.channel == 1 else cv2.IMREAD_COLOR
        img = cv2.imdecode(arr, flag)
        if img is None:
            raise ValueError("无法解码验证码图片")
        if self.channel != 1:
            img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)

        h, w = img.shape[:2]
        rw, rh = int(self.resize[0]), int(self.resize[1])
        if rw == -1:
            target_w, target_h = (rh, rh) if self.word else (max(1, int(w * rh / h)), rh)
        else:
            target_w, target_h = rw, rh
        img = cv2.resize(img, (target_w, target_h))

        x = img.astype(np.float32) / 255.0
        if self.is_dddd_trainer:
            x = (x - 0.456) / 0.224
        if x.ndim == 2:
            x = x[None, None, :, :]
        else:
            x = x.transpose(2, 0, 1)[None, :, :, :]
        return np.ascontiguousarray(x)

    def classification(self, image_bytes: bytes) -> str:
        inp = self._preprocess(image_bytes)
        out = self.session.run(None, {self.input_name: inp})[0]
        if out.ndim == 3:
            # 3D logits: (T, 1, C) 或 (1, T, C)
            logits = out[:, 0, :] if out.shape[1] == 1 else out[0, :, :]
            indices = np.argmax(logits, axis=1)
        elif out.ndim == 2 and np.issubdtype(out.dtype, np.integer):
            # 2D 索引序列: (1, T) 或 (T, 1)
            indices = out.reshape(-1)
        elif out.ndim == 2:
            indices = np.argmax(out, axis=-1)
        else:
            indices = out.reshape(-1)

        chars = []
        prev_idx = None
        for raw_idx in indices:
            idx = int(raw_idx)
            if idx != prev_idx and 0 < idx < len(self.charset):
                chars.append(self.charset[idx])
            prev_idx = idx
        return "".join(chars)


class _PPOCRv5OnnxOCR:
    """加载 PP-OCRv5 tax-invoice-captcha-ocr ONNX 模型，保留原仓库 BGR 预处理与 HSV 颜色/拒识逻辑。"""

    def __init__(
        self,
        onnx_path: Path,
        preprocessor_path: Path,
        pipeline_path: Path,
        scripts_dir: Path,
    ) -> None:
        import sys

        if cv2 is None or np is None:
            raise RuntimeError("未安装 opencv-python / numpy，无法加载 PP-OCRv5 ONNX 模型")
        try:
            import onnxruntime as ort  # type: ignore
        except ImportError as exc:
            raise RuntimeError("未安装 onnxruntime，请运行 pip install onnxruntime") from exc

        scripts_str = str(scripts_dir)
        if scripts_str not in sys.path:
            sys.path.insert(0, scripts_str)

        from colors import filter_color  # type: ignore
        from full_data_predict import predict_from_probabilities, validate_pipeline  # type: ignore
        from tax_captcha import parse_prompt  # type: ignore

        self._filter_color = filter_color
        self._predict_from_probabilities = predict_from_probabilities
        self._parse_prompt = parse_prompt

        prep_meta = json.loads(preprocessor_path.read_text(encoding="utf-8"))
        self.characters = prep_meta.get("character_list") or []
        if not self.characters:
            raise ValueError(f"preprocessor_config.json 缺少 character_list: {preprocessor_path}")

        raw_pipeline = json.loads(pipeline_path.read_text(encoding="utf-8"))
        self.pipeline_config = validate_pipeline(raw_pipeline, self.characters)

        # 用 read_bytes() 载入，避免 Windows 中文路径触发 ORT 读盘失败
        self.session = ort.InferenceSession(
            onnx_path.read_bytes(),
            providers=["CPUExecutionProvider"],
        )
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

    @staticmethod
    def _prepare_image_bgr(image: "np.ndarray") -> Tuple["np.ndarray", int]:
        """内联 PP-OCRv5 认证预处理（免除对 mps_ocr / transformers / torch 的依赖）。"""
        import math

        h, w = image.shape[:2]
        target_h, target_w = 48, 320
        resized_w = min(target_w, max(1, int(math.ceil(target_h * (w / float(h))))))
        resized = cv2.resize(image, (resized_w, target_h))
        x = (resized.astype(np.float32) / 127.5) - 1.0
        x = x.transpose(2, 0, 1)
        canvas = np.zeros((3, target_h, target_w), dtype=np.float32)
        canvas[:, :, :resized_w] = x
        return canvas, resized_w

    def classification(self, image_bytes: bytes, prompt_text: str = "") -> str:
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("无法解码验证码图片")

        try:
            target_mode = self._parse_prompt(prompt_text) if prompt_text else "all"
        except Exception:
            target_mode = "all"

        views = [image]
        present = True
        if target_mode != "all":
            masked, present = self._filter_color(image, target_mode)
            views.append(masked)

        prepared = [self._prepare_image_bgr(v) for v in views]
        batch = np.stack([p[0] for p in prepared]).astype(np.float32, copy=False)
        probabilities = self.session.run(
            [self.output_name],
            {self.input_name: batch},
        )[0].astype(np.float32)

        result = self._predict_from_probabilities(
            image,
            probabilities[0],
            None if target_mode == "all" else probabilities[1],
            self.characters,
            target_mode,
            self.pipeline_config,
            resized_widths=[p[1] for p in prepared],
            mask_present=present,
        )
        return str(result.get("answer") or "")


class LocalColorOCRSolver(BaseCaptchaSolver):
    """
    默认纯本地离线引擎：
    - 打包态（sys.frozen）：强制仅从 _internal/ocr_assets.dat + 原生编译的 _ocr_native_runtime 加载，
      不读取外部 models/、toolkit_scripts/ 或 CAPTCHA_TOOLKIT_SCRIPTS 环境变量。
    - 开发态（非 frozen）：按优先级读取明文 models/tax_invoice_captcha_ocr.onnx（PP-OCRv5）
      或 models/chinatax_ocr.onnx + models/charsets.json（自定义 ONNX）。
    """

    NATIVE_VAULT_FILENAME = "ocr_assets.dat"

    def __init__(self, model_dir: Optional[Path] = None, toolkit_scripts_dir: Optional[Path] = None) -> None:
        import os
        import sys

        self._frozen_mode = bool(getattr(sys, "frozen", False))
        self._native_vault_path: Optional[Path] = None
        if self._frozen_mode:
            meipass = getattr(sys, "_MEIPASS", "")
            self._native_vault_path = (Path(meipass) / self.NATIVE_VAULT_FILENAME) if meipass else None
            self._model_dir = Path(meipass) if meipass else BASE_DIR
            self._toolkit_scripts_dir = Path("")
        else:
            self._model_dir = Path(model_dir) if model_dir is not None else (BASE_DIR / "models")
            env_scripts = os.environ.get("CAPTCHA_TOOLKIT_SCRIPTS", "").strip()
            if toolkit_scripts_dir is not None:
                self._toolkit_scripts_dir = Path(toolkit_scripts_dir)
            elif env_scripts:
                self._toolkit_scripts_dir = Path(env_scripts)
            else:
                candidates = [
                    BASE_DIR / "toolkit_scripts",
                    BASE_DIR / "toolkit_scripts" / "scripts",
                    BASE_DIR / "toolkit_scripts" / "local-finetune" / "scripts",
                ]
                self._toolkit_scripts_dir = next((p for p in candidates if p.is_dir()), candidates[0])

        self._ocr_ppocrv5 = None
        self._ocr_custom = None

    @property
    def ppocrv5_model_paths(self) -> Tuple[Path, Path, Path]:
        return (
            self._model_dir / "tax_invoice_captcha_ocr.onnx",
            self._model_dir / "preprocessor_config.json",
            self._model_dir / "pipeline-config.json",
        )

    @property
    def using_ppocrv5_model(self) -> bool:
        if self._frozen_mode:
            return self._native_vault_path is not None and self._native_vault_path.is_file()
        onnx_path, prep_path, pipe_path = self.ppocrv5_model_paths
        return (
            onnx_path.is_file()
            and prep_path.is_file()
            and pipe_path.is_file()
            and self._toolkit_scripts_dir.is_dir()
        )

    @property
    def custom_model_paths(self) -> Tuple[Path, Path]:
        return (
            self._model_dir / "chinatax_ocr.onnx",
            self._model_dir / "charsets.json",
        )

    @property
    def using_custom_model(self) -> bool:
        if self._frozen_mode:
            return self.using_ppocrv5_model
        onnx_path, charsets_path = self.custom_model_paths
        return self.using_ppocrv5_model or (onnx_path.is_file() and charsets_path.is_file())

    def _get_ppocrv5_ocr(self):
        if not self.using_ppocrv5_model:
            return None
        if self._ocr_ppocrv5 is None:
            if self._frozen_mode:
                try:
                    import _ocr_native_runtime  # type: ignore
                except ImportError as exc:
                    raise RuntimeError("缺少内置本地识别原生模块，请重新下载完整发布包") from exc
                assert self._native_vault_path is not None
                self._ocr_ppocrv5 = _ocr_native_runtime.load_native_ppocrv5(self._native_vault_path)
            else:
                onnx_path, prep_path, pipe_path = self.ppocrv5_model_paths
                self._ocr_ppocrv5 = _PPOCRv5OnnxOCR(
                    onnx_path=onnx_path,
                    preprocessor_path=prep_path,
                    pipeline_path=pipe_path,
                    scripts_dir=self._toolkit_scripts_dir,
                )
        return self._ocr_ppocrv5

    def _get_custom_ocr(self):
        if self._frozen_mode:
            return None
        onnx_path, charsets_path = self.custom_model_paths
        if not (onnx_path.is_file() and charsets_path.is_file()):
            return None
        if self._ocr_custom is None:
            self._ocr_custom = _CustomOnnxOCR(onnx_path, charsets_path)
        return self._ocr_custom

    def solve(self, image_bytes: bytes, prompt_text: str = "") -> str:
        # 1. 优先使用 PP-OCRv5 ONNX（打包态强制走原生加密运行时）
        ppocrv5 = self._get_ppocrv5_ocr()
        if ppocrv5 is not None:
            cand_pp = re.sub(r"[\s\W_]+", "", ppocrv5.classification(image_bytes, prompt_text) or "")
            if cand_pp:
                return cand_pp
            # 若存在自定义 ONNX 则继续尝试，否则返回空串交给上层重试或人工弹窗
            custom_ocr = self._get_custom_ocr()
            if custom_ocr is None:
                return ""
            target_color = detect_target_color(prompt_text)
            processed = filter_captcha_by_color(image_bytes, target_color)
            return re.sub(r"[\s\W_]+", "", custom_ocr.classification(processed) or "")

        # 2. 开发态自定义 ONNX 兜底（如 models/chinatax_ocr.onnx + models/charsets.json）
        custom_ocr = self._get_custom_ocr()
        if custom_ocr is not None:
            target_color = detect_target_color(prompt_text)
            processed = filter_captcha_by_color(image_bytes, target_color)
            return re.sub(r"[\s\W_]+", "", custom_ocr.classification(processed) or "")

        if self._frozen_mode:
            raise RuntimeError(
                "未找到内置加密识别模型资产，请重新下载完整便携发布包，或在设置中切换视觉 API / 人工输入模式"
            )
        raise RuntimeError(
            "未找到本地 PP-OCRv5 模型或依赖脚本（需要 models/tax_invoice_captcha_ocr.onnx、"
            "preprocessor_config.json、pipeline-config.json 与 toolkit_scripts/），"
            "或在设置中切换视觉 API / 人工输入模式"
        )

def _build_openai_chat_url(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    return f"{clean}/chat/completions"


class _SimpleHttpResponse:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text

    def json(self) -> Any:
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text[:160]}")


def post_json(
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout_sec: int = 30,
    client: Any = None,
) -> Any:
    """
    发送 JSON POST 请求：优先复用传入的 httpx.Client（Keep-Alive 长连接），其次 httpx.post；
    若打包环境缺失 select/httpcore 等底层模块（如 Windows PyInstaller 报 No module named 'select'），
    自动无感回退标准库 urllib.request。
    """
    if client is not None:
        try:
            return client.post(url, headers=headers, json=payload, timeout=timeout_sec)
        except (ModuleNotFoundError, ImportError):
            pass
    elif httpx is not None:
        try:
            return httpx.post(url, headers=headers, json=payload, timeout=timeout_sec)
        except (ModuleNotFoundError, ImportError):
            pass

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **headers}
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")

    ctx = None
    try:
        import certifi  # type: ignore
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()

    try:
        with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return _SimpleHttpResponse(int(getattr(resp, "status", 200)), raw)
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            err_body = str(exc)
        return _SimpleHttpResponse(int(exc.code), err_body)


def test_vision_api_connection(
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    timeout_sec: int = 12,
) -> Tuple[bool, int, str]:
    """
    向配置的视觉大模型发送最小 1-token 探测请求，校验接口地址、API Key 与模型可用性。
    返回: (是否连通, 耗时毫秒, 诊断详情文案)
    """
    clean_base = (base_url or "").strip().rstrip("/")
    clean_key = (api_key or "").strip()
    clean_model = (model or "").strip()

    if not clean_base or not clean_base.startswith(("http://", "https://")):
        return False, 0, "Base URL 格式无效，请填写以 https:// 开头的有效接口地址。"
    if not clean_model:
        return False, 0, "模型名称不能为空（例如 deepseek-flash）。"
    if not clean_key:
        return False, 0, "API Key 不能为空，请先填入有效的密钥。"

    t0 = time.perf_counter()
    try:
        if provider == "gemini":
            gemini_base = clean_base or "https://generativelanguage.googleapis.com"
            url = f"{gemini_base}/v1beta/models/{clean_model}:generateContent"
            headers = {"Content-Type": "application/json", "x-goog-api-key": clean_key}
            payload: Dict[str, Any] = {
                "contents": [{"parts": [{"text": "ping"}]}],
                "generationConfig": {"maxOutputTokens": 1},
            }
        elif provider == "anthropic":
            url = clean_base if clean_base.endswith("/messages") else f"{clean_base}/v1/messages"
            headers = {
                "x-api-key": clean_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            payload = {
                "model": clean_model,
                "max_tokens": 1,
                "messages": [{"role": "user", "content": "ping"}],
            }
        else:
            url = _build_openai_chat_url(clean_base)
            headers = {
                "Authorization": f"Bearer {clean_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": clean_model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            }

        resp = post_json(url, headers=headers, payload=payload, timeout_sec=timeout_sec)
        ms = max(1, int((time.perf_counter() - t0) * 1000))

        if 200 <= resp.status_code < 300:
            return True, ms, f"连通成功（HTTP {resp.status_code}，耗时 {ms} ms），模型「{clean_model}」响应正常。"

        detail = ""
        try:
            err_data = resp.json()
            if isinstance(err_data, dict):
                err_obj = err_data.get("error")
                if isinstance(err_obj, dict):
                    detail = str(err_obj.get("message") or "")
                elif err_obj:
                    detail = str(err_obj)
                else:
                    detail = str(err_data.get("message") or "")
        except Exception:
            detail = (resp.text or "")[:160]

        if resp.status_code in (401, 403):
            return False, ms, f"认证失败（HTTP {resp.status_code}）：API Key 无效、已过期或无模型权限。{detail}"
        if resp.status_code == 404:
            return False, ms, f"地址或模型不存在（HTTP 404）：请核对 Base URL 与模型名「{clean_model}」。{detail}"
        if resp.status_code in (402, 429):
            return False, ms, f"余额不足或触发限流（HTTP {resp.status_code}）：{detail or '请检查账户额度'}"
        return False, ms, f"接口返回异常（HTTP {resp.status_code}）：{detail or resp.text[:160]}"
    except Exception as exc:
        ms = max(1, int((time.perf_counter() - t0) * 1000))
        err_name = type(exc).__name__
        if "Timeout" in err_name:
            return False, ms, f"连接超时（>{timeout_sec}s），请检查网络或代理设置。"
        return False, ms, f"无法连接到服务器（{err_name}）：{exc}"


class VisionAPISolver(BaseCaptchaSolver):
    """
    可选视觉大模型 API 识别引擎。
    默认接入 DeepSeek（https://api.deepseek.com，模型 deepseek-flash），同时兼容其他 OpenAI 协议与 Gemini REST API。
    """

    def __init__(
        self,
        provider: str,
        base_url: str,
        api_key: str,
        model: str,
        timeout_sec: int = 45,
    ) -> None:
        self.provider = provider
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.model = model
        self.timeout_sec = timeout_sec
        self._allow_enable_thinking = True
        self._client: Any = None
        self._client_lock = threading.Lock()
        self.last_elapsed_ms: int = 0

    def _get_http_client(self) -> Any:
        # 仅在真实 httpx 模块下启用 Keep-Alive 连接池，保持对单元测试 MagicMock 桩的兼容
        if httpx is None or not isinstance(httpx, types.ModuleType) or not callable(getattr(httpx, "Client", None)):
            return None
        with self._client_lock:
            if self._client is None:
                limits = httpx.Limits(max_keepalive_connections=8, max_connections=16) if hasattr(httpx, "Limits") else None
                kwargs: Dict[str, Any] = {"timeout": self.timeout_sec}
                if limits is not None:
                    kwargs["limits"] = limits
                self._client = httpx.Client(**kwargs)
            return self._client

    def close(self) -> None:
        with self._client_lock:
            client = self._client
            self._client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def solve_timed(self, image_bytes: bytes, prompt_text: str = "") -> Tuple[str, int]:
        t0 = time.perf_counter()
        try:
            ans = self.solve(image_bytes, prompt_text)
            elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            self.last_elapsed_ms = elapsed_ms
            return ans, elapsed_ms
        except Exception:
            self.last_elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            raise

    def solve(self, image_bytes: bytes, prompt_text: str = "") -> str:
        t0 = time.perf_counter()
        try:
            return self._solve_impl(image_bytes, prompt_text)
        finally:
            self.last_elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))

    def _solve_impl(self, image_bytes: bytes, prompt_text: str = "") -> str:
        if not self.api_key:
            raise ValueError("已选择视觉 API 模式，但未配置 API Key（请在「设置」中填入自己的 API Key）")

        client = self._get_http_client()
        b64 = base64.b64encode(image_bytes).decode("ascii")
        instruction = (
            f"这是一张网站图形验证码。页面提示要求：{prompt_text or '识别图中全部验证码字符'}。"
            "请严格按照提示仅输出最终验证码字符（字母、数字或汉字），不要包含空格、标点或任何解释。"
        )

        if self.provider == "gemini":
            gemini_base = self.base_url or "https://generativelanguage.googleapis.com"
            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
            }
            payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": instruction},
                            {"inline_data": {"mime_type": "image/png", "data": b64}},
                        ]
                    }
                ]
            }
            candidate_models = [self.model]
            for fb in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
                if fb not in candidate_models:
                    candidate_models.append(fb)

            resp = None
            last_err = ""
            for m_name in candidate_models:
                url = f"{gemini_base}/v1beta/models/{m_name}:generateContent"
                resp = post_json(url, headers=headers, payload=payload, timeout_sec=self.timeout_sec, client=client)
                if resp.status_code == 404:
                    last_err = f"HTTP 404（模型 {m_name} 不存在或已下线）"
                    continue
                if resp.status_code >= 400:
                    detail = ""
                    try:
                        detail = str(resp.json().get("error", {}).get("message", ""))[:120]
                    except Exception:
                        pass
                    raise RuntimeError(f"Gemini 接口返回 HTTP {resp.status_code}：{detail or '请检查密钥权限或网络'}")
                self.model = m_name
                break
            else:
                raise RuntimeError(f"Gemini 模型不可用：{last_err}")

            data = resp.json()
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
        elif self.provider == "anthropic":
            url = self.base_url if self.base_url.endswith("/messages") else f"{self.base_url}/v1/messages"
            headers = {
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            payload = {
                "model": self.model,
                "max_tokens": 32,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": b64,
                                },
                            },
                            {"type": "text", "text": instruction},
                        ],
                    }
                ],
            }
            resp = post_json(url, headers=headers, payload=payload, timeout_sec=self.timeout_sec, client=client)
            resp.raise_for_status()
            data = resp.json()
            text = data.get("content", [{}])[0].get("text", "")
        else:
            url = _build_openai_chat_url(self.base_url)
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            }
            payload: Dict[str, Any] = {
                "model": self.model,
                "temperature": 0,
                # "max_tokens": 32,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": instruction},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{b64}"},
                            },
                        ],
                    }
                ],
            }

            # 百炼 / 腾讯 TokenHub 默认尝试关闭思考，提速防超时
            url_lower = self.base_url.lower()
            is_target_host = ("dashscope.aliyuncs.com" in url_lower) or ("tencentmaas.com" in url_lower)
            if self._allow_enable_thinking and is_target_host:
                payload["enable_thinking"] = False

            resp = post_json(url, headers=headers, payload=payload, timeout_sec=self.timeout_sec, client=client)

            # 若某个模型不认 enable_thinking 导致 HTTP 400，自动去掉该字段并重试一次
            if resp.status_code == 400 and "enable_thinking" in payload:
                self._allow_enable_thinking = False
                payload.pop("enable_thinking", None)
                resp = post_json(url, headers=headers, payload=payload, timeout_sec=self.timeout_sec, client=client)

            if resp.status_code >= 400:
                detail = ""
                try:
                    err = resp.json().get("error")
                    detail = str(err.get("message") if isinstance(err, dict) else err or "")[:120]
                except Exception:
                    pass
                raise RuntimeError(f"视觉 API 返回 HTTP {resp.status_code}：{detail or '请检查密钥或模型配置'}")
            data = resp.json()
            text = data["choices"][0]["message"]["content"] or ""

        # 顺手剔除可能残留的 <think>...</think> 思考标签
        text = re.sub(r"<think>.*?</think>", "", str(text), flags=re.S)
        return re.sub(r"[\s\"'`.,，。:：]+", "", text).strip()


class ManualOnlySolver(BaseCaptchaSolver):
    """纯人工模式：直接返回空，触发 GUI 人工弹窗。"""

    def solve(self, image_bytes: bytes, prompt_text: str = "") -> str:
        return ""


def create_captcha_solver(config: Dict[str, Any]) -> BaseCaptchaSolver:
    captcha_cfg = config.get("captcha", {})
    mode = captcha_cfg.get("mode", "local_ocr")
    if mode == "manual_only":
        return ManualOnlySolver()
    if mode == "vision_api":
        api_cfg = captcha_cfg.get("vision_api", {})
        provider, base_url, api_key, model = resolve_vision_api_credentials(config)
        return VisionAPISolver(
            provider=provider,
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_sec=int(api_cfg.get("timeout_sec", 45)),
        )
    return LocalColorOCRSolver()