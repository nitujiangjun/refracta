"""自动修图：曝光/白平衡基准 + 场景识别 + 胶片推荐

流程：
1. 读缩略图 → 分析亮度、白平衡偏差、肤色/暖色占比
2. 给出建议曝光补偿、色温、色调（写进 SpektraLab sidecar）
3. 按场景推荐胶片 + 相纸，交给 SpektraLab 冲印
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import numpy as np


# 场景 → (胶片, 相纸, 中文名)
FILM_BY_SCENE = {
    "portrait": ("kodak_portra_400", "kodak_portra_endura", "人像"),
    "landscape": ("kodak_ektar_100", "kodak_portra_endura", "风光"),
    "night": ("kodak_portra_800", "kodak_portra_endura", "夜景暗光"),
    "sunset": ("kodak_gold_200", "kodak_portra_endura", "夕阳暖调"),
    "street": ("kodak_ultramax_400", "kodak_portra_endura", "街拍日常"),
    "indoor": ("kodak_portra_800", "kodak_portra_endura", "室内"),
}


@dataclass
class SceneAnalysis:
    """单张照片的自动分析结果"""

    scene: str = "street"
    scene_label: str = "街拍日常"
    film: str = "kodak_ultramax_400"
    print_stock: str = "kodak_portra_endura"
    ev: float = 0.0            # 建议曝光补偿（EV）
    kelvin: int = 5500         # 建议色温
    tint: float = 0.0          # 建议色调偏移
    brightness: float = 0.5    # 中位亮度 0~1
    saturation: float = 0.0    # 平均饱和度 0~1
    warmth: float = 0.0        # 暖色像素占比
    skin: float = 0.0          # 肤色像素占比
    iso: int = 0
    reason: str = ""

    def summary(self) -> str:
        return (f"{self.scene_label} · {self.film.split('_')[-1].upper()} · "
                f"{self.ev:+.1f}EV · {self.kelvin}K")


def analyze(rgb: np.ndarray, exif: Optional[dict] = None) -> SceneAnalysis:
    """分析一张 8bit RGB 图（缩略图即可），给出曝光/白平衡/胶片建议"""
    exif = exif or {}
    a = SceneAnalysis()

    arr = rgb.astype(np.float32) / 255.0
    lum = arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114
    p2, p50, p98 = np.percentile(lum, [2, 50, 98])

    # 1. 曝光基准：中位亮度目标 0.45，限制 ±2 EV
    a.brightness = float(p50)
    a.ev = float(np.clip(np.log2(0.45 / max(p50, 1e-3)), -2.0, 2.0))
    if p98 - p2 < 0.03:      # 极低反差（雾/白墙）少推一点
        a.ev *= 0.5

    # 2. 白平衡：灰度世界
    r_mean = float(arr[..., 0].mean())
    g_mean = float(arr[..., 1].mean())
    b_mean = float(arr[..., 2].mean())
    a.kelvin = int(np.clip(5500.0 * (max(b_mean, 1e-3) / max(r_mean, 1e-3)) ** 0.6,
                           3200, 9500))
    a.tint = float(np.clip(
        math.log2(max(1e-3, (r_mean + b_mean) / 2.0) / max(g_mean, 1e-3)) * 900.0,
        -60, 60))

    # 3. 色调统计
    mx = arr.max(axis=2)
    mn = arr.min(axis=2)
    diff = mx - mn
    a.saturation = float((diff / (mx + 1e-6)).mean())
    a.warmth = _hue_ratio(arr, diff, mx, 15.0, 60.0)
    a.skin = _skin_ratio(arr, lum)
    a.iso = int(exif.get("iso") or 0)

    # 4. 场景判定
    a.scene = _classify(a)
    film, paper, label = FILM_BY_SCENE[a.scene]
    a.film, a.print_stock, a.scene_label = film, paper, label
    a.reason = _reason(a)
    return a


def _classify(a: SceneAnalysis) -> str:
    if a.brightness < 0.12 or (a.iso >= 1600 and a.brightness < 0.3):
        return "night"
    if a.warmth > 0.38 and a.brightness < 0.55:
        return "sunset"
    if a.skin > 0.06:
        return "portrait"
    if a.brightness < 0.22 and a.iso >= 400:
        return "indoor"
    if a.saturation > 0.28 and a.brightness >= 0.4:
        return "landscape"
    return "street"


def _reason(a: SceneAnalysis) -> str:
    parts = [f"亮度 {a.brightness:.2f}", f"饱和 {a.saturation:.2f}"]
    if a.skin > 0.06:
        parts.append(f"肤色 {a.skin * 100:.0f}%")
    if a.warmth > 0.3:
        parts.append(f"暖色 {a.warmth * 100:.0f}%")
    if a.iso:
        parts.append(f"ISO {a.iso}")
    return " · ".join(parts)


def _skin_ratio(arr: np.ndarray, lum: np.ndarray) -> float:
    r = arr[..., 0] * 255.0
    g = arr[..., 1] * 255.0
    b = arr[..., 2] * 255.0
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    mask = (cb > 77) & (cb < 127) & (cr > 133) & (cr < 173) & (lum > 0.2) & (lum < 0.92)
    return float(mask.mean())


def _hue_ratio(arr: np.ndarray, diff: np.ndarray, mx: np.ndarray,
               lo: float, hi: float) -> float:
    """色相落在 [lo, hi] 度区间的像素占比（暖色统计用）"""
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    h = np.zeros_like(mx)
    safe = diff > 1e-6
    mr = (mx == r) & safe
    h[mr] = ((g[mr] - b[mr]) / diff[mr]) % 6.0
    mg = (mx == g) & safe
    h[mg] = (b[mg] - r[mg]) / diff[mg] + 2.0
    mb = (mx == b) & safe
    h[mb] = (r[mb] - g[mb]) / diff[mb] + 4.0
    h = h * 60.0
    return float(((h >= lo) & (h <= hi) & (diff > 0.05)).mean())


def build_patch(a: SceneAnalysis, use_latitude: bool = True,
                is_raw: bool = True) -> dict:
    """生成 SpektraLab 的 edit patch（字段范围已按 schema 校验）

    - RAW：白平衡写解码层 decode.whiteBalance=Custom + 色温/色调
    - 非 RAW（JPEG/TIFF）：解码层不可写，改用 adjustments.temperature/tint
    - 曝光：params.exposureCompensationEV（自动测光后的补偿量，±4）
    """
    patch: dict = {
        "params": {
            "filmStock": a.film,
            "printStock": a.print_stock,
            "autoExposure": True,
            "exposureCompensationEV": round(float(a.ev), 2),
        },
    }
    if is_raw:
        patch["decode"] = {
            "whiteBalance": "Custom",
            "temperature": int(a.kelvin),
            "tint": round(float(a.tint), 1),
        }
    else:
        # 非 RAW 只能走冲印后的调色滑块：色温 5500K 对应 0，±2500K 对应 ±100
        patch["adjustments"] = {
            "temperature": round(max(-100.0, min(100.0, (a.kelvin - 5500) / 25.0)), 1),
            "tint": round(max(-100.0, min(100.0, a.tint * 2.0)), 1),
        }
    if not use_latitude:
        patch["params"]["sceneLatitude"] = {"active": False}
    return patch
