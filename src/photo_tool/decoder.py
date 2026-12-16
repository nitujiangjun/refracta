"""RAW 解码模块：尼康 NEF 等 RAW 格式 → RGB + EXIF 元数据

使用 rawpy (基于 LibRaw)，已验证支持 Z30 标准压缩 NEF。
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
import rawpy
from PIL import Image, ImageOps, ExifTags


# rawpy（LibRaw）能解码的 RAW 格式
RAW_EXT = {".nef", ".nrw", ".cr2", ".cr3", ".arw", ".raf", ".rw2", ".orf", ".dng"}
# 普通 JPEG（用 Pillow 解码，不走 rawpy）
JPEG_EXT = {".jpg", ".jpeg"}
# 本工具可加载的全部格式（扫描 / 打开过滤器用）
SUPPORTED_EXT = RAW_EXT | JPEG_EXT


@dataclass
class RawPhoto:
    """解码后的 RAW 照片容器"""
    path: Path
    rgb: Optional[np.ndarray] = None       # (H, W, 3) uint8，显示就绪的 sRGB
    exif: dict = field(default_factory=dict)  # 解析后的 EXIF 字典
    width: int = 0
    height: int = 0
    white_balance: Optional[list] = None    # 相机内白平衡 [r_gain, g_gain, b_gain]
    black_level: Optional[list] = None      # 黑电平
    error: Optional[str] = None

    @property
    def is_valid(self) -> bool:
        return self.error is None and self.rgb is not None


def _decode_exif(raw: rawpy.RawPy) -> dict:
    """从 rawpy 0.28+ 对象中直接提取属性（params 已被移除）"""
    exif = {}

    # raw 对象直接暴露的属性
    if hasattr(raw, "camera_whitebalance") and raw.camera_whitebalance:
        exif["camera_whitebalance"] = list(raw.camera_whitebalance[:4])
    if hasattr(raw, "black_level_per_channel") and raw.black_level_per_channel:
        exif["black_level"] = list(raw.black_level_per_channel)
    if hasattr(raw, "white_level"):
        exif["white_level"] = raw.white_level

    # raw.other 里有 EXIF Makernote 数据
    other = getattr(raw, "other", None)
    if other:
        # 尝试从 raw.other 里取常用 EXIF 字段
        for fname, key in (("iso_speed", "iso"), ("focal_length", "focal_length"),
                           ("aperture", "f_number"), ("shutter_speed", "shutter_speed"),
                           ("timestamp", "timestamp"), ("make", "make"), ("model", "model")):
            val = getattr(other, fname, None)
            if val:
                try:
                    # bytes → str
                    if isinstance(val, bytes):
                        val = val.decode(errors="ignore").strip()
                except Exception:
                    pass
                exif[key] = val

    return exif


def _extract_exif_via_pil(path: Path) -> dict:
    """用 Pillow 补充 EXIF 字段（ISO 等 rawpy 可能缺失的）"""
    try:
        with Image.open(path) as img:
            raw_exif = img.getexif()
            if not raw_exif:
                return {}
            exif = {}
            tag_map = {ExifTags.TAGS.get(k, k): v for k, v in raw_exif.items()}
            # ISO
            iso = tag_map.get("ISOSpeedRatings") or tag_map.get("PhotographicSensitivity")
            if iso:
                exif["iso"] = iso[0] if isinstance(iso, (list, tuple)) and len(iso) > 0 else iso
            # 焦距
            fl = tag_map.get("FocalLength")
            if fl:
                exif["focal_length"] = float(fl[0]) / float(fl[1]) if isinstance(fl, (list, tuple)) and len(fl) >= 2 else float(fl)
            # 光圈
            fn = tag_map.get("FNumber")
            if fn:
                exif["f_number"] = float(fn[0]) / float(fn[1]) if isinstance(fn, (list, tuple)) and len(fn) >= 2 else float(fn)
            # 快门
            ss = tag_map.get("ExposureTime")
            if ss:
                exif["shutter_speed"] = float(ss[0]) / float(ss[1]) if isinstance(ss, (list, tuple)) and len(ss) >= 2 else float(ss)
            # 日期
            dt = tag_map.get("DateTimeOriginal")
            if dt:
                exif["datetime_original"] = dt
            # 方向
            ori = tag_map.get("Orientation")
            if ori:
                exif["orientation"] = ori
            return exif
    except Exception:
        return {}


def _decode_jpeg(path: Path) -> RawPhoto:
    """用 Pillow 解码普通 JPEG（非 RAW），返回与 decode_raw 一致的 RawPhoto"""
    result = RawPhoto(path=path)
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            rgb = np.array(img)
        result.rgb = rgb
        result.height, result.width = rgb.shape[:2]
        result.exif = _extract_exif_via_pil(path)
        # JPEG 没有 RAW 的相机白平衡 / 黑电平，保持 None
    except Exception as e:
        result.error = f"JPEG 解码失败: {e}"
    return result


def decode_raw(path: Path, use_embedded_preview: bool = False) -> RawPhoto:
    """解码一张照片（RAW 走 rawpy，JPG/JPEG 走 Pillow）

    Args:
        path: 照片文件路径 (.nef / .nrw / .jpg / .jpeg 等)
        use_embedded_preview: True = 用内嵌 JPEG 预览（仅 RAW，快但分辨率低），
                              False = 全解码（慢但完整）；对 JPEG 无影响

    Returns:
        RawPhoto 对象
    """
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix in JPEG_EXT:
        return _decode_jpeg(path)
    if suffix not in RAW_EXT:
        result = RawPhoto(path=path)
        result.error = f"不支持的文件格式: {path.suffix}"
        return result

    result = RawPhoto(path=path)
    try:
        with rawpy.imread(str(path)) as raw:
            if use_embedded_preview and raw.jpeg_thumbnails:
                # 用内嵌预览（最快路径）
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    img = Image.open(io.BytesIO(thumb.data))
                    rgb = np.array(img.convert("RGB"))
                else:
                    rgb = raw.postprocess(use_camera_wb=True, no_auto_bright=False)
            else:
                # 全解码
                rgb = raw.postprocess(
                    use_camera_wb=True,
                    no_auto_bright=False,
                    output_bps=8,
                    gamma=(2.222, 4.5),  # sRGB 标准 gamma
                )

            result.rgb = rgb
            result.height, result.width = rgb.shape[:2]
            result.white_balance = list(raw.camera_whitebalance[:4]) if raw.camera_whitebalance else None
            result.black_level = list(raw.black_level_per_channel) if raw.black_level_per_channel else None

            # EXIF 合并
            rawpy_exif = _decode_exif(raw)
            pil_exif = _extract_exif_via_pil(path)
            result.exif = {**rawpy_exif, **pil_exif}

            # 注：rawpy 默认自动应用 EXIF Orientation，输出已经是正确方向
            # 不需要再手动旋转

    except Exception as e:
        result.error = f"解码失败: {e}"

    return result


def decode_as_pil(path: Path, use_embedded_preview: bool = False) -> Optional[Image.Image]:
    """便捷方法：直接返回 PIL Image"""
    photo = decode_raw(path, use_embedded_preview=use_embedded_preview)
    if not photo.is_valid:
        return None
    return Image.fromarray(photo.rgb)
