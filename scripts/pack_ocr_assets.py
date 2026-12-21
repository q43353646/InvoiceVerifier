from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
from typing import Dict, List, Tuple

import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.ocr_vault import KEY_LEN, pack_vault_bytes  # noqa: E402

ASSET_FILENAMES = (
    "tax_invoice_captcha_ocr.onnx",
    "preprocessor_config.json",
    "pipeline-config.json",
)

TOOLKIT_MODULES = (
    "colors",
    "tax_captcha",
    "full_data_predict",
    "ctc_compact_cache",
    "full_data_eval_core",
    "full_data_postprocess",
    "mps_predict",
    "model_probability_adapter",
    "ctc_beam_candidate",
    "ctc_force_align_candidate",
    "color_experiments_localize",
)

NATIVE_MODULE_NAME = "_ocr_native_runtime"


def load_or_create_key(key_path: Path) -> bytes:
    if key_path.is_file():
        data = json.loads(key_path.read_text(encoding="utf-8"))
        raw = bytes.fromhex(str(data["aes256_key_hex"]).strip())
        if len(raw) != KEY_LEN:
            raise ValueError(f"密钥文件 {key_path} 长度非法，期望 {KEY_LEN} 字节")
        return raw
    key_path.parent.mkdir(parents=True, exist_ok=True)
    raw = os.urandom(KEY_LEN)
    payload = {
        "schema": "invoice-verifier-ocr-vault-key-v1",
        "aes256_key_hex": raw.hex(),
        "note": "Local private build key. NEVER commit to Git.",
    }
    key_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return raw


def pack_models_to_vault(models_dir: Path, output_path: Path, key: bytes) -> Path:
    entries: Dict[str, bytes] = {}
    for fname in ASSET_FILENAMES:
        src = models_dir / fname
        if not src.is_file():
            raise FileNotFoundError(f"缺少模型资产文件: {src}")
        entries[fname] = src.read_bytes()
    blob = pack_vault_bytes(entries, key)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(blob)
    return output_path


def _generate_key_material_source(key: bytes) -> str:
    """将 32 字节密钥拆分为多组混淆分片，由 Nuitka 编译进原生 .pyd。"""
    mask_a = secrets.token_bytes(KEY_LEN)
    mask_b = secrets.token_bytes(KEY_LEN)
    salt = secrets.token_bytes(16)
    mix = hashlib.sha256(mask_a + salt + mask_b).digest()
    encoded = bytes(key[i] ^ mask_a[i] ^ mask_b[i] ^ mix[i] for i in range(KEY_LEN))

    perm = list(range(KEY_LEN))
    rng = secrets.SystemRandom()
    rng.shuffle(perm)
    shuffled = [encoded[p] for p in perm]

    return (
        "from __future__ import annotations\n"
        "import hashlib\n\n"
        f"_A = {tuple(mask_a)!r}\n"
        f"_B = {tuple(mask_b)!r}\n"
        f"_S = {tuple(salt)!r}\n"
        f"_P = {tuple(perm)!r}\n"
        f"_E = {tuple(shuffled)!r}\n\n"
        "def derive_vault_key() -> bytes:\n"
        "    ba = bytes(_A)\n"
        "    bb = bytes(_B)\n"
        "    bs = bytes(_S)\n"
        "    mix = hashlib.sha256(ba + bs + bb).digest()\n"
        "    enc = bytearray(len(_P))\n"
        "    for idx, pos in enumerate(_P):\n"
        "        enc[pos] = _E[idx]\n"
        "    return bytes(enc[i] ^ ba[i] ^ bb[i] ^ mix[i] for i in range(len(enc)))\n"
    )


def _rewrite_toolkit_imports(source: str, module_names: Tuple[str, ...] | List[str]) -> str:
    """将 toolkit_scripts 内部互引改写为包内相对导入，彻底阻断 sys.path / 外部同名脚本劫持。"""
    mod_alt = "|".join(re.escape(m) for m in module_names)
    pattern = re.compile(rf"^(\s*)from\s+({mod_alt})\s+import\b", re.MULTILINE)
    return pattern.sub(r"\1from .\2 import", source)


def _native_init_source() -> str:
    return '''from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Tuple

import cv2
import numpy as np

from ._gcm import unpack_vault_bytes, zero_bytearray
from ._key_material import derive_vault_key
from .colors import filter_color
from .full_data_predict import predict_from_probabilities, validate_pipeline
from .tax_captcha import parse_prompt


class _NativePPOCRv5Runtime:
    """原生编译的 PP-OCRv5 内存解密与推理运行时。"""

    def __init__(self, vault_path: str | Path) -> None:
        try:
            import onnxruntime as ort  # type: ignore
        except ImportError as exc:
            raise RuntimeError("未安装 onnxruntime，无法初始化本地识别引擎") from exc

        blob = Path(vault_path).read_bytes()
        key = derive_vault_key()
        entries = unpack_vault_bytes(blob, key)
        onnx_buf = entries.get("tax_invoice_captcha_ocr.onnx")
        prep_buf = entries.get("preprocessor_config.json")
        pipe_buf = entries.get("pipeline-config.json")
        if onnx_buf is None or prep_buf is None or pipe_buf is None:
            raise ValueError("加密模型资产包缺少必要条目")

        try:
            prep_meta = json.loads(prep_buf.decode("utf-8"))
            self.characters = prep_meta.get("character_list") or []
            if not self.characters:
                raise ValueError("模型预处理配置缺少 character_list")

            raw_pipeline = json.loads(pipe_buf.decode("utf-8"))
            self.pipeline_config = validate_pipeline(raw_pipeline, self.characters)

            # 直接从内存字节流创建 ORT 会话，绝不落盘任何临时明文文件
            self.session = ort.InferenceSession(
                bytes(onnx_buf),
                providers=["CPUExecutionProvider"],
            )
            self.input_name = self.session.get_inputs()[0].name
            self.output_name = self.session.get_outputs()[0].name
        finally:
            for buf in entries.values():
                zero_bytearray(buf)

    @staticmethod
    def _prepare_image_bgr(image: "np.ndarray") -> Tuple["np.ndarray", int]:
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
            target_mode = parse_prompt(prompt_text) if prompt_text else "all"
        except Exception:
            target_mode = "all"

        views = [image]
        present = True
        if target_mode != "all":
            masked, present = filter_color(image, target_mode)
            views.append(masked)

        prepared = [self._prepare_image_bgr(v) for v in views]
        batch = np.stack([p[0] for p in prepared]).astype(np.float32, copy=False)
        probabilities = self.session.run(
            [self.output_name],
            {self.input_name: batch},
        )[0].astype(np.float32)

        result = predict_from_probabilities(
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


def load_native_ppocrv5(vault_path: str | Path) -> _NativePPOCRv5Runtime:
    return _NativePPOCRv5Runtime(vault_path)
'''


def stage_native_package(
    stage_root: Path,
    toolkit_dir: Path,
    key: bytes,
) -> Path:
    pkg_dir = stage_root / NATIVE_MODULE_NAME
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    pkg_dir.mkdir(parents=True, exist_ok=True)

    (pkg_dir / "__init__.py").write_text(_native_init_source(), encoding="utf-8")
    (pkg_dir / "_key_material.py").write_text(_generate_key_material_source(key), encoding="utf-8")
    shutil.copy2(ROOT_DIR / "core" / "ocr_vault.py", pkg_dir / "_gcm.py")

    for mod in TOOLKIT_MODULES:
        src = toolkit_dir / f"{mod}.py"
        if not src.is_file():
            raise FileNotFoundError(f"缺少 toolkit_scripts 模块: {src}")
        rewritten = _rewrite_toolkit_imports(src.read_text(encoding="utf-8"), TOOLKIT_MODULES)
        (pkg_dir / f"{mod}.py").write_text(rewritten, encoding="utf-8")

    return pkg_dir


def compile_native_extension(
    python_exe: str,
    stage_root: Path,
    out_dir: Path,
) -> Path:
    pkg_dir = stage_root / NATIVE_MODULE_NAME
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        python_exe,
        "-m",
        "nuitka",
        "--module",
        f"--include-package={NATIVE_MODULE_NAME}",
        "--assume-yes-for-downloads",
        "--remove-output",
        f"--output-dir={out_dir}",
        str(pkg_dir),
    ]
    res = subprocess.run(cmd, cwd=str(stage_root))
    if res.returncode != 0:
        raise RuntimeError(f"Nuitka 编译 {NATIVE_MODULE_NAME} 失败，退出码 {res.returncode}")

    # 删除 Nuitka 附带的 .pyi 类型存根，只保留原生 .pyd
    for stub in out_dir.glob("*.pyi"):
        stub.unlink(missing_ok=True)

    pyds = list(out_dir.glob(f"{NATIVE_MODULE_NAME}*.pyd"))
    if not pyds:
        raise FileNotFoundError(f"未在 {out_dir} 找到生成的 {NATIVE_MODULE_NAME}*.pyd")
    return pyds[0]


def sanitize_config_file(src_path: Path, dst_path: Path) -> Path:
    raw = yaml.safe_load(src_path.read_text(encoding="utf-8")) or {}
    clean = {k: v for k, v in raw.items() if not str(k).startswith("trainer_")}

    captcha = clean.setdefault("captcha", {})
    if isinstance(captcha, dict):
        vapi = captcha.setdefault("vision_api", {})
        if isinstance(vapi, dict):
            vapi["api_key"] = ""
            vapi["custom_api_key"] = ""

    paths = clean.setdefault("paths", {})
    if isinstance(paths, dict):
        paths["last_input_dir"] = ""

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_text(
        yaml.safe_dump(clean, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return dst_path


def main() -> int:
    parser = argparse.ArgumentParser(description="加密 PP-OCRv5 模型资产、编译原生 .pyd 扩展及脱敏配置文件")
    parser.add_argument("--key-file", type=Path, default=ROOT_DIR / "secrets" / "vault_key.json")
    parser.add_argument("--models-dir", type=Path, default=ROOT_DIR / "models")
    parser.add_argument("--toolkit-dir", type=Path, default=ROOT_DIR / "toolkit_scripts")
    parser.add_argument("--vault-out", type=Path, default=ROOT_DIR / "build" / "ocr_assets.dat")
    parser.add_argument("--stage-dir", type=Path, default=ROOT_DIR / "build" / "native_stage")
    parser.add_argument("--native-out", type=Path, default=ROOT_DIR / "build" / "native_out")
    parser.add_argument("--pack-assets", action="store_true", help="加密 models/ 到 vault-out")
    parser.add_argument("--build-native", action="store_true", help="将解密器与 toolkit_scripts 编译为原生 .pyd")
    parser.add_argument("--sanitize-config", nargs=2, metavar=("SRC", "DST"), help="脱敏复制 config.yaml")
    args = parser.parse_args()

    if not (args.pack_assets or args.build_native or args.sanitize_config):
        parser.print_help()
        return 1

    key = None
    if args.pack_assets or args.build_native:
        key = load_or_create_key(args.key_file)
        print(f"[OK] Loaded private vault key from {args.key_file}")

    if args.pack_assets:
        assert key is not None
        out = pack_models_to_vault(args.models_dir, args.vault_out, key)
        print(f"[OK] Encrypted model assets -> {out} ({out.stat().st_size / 1024 / 1024:.2f} MB)")

    if args.build_native:
        assert key is not None
        stage_native_package(args.stage_dir, args.toolkit_dir, key)
        try:
            pyd = compile_native_extension(sys.executable, args.stage_dir, args.native_out)
            print(f"[OK] Compiled native OCR extension -> {pyd} ({pyd.stat().st_size / 1024:.1f} KB)")
        finally:
            # 清理含明文分片密钥的临时源码目录
            shutil.rmtree(args.stage_dir, ignore_errors=True)

    if args.sanitize_config:
        src_cfg, dst_cfg = Path(args.sanitize_config[0]), Path(args.sanitize_config[1])
        out_cfg = sanitize_config_file(src_cfg, dst_cfg)
        print(f"[OK] Sanitized config -> {out_cfg}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
