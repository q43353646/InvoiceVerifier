# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

# 加密模型资产与 Nuitka 原生推理扩展（由 scripts/pack_ocr_assets.py 预先生成）
_VAULT_PATH = Path('build/ocr_assets.dat')
_NATIVE_OUT_DIR = Path('build/native_out')
_NATIVE_PYDS = sorted(_NATIVE_OUT_DIR.glob('_ocr_native_runtime*.pyd'))

if not _VAULT_PATH.is_file():
    raise SystemExit(
        f'缺少加密模型资产 {_VAULT_PATH}，请先运行: python scripts/pack_ocr_assets.py --pack-assets --build-native'
    )
if not _NATIVE_PYDS:
    raise SystemExit(
        f'缺少原生编译模块 {_NATIVE_OUT_DIR}/_ocr_native_runtime*.pyd，请先运行: python scripts/pack_ocr_assets.py --pack-assets --build-native'
    )

# assets 由 build_exe.bat 统一复制到 exe 同级目录，避免 _internal 内重复打包；
# 加密后的模型资产包 ocr_assets.dat 与原生 .pyd 放入 _internal，对外不暴露 models/ 与 toolkit_scripts/。
datas = [(str(_VAULT_PATH), '.')]
binaries = [(str(p), '.') for p in _NATIVE_PYDS]
hiddenimports = [
    '_ocr_native_runtime',
    'onnxruntime',
    'cv2',
    'numpy',
    'fitz',
    'openpyxl',
    'httpx',
    'httpcore',
    'h11',
    'select',
    'selectors',
    'ssl',
    'certifi',
]

binaries += collect_dynamic_libs('onnxruntime')
for pkg in ('playwright', 'certifi'):
    tmp_ret = collect_all(pkg)
    datas += tmp_ret[0]
    binaries += tmp_ret[1]
    hiddenimports += tmp_ret[2]


EXCLUDES = [
    'torch',
    'transformers',
    'huggingface_hub',
    'ddddocr',
    'rapidfuzz',
    'pdfplumber',
    'pdfminer',
    'pypdfium2',
    'pypdfium2_raw',
    'cryptography',
    'cffi',
    '_cffi_backend',
    'pymupdf_layout',
    'pymupdf4llm',
    'networkx',
    'tabulate',
    'toolkit_scripts',
    'colors',
    'full_data_predict',
    'tax_captcha',
    'PySide6.QtQml',
    'PySide6.QtQuick',
    'PySide6.QtQuickWidgets',
    'PySide6.QtPdf',
    'PySide6.QtPdfWidgets',
    'PySide6.QtOpenGL',
    'PySide6.QtOpenGLWidgets',
    'PySide6.QtNetwork',
    'PySide6.QtVirtualKeyboard',
    'PySide6.QtWebEngineCore',
    'PySide6.QtWebEngineWidgets',
    'PySide6.QtSql',
    'PySide6.QtMultimedia',
    'PySide6.QtTest',
]

a = Analysis(
    ['main.py'],
    pathex=[str(_NATIVE_OUT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)


def _should_drop(dest: str) -> bool:
    norm = dest.replace('\\', '/').lower()
    # PyMuPDF 多余的布局/表格 ONNX 模型与 C++ 开发头文件/静态库
    if norm.startswith(('pymupdf/layout/', 'pymupdf/mupdf-devel/')):
        return True
    # OpenCV 视频编解码 FFmpeg（仅做图像处理与二维码识别）
    if 'opencv_videoio_ffmpeg' in norm:
        return True
    # 已被排除但可能被 hook 顺带收集的依赖
    if norm.startswith(('ddddocr/', 'rapidfuzz/', 'pdfminer/', 'pypdfium2_raw/', 'cryptography/')):
        return True
    if norm.startswith('cryptography-') or '_cffi_backend' in norm:
        return True
    # Pillow AVIF 解码插件（程序仅支持 png/jpg/jpeg/bmp/webp）
    if norm.startswith('pil/_avif'):
        return True
    # PySide6 未使用的组件与非简体中文翻译文件
    pyside_drop_names = (
        'pyside6/opengl32sw.dll',
        'pyside6/qt6quick',
        'pyside6/qt6qml',
        'pyside6/qt6pdf',
        'pyside6/qt6opengl',
        'pyside6/qt6network',
        'pyside6/qtnetwork.pyd',
        'pyside6/qt6virtualkeyboard',
    )
    if norm.startswith(pyside_drop_names):
        return True
    if norm.startswith('pyside6/translations/') and 'zh_cn' not in norm:
        return True
    # Playwright 调试前端页面与 TS 类型定义（运行时不需要）
    if norm.startswith(('playwright/driver/package/lib/vite/', 'playwright/driver/package/types/')):
        return True
    return False


a.binaries = [entry for entry in a.binaries if not _should_drop(entry[0])]
a.datas = [entry for entry in a.datas if not _should_drop(entry[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='InvoiceVerifier',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/app_icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='InvoiceVerifier',
)
