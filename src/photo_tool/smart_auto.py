"""场景自适应一键修图

先识别画面内容，再决定怎么调。识别信号：
  - 人脸检测（YuNet）+ 最大人脸占比 → 人像 / 拍娃（是否有大主体）
  - 逆光程度（人脸亮度 vs 全图亮度）
  - 长直线数量 + 边缘密度 → 城市街景（建筑、街道、门窗、招牌）
  - 天空占比（上半区蓝色 / 高亮低饱和）→ 风光
  - 暗部占比 + 平均亮度 → 夜景

为什么用人脸而不是肤色占比：实测肤色掩膜会把红墙、砖木建筑、秋天黄叶
都算成人脸皮肤，174 张真实样片里 105 张被误判成"拍娃"；人脸检测在同一批
样片上一张都没误检。为什么用长直线判街景：植被色、天空占比、梯度方向
一致性都无法把城市街景和秋林山景分开，而人造结构必然给出大量长直边。

不同场景的差异：
  - 拍娃：按人脸亮度曝光，强压高光（小孩脸最容易爆），肤色保护拉满
  - 人像：按人脸曝光，肤色保护，白平衡排除肤色像素  - 逆光人像：按人脸补曝光，同时压高光、提阴影
  - 扫街：拉对比与清晰度，但暗部只轻提，保住夜街与阴影的氛围
  - 风光：压天空高光、提地面阴影，适度加对比与饱和
  - 夜景：克制提亮（避免噪点爆炸），降噪优先
  - 日常：中性处理，按反差与裁剪率小步修正
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .adjust import AdjustParams, skin_mask
from .face import detect_faces, face_luminance

MAX_EDGE = 900


@dataclass
class SceneInfo:
    kind: str = "normal"
    label: str = "通用"
    skin_ratio: float = 0.0
    sky_ratio: float = 0.0
    backlight: float = 0.0
    mean_lum: float = 0.0
    faces: int = 0                 # 检出人脸数量
    face_ratio: float = 0.0        # 最大人脸面积占比（判断主体多近）
    face_lum: float = 0.0          # 人脸平均亮度（按脸曝光）
    lines: int = 0                 # 长直线数量（人造结构）
    edge: float = 0.0              # 强边缘占比
    haze: float = 0.0              # 灰蒙 / 雾霾程度（0~1）
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [self.label]
        if self.faces:
            parts.append(f"人脸{self.faces}张·{self.face_ratio * 100:.0f}%")
        if self.sky_ratio > 0.05:
            parts.append(f"天空{self.sky_ratio * 100:.0f}%")
        if self.backlight > 0.10:
            parts.append(f"逆光{self.backlight:+.2f}")
        if self.haze > 0.30:
            parts.append(f"灰蒙{self.haze:.2f}")
        return " · ".join(parts)


def _downscale(rgb: np.ndarray, max_edge: int = MAX_EDGE) -> np.ndarray:
    h, w = rgb.shape[:2]
    s = max_edge / max(h, w)
    if s < 1:
        return cv2.resize(rgb, (max(1, int(w * s)), max(1, int(h * s))),
                          interpolation=cv2.INTER_AREA)
    return rgb


def _structure(lum: np.ndarray) -> tuple[int, float]:
    """长直线数量 + 强边缘占比（判别人造结构的稳定信号）

    实测植被色 / 天空占比 / 梯度方向一致性都无法分开城市街景与秋林山景，
    而建筑、街道、门窗、招牌必然产生大量长直边，山水天空几乎没有。
    """
    gray = (np.clip(lum, 0.0, 1.0) * 255).astype(np.uint8)
    h, w = gray.shape[:2]
    canny = cv2.Canny(gray, 60, 160)
    lines = cv2.HoughLinesP(
        canny, 1, np.pi / 180, threshold=60,
        minLineLength=max(8, int(min(h, w) * 0.10)), maxLineGap=8)
    n_lines = 0 if lines is None else int(lines.reshape(-1, 4).shape[0])
    mag = np.hypot(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3),
                   cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)) / 255.0
    return n_lines, float((mag > 0.16).mean())


def detect_scene(rgb: np.ndarray) -> SceneInfo:
    """识别画面类型（人像 / 逆光人像 / 风光 / 夜景 / 通用）"""
    info = SceneInfo()
    if rgb is None or getattr(rgb, "size", 0) == 0:
        return info
    small = _downscale(np.asarray(rgb))
    f = small.astype(np.float32) / 255.0
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    h, w = lum.shape
    if h < 8 or w < 8:
        return info

    skin = skin_mask(small) > 96
    info.skin_ratio = float(skin.mean())

    top = np.zeros_like(lum, dtype=bool)
    top[: max(1, h // 2)] = True
    bluish = (b > r + 0.02) & (b > g) & (b > 0.30)
    bright_flat = (lum > 0.65) & ((f.max(axis=2) - f.min(axis=2)) < 0.30)
    info.sky_ratio = float((top & (bluish | bright_flat)).mean())

    info.mean_lum = float(lum.mean())

    cy0, cy1 = h // 4, 3 * h // 4
    cx0, cx1 = w // 4, 3 * w // 4
    center = np.zeros_like(lum, dtype=bool)
    center[cy0:cy1, cx0:cx1] = True

    # 人脸：判断"画面里有没有人、人多近"的唯一可靠信号
    faces = detect_faces(small)
    if faces:
        primary = faces[0]
        info.faces = len(faces)
        info.face_ratio = primary.area / float(lum.size)
        info.face_lum = face_luminance(small, primary)
        # 逆光：人脸比整体画面暗多少
        info.backlight = info.mean_lum - info.face_lum
    else:
        fg = lum[skin] if int(skin.sum()) > 200 else lum[center]
        bg = lum[~center]
        if fg.size and bg.size:
            info.backlight = float(bg.mean() - fg.mean())

    dark_ratio = float((lum < 0.12).mean())
    info.lines, info.edge = _structure(lum)

    # 灰蒙 / 雾霾：暗通道整体不够暗（本该有近黑像素）+ 反差偏低
    if info.mean_lum > 0.22:
        dark = cv2.erode(f.min(axis=2), np.ones((7, 7), np.uint8))
        info.haze = float(
            np.clip((float(dark.mean()) - 0.15) / 0.40, 0.0, 1.0)
            * np.clip((0.26 - float(lum.std())) / 0.14, 0.0, 1.0))

    if info.mean_lum < 0.20 or (info.mean_lum < 0.30 and dark_ratio > 0.55):
        info.kind = "night"
    elif info.face_ratio >= 0.04 and info.mean_lum > 0.24:
        # 人脸占画面 4% 以上 → 近景人像 / 拍娃
        info.kind = "kids"
    elif info.face_ratio >= 0.008:
        info.kind = "backlit_portrait" if info.backlight > 0.15 else "portrait"
    elif info.mean_lum > 0.18 and (info.lines >= 120 or info.edge >= 0.30):
        # 大量长直边 → 城市街景（建筑 / 街道 / 门窗 / 招牌）
        info.kind = "street"
    elif info.sky_ratio > 0.18 and info.lines < 120 and info.edge < 0.30:
        # 天空占比大且几乎没有人造结构 → 风光
        info.kind = "landscape"
    else:
        info.kind = "normal"

    info.label = {
        "night": "夜景",
        "kids": "拍娃",
        "portrait": "人像",
        "backlit_portrait": "逆光人像",
        "landscape": "风光",
        "street": "扫街",
        "normal": "日常",
    }[info.kind]

    if info.kind == "night":
        info.notes.append("画面偏暗，提亮会带出噪点")
    if info.kind == "backlit_portrait":
        info.notes.append("主体比背景暗，按人脸曝光")
    if info.kind == "kids":
        info.notes.append("主体占比大，按人脸曝光并强压高光")
    if info.kind == "street":
        info.notes.append("结构密集，保留暗部氛围，主拉对比与清晰度")
    if info.faces and info.kind in ("kids", "portrait", "backlit_portrait"):
        info.notes.append("检测到人脸，已开启肤色保护")
    return info


def recommend_film(scene: SceneInfo) -> str:
    """按场景推荐胶片预设（film.py 中的 name）"""
    return {
        "kids": "film_portra_400",
        "portrait": "film_portra_400",
        "backlit_portrait": "film_portra_400",
        "landscape": "film_ektar_100",
        "night": "film_cinestill_800t",
        "street": "look_ricoh_positive",
        "normal": "film_portra_160",
    }.get(scene.kind, "film_portra_400")


def smart_adjust(rgb: np.ndarray,
                 iso: int | None = None) -> tuple[AdjustParams, SceneInfo]:
    """场景自适应的一键修图参数"""
    scene = detect_scene(rgb)
    p = AdjustParams()
    if rgb is None or getattr(rgb, "size", 0) == 0:
        return p, scene

    arr = _downscale(np.asarray(rgb))
    f = arr.astype(np.float32) / 255.0
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b

    # ---- 曝光：人像/拍娃按人脸，扫街略压高光，夜景克制 ----
    if scene.kind in ("portrait", "backlit_portrait", "kids") and scene.face_lum > 0.03:
        base_l = scene.face_lum
        target = {"portrait": 0.50, "backlit_portrait": 0.54, "kids": 0.52}[scene.kind]
        lo_ev, hi_ev = -1.5, 1.8
    elif scene.kind == "night":
        base_l = max(scene.mean_lum, 0.06)
        target = 0.30
        lo_ev, hi_ev = 0.0, 1.2
    elif scene.kind == "street":
        base_l = scene.mean_lum
        target = 0.44
        lo_ev, hi_ev = -1.0, 1.2
    else:
        base_l = scene.mean_lum
        target = 0.46
        lo_ev, hi_ev = -1.5, 1.5
    p.exposure = round(max(lo_ev, min(hi_ev,
                                     math.log2(target / max(0.03, base_l)))), 2)

    # ---- 白平衡：人像排除肤色像素，风光限制幅度 ----
    skin = skin_mask(arr) > 96
    if scene.skin_ratio > 0.05 and int((~skin).sum()) > 1000:
        sel = ~skin
        means = np.array([r[sel].mean(), g[sel].mean(), b[sel].mean()],
                         dtype=np.float32)
    else:
        means = np.array([r.mean(), g.mean(), b.mean()], dtype=np.float32)
    means = means + 1e-6
    p.temp = round(max(-30.0, min(30.0, math.log2(float(means[2] / means[0])) * 55.0)), 1)
    p.tint = round(max(-25.0, min(25.0, math.log2(
        max(1e-6, float((means[0] + means[2]) / 2.0) / float(means[1]))) * 45.0)), 1)
    if scene.kind in ("landscape", "street"):
        p.temp = max(-20.0, min(20.0, p.temp))

    # ---- 影调 ----
    std_l = float(lum.std())
    clip_hi = float((lum > 0.96).mean())
    clip_lo = float((lum < 0.04).mean())

    if scene.kind == "backlit_portrait":
        p.highlights = -round(max(25.0, min(65.0, 25.0 + scene.backlight * 160.0)), 1)
        p.shadows = round(max(20.0, min(55.0, 20.0 + scene.backlight * 120.0)), 1)
        p.contrast = 6.0
        p.skin_protect = 55.0
        p.local_boost = 45.0
        p.subject_pop = 25.0
    elif scene.kind == "portrait":
        p.highlights = -18.0 if clip_hi > 0.015 else -8.0
        p.shadows = 12.0
        if std_l < 0.18:
            p.contrast = round(min(22.0, (0.18 - std_l) * 220.0), 1)
        p.skin_protect = 40.0
        p.subject_pop = 18.0
    elif scene.kind == "kids":
        # 孩子脸最容易过曝：强压高光 + 肤色保护 60 + 局部提亮暗部
        p.highlights = -round(max(16.0, min(42.0, 16.0 + clip_hi * 520.0)), 1)
        # 逆光/顶光下脸在阴影里，按暗多少补阴影
        p.shadows = round(max(12.0, min(46.0, 12.0 + max(0.0, scene.backlight) * 110.0)), 1)
        p.contrast = 5.0
        p.skin_protect = 60.0
        p.local_boost = 20.0
        p.subject_pop = 22.0
        if scene.mean_lum < 0.32:
            # 室内暗光抓拍：让模型补暗部，肤色保护同时压住高光
            p.ai_lowlight = round(min(30.0, (0.32 - scene.mean_lum) * 100.0), 1)
            p.local_boost = 10.0
    elif scene.kind == "street":
        # 扫街：拉开力度但不提暗部，保留夜色与阴影氛围
        p.contrast = round(min(24.0, 10.0 + std_l * 40.0), 1)
        p.highlights = -round(min(35.0, 12.0 + clip_hi * 400.0), 1)
        p.shadows = 6.0
        p.local_boost = 12.0 if scene.mean_lum < 0.40 else 0.0
        if scene.sky_ratio > 0.35:
            # 天空占比高（多为城市天际线/黄昏），别往硬调上推
            p.contrast = min(p.contrast, 14.0)
    elif scene.kind == "landscape":
        p.highlights = -round(min(55.0, 15.0 + clip_hi * 450.0), 1)
        p.shadows = round(min(40.0, 12.0 + clip_lo * 260.0), 1)
        p.contrast = 12.0
    elif scene.kind == "night":
        p.shadows = 22.0
        p.highlights = -10.0
        p.contrast = 8.0
        p.denoise_luma = 32.0
        p.denoise_chroma = 22.0
        p.ai_lowlight = 35.0
        p.local_boost = 20.0
        p.subject_pop = 10.0
    else:
        if std_l < 0.20:
            p.contrast = round(min(45.0, (0.20 - std_l) * 320.0), 1)
        if clip_hi > 0.02:
            p.highlights = -round(min(60.0, clip_hi * 500.0), 1)
        if clip_lo > 0.08:
            p.shadows = round(min(55.0, clip_lo * 260.0), 1)
        # 室内暗光日常：只拉曝光会灰，交给模型补暗部再提阴影
        if scene.mean_lum < 0.30:
            p.shadows = max(p.shadows, 22.0)
            p.ai_lowlight = round(min(35.0, (0.32 - scene.mean_lum) * 120.0), 1)

    # ---- 色彩 ----
    sat = float((f.max(axis=2) - f.min(axis=2)).mean())
    if scene.kind in ("portrait", "backlit_portrait"):
        if sat < 0.22:
            p.vibrance = round(min(22.0, (0.22 - sat) * 110.0), 1)
        elif sat > 0.50:
            p.saturation = -round(min(12.0, (sat - 0.50) * 80.0), 1)
    elif scene.kind == "kids":
        # 孩子皮肤要自然：轻自然饱和，并整体降一点饱和避免"塑料感"
        p.vibrance = 10.0
        p.saturation = -4.0
    elif scene.kind == "street":
        # 街拍降饱和更有味道，重点靠清晰度与对比撑起来
        p.vibrance = 14.0
        p.saturation = -6.0
    elif scene.kind == "landscape":
        p.vibrance = 16.0
        p.saturation = 4.0
    else:
        if sat < 0.28:
            p.vibrance = round(min(35.0, (0.28 - sat) * 140.0), 1)
        elif sat > 0.45:
            p.saturation = -round(min(20.0, (sat - 0.45) * 100.0), 1)

    # ---- 细节 ----
    if scene.kind == "night":
        p.clarity = 4.0
        p.sharpen = 10.0
    elif scene.kind in ("portrait", "backlit_portrait"):
        p.clarity = 8.0
        p.sharpen = 18.0
    elif scene.kind == "kids":
        # 拍娃多半手持抓拍：轻清晰 + 适度锐化，避免皮肤发糙
        p.clarity = 4.0
        p.sharpen = 12.0
    elif scene.kind == "street":
        # 天空占比高时收一档，避免把城市天际线/黄昏推成硬调
        p.clarity = 12.0 if scene.sky_ratio > 0.35 else 22.0
        p.sharpen = 16.0
    else:
        # 日常：室内暗光多点清晰度，明亮场景保持中性
        p.clarity = 14.0 if scene.mean_lum < 0.30 else 12.0
        p.sharpen = 24.0

    # 抓拍场景 ISO 偏高，降噪更积极一些
    if scene.kind == "kids" and (iso or 0) >= 1600:
        p.denoise_luma = max(p.denoise_luma, 24.0)
        p.denoise_chroma = max(p.denoise_chroma, 18.0)

    if iso and iso >= 3200:
        luma = 26.0 if iso < 6400 else 40.0
        chroma = 18.0 if iso < 6400 else 30.0
        p.denoise_luma = max(p.denoise_luma, luma)
        p.denoise_chroma = max(p.denoise_chroma, chroma)

    # 人像美化：只对人像 / 拍娃，力度按人脸占比与逆光程度给
    if scene.faces and scene.kind in ("kids", "portrait", "backlit_portrait"):
        p.whiten = round(min(30.0, 9.0 + scene.face_ratio * 220.0
                             + max(0.0, scene.backlight) * 30.0), 1)
        p.smooth_skin = round(min(40.0, 12.0 + scene.face_ratio * 300.0), 1)

    # 除雾：灰蒙 / 雾霾天。除雾自带提对比与去灰，回收一点对比避免过硬
    if scene.haze > 0.30 and scene.kind != "night":
        p.dehaze = round(min(45.0, 12.0 + scene.haze * 45.0), 1)
        p.contrast = max(0.0, p.contrast - 6.0)
        scene.notes.append("画面灰蒙，已加除雾")

    return p, scene
