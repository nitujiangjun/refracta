"""快速解码（无 Qt 依赖，主进程与扫描子进程共用）

LibRaw 不是线程安全的：同一进程内并发解码会崩溃，因此本模块内串行化。
真正要并行时用多进程（见 scan_task.py），每个进程各有独立的 LibRaw 状态。
"""
from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import Optional

import numpy as np
import rawpy
from PIL import Image, ImageOps

from .decoder import JPEG_EXT, _decode_exif, _extract_exif_via_pil

_LOCK = threading.Lock()


def decode_preview(path, max_size: Optional[int] = None,
                   want_exif: bool = False):
    """解码预览图：JPG 走 Pillow，RAW 优先取内嵌 JPEG 预览，失败回退全解码

    Returns:
        want_exif=False → (H,W,3) uint8 或 None
        want_exif=True  → (rgb, exif_dict)
    """
    suffix = Path(path).suffix.lower()
    exif: dict = {}
    try:
        if suffix in JPEG_EXT:
            with _LOCK:
                with Image.open(path) as img:
                    img = ImageOps.exif_transpose(img).convert("RGB")
                    if want_exif:
                        try:
                            exif = _extract_exif_via_pil(path)
                        except Exception:
                            exif = {}
                if max_size:
                    img.thumbnail((max_size, max_size), Image.LANCZOS)
                rgb = np.array(img)
            if want_exif:
                return rgb, exif
            return rgb

        img = None
        with _LOCK:
            with rawpy.imread(str(path)) as raw:
                if want_exif:
                    try:
                        exif = _decode_exif(raw)
                    except Exception:
                        exif = {}

                try:
                    thumb = raw.extract_thumb()
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        img = Image.open(io.BytesIO(thumb.data))
                        img = ImageOps.exif_transpose(img).convert("RGB")
                    else:
                        img = Image.fromarray(thumb.data).convert("RGB")
                except Exception:
                    arr = raw.postprocess(use_camera_wb=True, no_auto_bright=False)
                    img = Image.fromarray(arr)

        if max_size:
            img.thumbnail((max_size, max_size), Image.LANCZOS)
        rgb = np.array(img)
    except Exception:
        rgb = None

    if want_exif:
        return rgb, exif
    return rgb


def load_rgb(path: Path, max_size: Optional[int] = None) -> Optional[np.ndarray]:
    """给子进程使用的简化入口"""
    return decode_preview(path, max_size=max_size)
