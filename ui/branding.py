from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Dict, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap

from core.config_manager import ASSETS_DIR

# 缓存键：(素材绝对路径, 物理像素高度, 设备像素比)
_PIXMAP_CACHE: Dict[Tuple[str, int, float], QPixmap] = {}
_ICON_CACHE: QIcon | None = None


def asset_path(name: str) -> Path:
    return ASSETS_DIR / name


def make_app_icon() -> QIcon:
    """主窗口与设置弹窗统一使用的品牌窗口图标（assets/app_icon.png）。"""
    global _ICON_CACHE
    if _ICON_CACHE is not None:
        return _ICON_CACHE
    icon = QIcon()
    for candidate in ("app_icon.png", "app_icon.ico"):
        p = asset_path(candidate)
        if p.is_file():
            icon.addFile(str(p))
            if not icon.isNull():
                break
    _ICON_CACHE = icon
    return icon


def _resolve_dpr(widget) -> float:
    """读取控件所在屏幕的设备像素比，异常或非法时退回 1.0。"""
    try:
        if widget is not None and hasattr(widget, "devicePixelRatioF"):
            dpr = float(widget.devicePixelRatioF())
            if dpr > 0:
                return dpr
    except Exception:
        pass
    return 1.0


def _render_with_pillow(path: Path, physical_px: int) -> Optional[QPixmap]:
    """使用 Pillow LANCZOS 逐级降采样到物理像素高度，避免高分屏下模糊。"""
    try:
        from PIL import Image
    except Exception:
        return None

    try:
        with Image.open(path) as src:
            src.load()
            img = src.convert("RGBA")
        if img.width <= 0 or img.height <= 0:
            return None

        # 大图先 2x 逐级 LANCZOS 降采样，保证高倍缩小后的边缘锐度
        while max(img.width, img.height) > physical_px * 2:
            img = img.resize(
                (max(1, int(round(img.width / 2.0))), max(1, int(round(img.height / 2.0)))),
                Image.Resampling.LANCZOS,
            )

        target_h = max(1, int(physical_px))
        target_w = max(1, int(round(img.width * (target_h / float(img.height)))))
        img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)

        buf = BytesIO()
        img.save(buf, format="PNG")
        pix = QPixmap()
        if not pix.loadFromData(buf.getvalue(), "PNG") or pix.isNull():
            return None
        return pix
    except Exception:
        return None


def load_hidpi_pixmap(
    path: str | Path,
    target_logical_size: float,
    widget=None,
) -> QPixmap:
    """
    统一高清加载品牌 / 小人素材：
    - 读取 widget.devicePixelRatioF() 作为 dpr（兜底 1.0）；
    - 计算物理像素高度 px = max(1, int(round(target_logical_size * dpr)))；
    - 优先 Pillow LANCZOS 按物理像素等比缩放（失败回退 Qt.SmoothTransformation）；
    - 设置 pix.setDevicePixelRatio(dpr)，让 QLabel 按逻辑尺寸 1:1 映射物理像素，高倍屏下保持清晰。
    """
    file_path = Path(path)
    if not file_path.is_file():
        return QPixmap()

    dpr = _resolve_dpr(widget)
    physical_px = max(1, int(round(float(target_logical_size) * dpr)))
    try:
        cache_path = str(file_path.resolve())
    except OSError:
        cache_path = str(file_path)
    cache_key = (cache_path, physical_px, round(dpr, 4))
    cached = _PIXMAP_CACHE.get(cache_key)
    if cached is not None:
        return cached

    pix = _render_with_pillow(file_path, physical_px)
    if pix is None:
        # 回退：Qt 平滑缩放（仍按物理像素生成，再标注 dpr）
        src_pix = QPixmap(str(file_path))
        if src_pix.isNull():
            return QPixmap()
        if src_pix.height() > physical_px * 2:
            # 多级减半降采样后再做最终平滑缩放
            work = src_pix
            while work.height() > physical_px * 2:
                work = work.scaled(
                    max(1, work.width() // 2),
                    max(1, work.height() // 2),
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
            pix = work.scaledToHeight(physical_px, Qt.SmoothTransformation)
        else:
            pix = src_pix.scaledToHeight(physical_px, Qt.SmoothTransformation)

    if pix.isNull():
        return QPixmap()
    pix.setDevicePixelRatio(dpr)
    _PIXMAP_CACHE[cache_key] = pix
    return pix


def load_brand_pixmap(name: str, height: int, widget=None) -> QPixmap:
    """兼容旧调用：按素材文件名加载高清 Pixmap。"""
    return load_hidpi_pixmap(asset_path(name), height, widget)
