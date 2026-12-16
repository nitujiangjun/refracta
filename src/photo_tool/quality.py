"""质量评估模块：清晰度检测 + EXIF 辅助 → 清晰分数 + 问题标签

核心指标：Laplacian 方差（OpenCV）—— 值越高越清晰
辅助维度：ISO 过高 / 快门过慢 / 光圈过浅景深（均来自 EXIF）

评估后返回 QualityReport，包含清晰分数 (0-100) 和问题标签列表。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from .decoder import RawPhoto


# 阈值（Phase 1 默认值，后续用 Z30 样张校准）
# 注意：内嵌 JPEG 预览带相机内锐化，Laplacian 数值约为全解码的 3-4 倍，
# 因此两套阈值分开维护，避免刻度混用导致误判。
THRESHOLDS_RAW = {
    # Laplacian 方差阈值（全解码尺度）
    "laplacian_blur": 100.0,
    "laplacian_soft": 200.0,
    "iso_high": 6400,
    "iso_very_high": 12800,
    "shutter_slow_threshold": 1.0 / 30.0,
    "aperture_wide_open": 2.8,
}

THRESHOLDS_JPEG = {
    # Laplacian 方差阈值（内嵌 JPEG 预览尺度，约为全解码的 3-4 倍）
    "laplacian_blur": 250.0,
    "laplacian_soft": 600.0,
    "iso_high": 6400,
    "iso_very_high": 12800,
    "shutter_slow_threshold": 1.0 / 30.0,
    "aperture_wide_open": 2.8,
}

# 兼容旧引用
THRESHOLDS = THRESHOLDS_RAW

# 分数映射的对数区间（low → 0 分，high → 100 分）
# 区间下移 + gamma 0.5 抬升中低段：偏软照片不再被打到个位数，
# 清晰照片集中在 80-100，真正失焦的（会被 is_blurry 标红）仍在 30 上下。
_LOG_RANGE_RAW = (40.0, 6000.0)
_LOG_RANGE_JPEG = (140.0, 16000.0)

# 分数曲线 gamma：< 1 抬升中低段
_SCORE_GAMMA = 0.5


@dataclass
class QualityReport:
    """单张照片的质量评估报告"""
    score: float = 50.0                  # 清晰分数 0-100（越高越好）
    laplacian_var: float = 0.0           # Laplacian 方差原始值
    is_blurry: bool = False              # 疑似糊焦
    issues: list[str] = field(default_factory=list)  # 问题标签
    metadata: dict = field(default_factory=dict)    # 原始 EXIF 数据（方便溯源）
    # 美学维度
    aesthetic: float = 0.0               # 综合美学分 0-100
    aesthetic_parts: dict = field(default_factory=dict)   # 构图/色彩/影调/主体
    aesthetic_notes: list[str] = field(default_factory=list)
    # 辅助指标
    iso: Optional[int] = None
    shutter_speed: Optional[float] = None
    f_number: Optional[float] = None
    focal_length: Optional[float] = None

    @property
    def overall(self) -> float:
        """综合分：清晰度 60% + 美学 40%"""
        return round(self.score * 0.6 + self.aesthetic * 0.4, 1)

    def to_dict(self) -> dict:
        return {
            "score": round(self.score, 1),
            "overall": self.overall,
            "laplacian_var": round(self.laplacian_var, 2),
            "is_blurry": self.is_blurry,
            "issues": self.issues,
            "aesthetic": round(self.aesthetic, 1),
            "aesthetic_parts": self.aesthetic_parts,
            "aesthetic_notes": self.aesthetic_notes,
            "iso": self.iso,
            "shutter_speed": self.shutter_speed,
            "f_number": self.f_number,
            "focal_length": self.focal_length,
        }


def measure_sharpness(rgb: np.ndarray) -> float:
    """计算 Laplacian 方差作为清晰度指标

    Args:
        rgb: (H, W, 3) uint8 RGB 数组

    Returns:
        Laplacian 方差值（>200 清晰，<100 疑似糊焦）
    """
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    # 下采样加速（大图 1/4 分辨率足够评估清晰度）
    h, w = gray.shape
    if h > 1000 or w > 1000:
        gray = cv2.resize(gray, (w // 4, h // 4))
    laplacian = cv2.Laplacian(gray, cv2.CV_64F)
    return float(np.var(laplacian))


def _score_from_laplacian(var: float, source: str = "raw") -> float:
    """把 Laplacian 方差映射到 0-100 分数（对数归一化 + gamma 抬升）

    对数刻度容纳"糊片"与"极锐"两个量级；
    gamma 0.5 抬升中低段，避免偏软照片被打到个位数。
    """
    import math

    if var <= 1:
        return 0.0

    lo, hi = _LOG_RANGE_JPEG if source == "jpeg_preview" else _LOG_RANGE_RAW
    lo_lg, hi_lg = math.log10(lo), math.log10(hi)
    t = (math.log10(var) - lo_lg) / (hi_lg - lo_lg)
    t = max(0.0, min(1.0, t))
    return (t ** _SCORE_GAMMA) * 100.0


def assess(photo: RawPhoto, thresholds: Optional[dict] = None,
           source: str = "raw") -> QualityReport:
    """对一张解码后的照片做完整质量评估

    Args:
        photo: RawPhoto 对象
        thresholds: 自定义阈值（不传按 source 选默认）
        source: "raw" = 全解码图像；"jpeg_preview" = 内嵌 JPEG 预览

    Returns:
        QualityReport
    """
    if thresholds is None:
        thresholds = THRESHOLDS_JPEG if source == "jpeg_preview" else THRESHOLDS_RAW
    t = thresholds
    report = QualityReport()

    if not photo.is_valid:
        report.score = 0.0
        report.issues.append(f"解码错误: {photo.error}")
        return report

    # 1. 清晰度
    report.laplacian_var = measure_sharpness(photo.rgb)
    report.score = _score_from_laplacian(report.laplacian_var, source)

    if report.laplacian_var < t["laplacian_blur"]:
        report.is_blurry = True
        report.issues.append("疑似糊焦/失焦")
    elif report.laplacian_var < t["laplacian_soft"]:
        report.issues.append("偏软（轻微糊或大光圈虚化）")

    # 2. EXIF 辅助维度
    exif = photo.exif
    report.metadata = exif

    # ISO
    iso = exif.get("iso") or exif.get("ISOSpeedRatings") or exif.get("PhotographicSensitivity")
    if iso:
        report.iso = int(iso)
        if report.iso >= t["iso_very_high"]:
            report.issues.append(f"ISO {report.iso} 过高（噪声严重）")
            report.score *= 0.9  # 分数小幅惩罚
        elif report.iso >= t["iso_high"]:
            report.issues.append(f"ISO {report.iso} 偏高")

    # 快门（数值是曝光秒数：1/800s=0.00125，越快数值越小）
    ss = exif.get("shutter_speed") or exif.get("ExposureTime")
    if ss:
        report.shutter_speed = float(ss)
        # 曝光时间"大于"1/30s 才算慢快门（如 1/15s = 0.067s）
        if report.shutter_speed > t["shutter_slow_threshold"]:
            report.issues.append(f"快门 1/{round(1/report.shutter_speed)}s 过慢（手抖风险）")
            if not report.is_blurry:
                report.score *= 0.92

    # 光圈
    fn = exif.get("f_number") or exif.get("FNumber") or exif.get("aperture")
    if fn:
        report.f_number = float(fn)
        if report.f_number <= t["aperture_wide_open"]:
            report.issues.append(f"光圈 f/{report.f_number} 过浅景深（对焦精度要求高）")

    # 焦距
    fl = exif.get("focal_length") or exif.get("FocalLength")
    if fl:
        report.focal_length = float(fl)

    # 3. 美学维度（构图 / 色彩 / 影调 / 主体）
    try:
        from .aesthetics import assess_aesthetic
        aes = assess_aesthetic(photo.rgb)
        report.aesthetic = aes.score
        report.aesthetic_parts = {
            "构图": aes.composition,
            "色彩": aes.color,
            "影调": aes.tone,
            "主体": aes.subject,
        }
        report.aesthetic_notes = aes.notes
    except Exception:
        report.aesthetic = 50.0

    report.score = max(0.0, min(100.0, round(report.score, 1)))
    return report
