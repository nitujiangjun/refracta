"""胶片渲染引擎：真正的胶片响应，而不是在成品图上叠参数

处理流程（全部在**线性光空间**，这是与旧版最大的区别）：
  sRGB → 线性
  → 曝光 / 白平衡（线性增益）
  → 负片感光层：H&D 特性曲线（对比 + 高光 roll-off + 暗部 toe）
  → 染料层：3×3 密度矩阵（通道交叉）+ 阴影/高光分层染色
  → 高光泛光 halation（可选）
  → 印相：相纸色温与二次对比
  → 颗粒 / 暗角 / 褪色 / 饱和度
  → 回 sRGB

因为曲线与矩阵发生在色调映射之前，暗部、高光、肤色会分别被不同地重塑，
不会像"叠滤镜"那样整体偏色。
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image


@dataclass
class FilmParams:
    """一种胶片的完整特性参数"""
    name: str
    display_name: str
    # 曝光 / 白平衡
    exposure: float = 0.0
    temperature: float = 0.0        # -100..100
    tint: float = 0.0
    # 负片特性曲线
    contrast: float = 1.0           # 1.0 基准，越大越陡
    gamma: float = 1.0              # 中间调亮度
    toe: float = 0.25               # 暗部压缩（越大越不死黑）
    shoulder: float = 0.55          # 高光 roll-off（越大越柔）
    lift: float = 0.0               # 提黑（褪色感）
    # 染料矩阵（3×3，主对角线为 1，其余为通道交叉量）
    matrix: tuple = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    # 分层染色（线性域加法，单位很小）
    shadow_tint: tuple = (0.0, 0.0, 0.0)
    highlight_tint: tuple = (0.0, 0.0, 0.0)
    tint_strength: float = 0.0
    # 印相
    print_warmth: float = 0.0       # 相纸暖调 -1..1
    print_contrast: float = 1.0
    # 风格化
    saturation: float = 1.0
    vibrance: float = 0.0
    halation: float = 0.0           # 高光红晕 0..1
    grain: float = 0.0              # 颗粒 0..1
    vignette: float = 0.0           # 暗角 0..1
    grayscale: bool = False
    mono_tint: tuple = (0.0, 0.0, 0.0)   # 单色调色（乘法，负值压通道）
    channel_swap: tuple = (0, 1, 2)      # 通道互换（红外等伪彩）
    group: str = "胶片模拟"               # 界面分组
    # 说明文字（界面展示）
    note: str = ""


FILM_STOCKS: dict[str, FilmParams] = {}


def _register(p: FilmParams) -> FilmParams:
    FILM_STOCKS[p.name] = p
    return p


# ---------------- 彩色负片 ----------------

_register(FilmParams(
    name="film_portra_400",
    display_name="Portra 400 · 柔和人像",
    exposure=0.05, temperature=8, tint=2,
    contrast=0.95, gamma=1.04, toe=0.30, shoulder=0.72,
    matrix=((1.0, 0.03, -0.02), (0.01, 1.0, 0.0), (-0.02, 0.04, 1.0)),
    shadow_tint=(0.004, 0.006, 0.010), highlight_tint=(0.012, 0.008, 0.0),
    tint_strength=0.9, print_warmth=0.25,
    saturation=1.02, vibrance=0.12, grain=0.14, vignette=0.06,
    note="偏暖肤色、高光极柔，人像不会死白",
))

_register(FilmParams(
    name="film_portra_160",
    display_name="Portra 160 · 淡雅通透",
    temperature=4, tint=1,
    contrast=0.90, gamma=1.02, toe=0.34, shoulder=0.80,
    matrix=((1.0, 0.02, -0.01), (0.0, 1.0, 0.01), (-0.01, 0.02, 1.0)),
    shadow_tint=(0.003, 0.005, 0.008), highlight_tint=(0.008, 0.007, 0.002),
    tint_strength=0.8, print_warmth=0.18,
    saturation=0.98, grain=0.07, vignette=0.04,
    note="低饱和低反差，皮肤与天空过渡细腻",
))

_register(FilmParams(
    name="film_ektar_100",
    display_name="Ektar 100 · 浓郁风光",
    temperature=-6, tint=0,
    contrast=1.22, gamma=0.99, toe=0.18, shoulder=0.40,
    matrix=((1.0, -0.04, 0.02), (-0.02, 1.0, -0.02), (0.02, -0.03, 1.0)),
    shadow_tint=(0.002, 0.004, 0.012), highlight_tint=(0.008, 0.006, 0.0),
    tint_strength=1.0, print_warmth=0.05,
    saturation=1.18, vibrance=0.18, grain=0.05, vignette=0.08,
    note="最浓郁的正片感，红蓝分离度高",
))

_register(FilmParams(
    name="film_velvia_50",
    display_name="Velvia 50 · 极高饱和",
    temperature=-2, tint=0,
    contrast=1.36, gamma=0.96, toe=0.12, shoulder=0.28,
    matrix=((1.0, -0.06, 0.03), (-0.03, 1.0, -0.04), (0.03, -0.05, 1.0)),
    shadow_tint=(0.0, 0.002, 0.014), highlight_tint=(0.010, 0.004, 0.0),
    tint_strength=1.0, print_warmth=0.0,
    saturation=1.32, vibrance=0.10, grain=0.03, vignette=0.10,
    note="风光专用，天空与植被浓到夸张",
))

_register(FilmParams(
    name="film_pro_400h",
    display_name="Pro 400H · 薄荷淡绿",
    temperature=2, tint=-3,
    contrast=0.88, gamma=1.06, toe=0.36, shoulder=0.82,
    matrix=((1.0, 0.02, -0.03), (0.0, 1.0, 0.0), (-0.02, 0.05, 1.0)),
    shadow_tint=(0.0, 0.008, 0.010), highlight_tint=(0.004, 0.012, 0.006),
    tint_strength=1.0, print_warmth=0.10,
    saturation=0.94, grain=0.10, vignette=0.05,
    note="日系淡雅，绿青倾向，适合阴天与人像",
))

_register(FilmParams(
    name="film_superia_400",
    display_name="Superia 400 · 青绿街拍",
    temperature=-4, tint=-2,
    contrast=1.08, gamma=1.0, toe=0.22, shoulder=0.52,
    matrix=((1.0, -0.02, -0.02), (0.0, 1.0, 0.02), (0.0, 0.03, 1.0)),
    shadow_tint=(0.0, 0.006, 0.012), highlight_tint=(0.006, 0.010, 0.004),
    tint_strength=1.0, print_warmth=-0.05,
    saturation=1.10, grain=0.18, vignette=0.07,
    note="便宜胶片的粗粝感，街拍氛围强",
))

_register(FilmParams(
    name="film_cinestill_800t",
    display_name="CineStill 800T · 夜色冷光",
    temperature=-22, tint=4,
    contrast=1.05, gamma=1.02, toe=0.28, shoulder=0.62,
    matrix=((1.0, 0.0, -0.04), (0.0, 1.0, 0.02), (0.02, 0.02, 1.0)),
    shadow_tint=(0.0, 0.004, 0.016), highlight_tint=(0.020, 0.008, 0.0),
    tint_strength=1.1, print_warmth=-0.15,
    saturation=1.06, halation=0.55, grain=0.26, vignette=0.14,
    note="夜景冷调 + 高光红晕，都市夜色首选",
))

_register(FilmParams(
    name="film_kodachrome_64",
    display_name="Kodachrome 64 · 红金对比",
    temperature=6, tint=3,
    contrast=1.28, gamma=0.98, toe=0.14, shoulder=0.34,
    matrix=((1.0, 0.02, -0.03), (0.0, 1.0, -0.02), (-0.02, 0.0, 1.0)),
    shadow_tint=(0.006, 0.002, 0.004), highlight_tint=(0.014, 0.008, 0.0),
    tint_strength=1.0, print_warmth=0.30,
    saturation=1.16, grain=0.06, vignette=0.12,
    note="老柯达的红金色调，对比硬、记忆感强",
))

# ---------------- 黑白 ----------------

_register(FilmParams(
    name="film_trix_400",
    display_name="Tri-X 400 · 硬朗黑白",
    contrast=1.32, gamma=0.98, toe=0.10, shoulder=0.30,
    matrix=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    tint_strength=0.0, print_warmth=0.10,
    saturation=0.0, grayscale=True, grain=0.42, vignette=0.12,
    note="新闻摄影的硬反差与粗颗粒",
))

_register(FilmParams(
    name="film_hp5",
    display_name="HP5 Plus · 柔和黑白",
    contrast=1.05, gamma=1.05, toe=0.28, shoulder=0.58,
    tint_strength=0.0, print_warmth=0.06,
    saturation=0.0, grayscale=True, grain=0.30, vignette=0.08,
    note="宽容度高，暗部层次保留得多",
))


# ---------------- 电影调色 ----------------

_register(FilmParams(
    name="look_teal_orange",
    display_name="青橙电影 · Teal & Orange",
    group="电影调色",
    contrast=1.18, gamma=1.0, toe=0.30, shoulder=0.50,
    matrix=((1.0, 0.04, -0.05), (-0.02, 1.0, -0.02), (-0.04, 0.06, 1.02)),
    shadow_tint=(0.0, 0.012, 0.020), highlight_tint=(0.022, 0.008, -0.004),
    tint_strength=1.2, print_warmth=0.12,
    saturation=1.08, vibrance=0.15, vignette=0.12,
    note="阴影压青、高光偏橙，肤色被单独托出",
))

_register(FilmParams(
    name="look_kodak_2383",
    display_name="Kodak 2383 · 电影印片",
    group="电影调色",
    contrast=1.24, gamma=0.99, toe=0.22, shoulder=0.62,
    matrix=((1.0, 0.02, -0.03), (0.0, 1.0, -0.01), (-0.02, 0.03, 1.0)),
    shadow_tint=(-0.002, 0.010, 0.018), highlight_tint=(0.016, 0.010, 0.004),
    tint_strength=1.1, print_warmth=0.20,
    saturation=1.05, grain=0.08, vignette=0.10,
    note="影院放映的暖白与青黑，最稳的电影底子",
))

_register(FilmParams(
    name="look_fuji_3510",
    display_name="Fuji 3510 · 绿调印片",
    group="电影调色",
    contrast=1.14, gamma=1.01, toe=0.26, shoulder=0.58,
    shadow_tint=(0.0, 0.012, 0.008), highlight_tint=(0.006, 0.014, 0.0),
    tint_strength=1.1, print_warmth=0.05,
    saturation=1.02, grain=0.10, vignette=0.10,
    note="偏绿的日式印片，森林与室内很讨喜",
))

_register(FilmParams(
    name="look_bleach_bypass",
    display_name="漂白旁路 · Bleach Bypass",
    group="电影调色",
    contrast=1.42, gamma=0.97, toe=0.16, shoulder=0.34,
    print_contrast=1.15,
    saturation=0.62, grain=0.16, vignette=0.14,
    note="低饱和高反差，战争片的冷硬质感",
))

_register(FilmParams(
    name="look_day_for_night",
    display_name="白日转夜 · Day for Night",
    group="电影调色",
    exposure=-1.15, temperature=-30, tint=2,
    contrast=1.16, toe=0.20, shoulder=0.55,
    shadow_tint=(0.0, 0.008, 0.024), highlight_tint=(0.006, 0.012, 0.020),
    tint_strength=1.3, print_warmth=-0.18,
    saturation=0.82, vignette=0.28,
    note="压暗 + 冷蓝，白天拍出夜色",
))

_register(FilmParams(
    name="look_cross_process",
    display_name="交叉冲洗 · Cross Process",
    group="电影调色",
    contrast=1.40, gamma=0.98, toe=0.14, shoulder=0.30,
    matrix=((1.0, -0.06, 0.04), (-0.04, 1.0, -0.03), (0.03, -0.05, 1.0)),
    shadow_tint=(0.0, 0.016, 0.026), highlight_tint=(0.030, 0.004, -0.010),
    tint_strength=1.4, print_warmth=0.0,
    saturation=1.26, grain=0.20, vignette=0.16,
    note="高光偏黄绿、阴影偏青，冲洗事故的经典色",
))

_register(FilmParams(
    name="look_neon_night",
    display_name="赛博霓虹 · Neon Night",
    group="电影调色",
    exposure=0.10, temperature=-20, tint=5,
    contrast=1.25, toe=0.24, shoulder=0.48,
    shadow_tint=(0.022, 0.0, 0.030), highlight_tint=(0.0, 0.016, 0.028),
    tint_strength=1.25, print_warmth=-0.10,
    saturation=1.22, halation=0.35, grain=0.14, vignette=0.20,
    note="紫青分离 + 高光泛光，夜街氛围",
))


# ---------------- 风格化 / 特殊工艺 ----------------

_register(FilmParams(
    name="look_cyanotype",
    display_name="蓝晒 · Cyanotype",
    group="特殊工艺",
    contrast=1.10, gamma=1.02, toe=0.24, shoulder=0.60,
    grayscale=True, mono_tint=(-0.34, -0.06, 0.30), lift=0.06,
    grain=0.18, vignette=0.12,
    note="普鲁士蓝单色，古典蓝晒工艺",
))

_register(FilmParams(
    name="look_sepia",
    display_name="棕褐 · Sepia",
    group="特殊工艺",
    contrast=1.06, gamma=1.04, toe=0.26, shoulder=0.66,
    grayscale=True, mono_tint=(0.20, 0.07, -0.12), lift=0.05,
    grain=0.14, vignette=0.14,
    note="暖棕单色，老照片质感",
))

_register(FilmParams(
    name="look_infrared",
    display_name="红外 · Aerochrome",
    group="特殊工艺",
    contrast=1.20, gamma=1.0, toe=0.20, shoulder=0.46,
    channel_swap=(1, 2, 0),
    shadow_tint=(0.006, 0.0, 0.008), highlight_tint=(0.014, 0.006, 0.0),
    tint_strength=0.8, print_warmth=0.10,
    saturation=1.12, grain=0.10,
    note="植被变红、天空转青的伪彩红外",
))

_register(FilmParams(
    name="look_leica_m9",
    display_name="德味 CCD · Leica M9",
    group="特殊工艺",
    contrast=1.12, gamma=1.0, toe=0.24, shoulder=0.58,
    matrix=((1.0, 0.03, -0.02), (0.0, 1.0, 0.0), (-0.02, 0.02, 1.0)),
    shadow_tint=(0.005, 0.002, 0.0), highlight_tint=(0.012, 0.006, 0.0),
    tint_strength=1.0, print_warmth=0.26,
    saturation=1.12, vibrance=0.12, vignette=0.08,
    note="浓郁红金与奶油高光，CCD 的厚实感",
))

_register(FilmParams(
    name="look_ricoh_positive",
    display_name="理光正片 · GR Positive",
    group="特殊工艺",
    contrast=1.30, temperature=-3, gamma=0.99, toe=0.18, shoulder=0.40,
    shadow_tint=(0.0, 0.008, 0.014), highlight_tint=(0.014, 0.010, 0.004),
    tint_strength=1.0, print_warmth=0.08,
    saturation=1.06, grain=0.12, vignette=0.16,
    note="高反差青绿街拍，GR 的正片模式",
))


# ---------------- 曲线与颜色变换 ----------------

def _to_linear(arr: np.ndarray) -> np.ndarray:
    return np.where(arr <= 0.04045, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)


def _to_srgb(lin: np.ndarray) -> np.ndarray:
    lin = np.clip(lin, 0.0, 1.0)
    return np.where(lin <= 0.0031308, lin * 12.92,
                    1.055 * lin ** (1.0 / 2.4) - 0.055)


def _sigmoid(x: np.ndarray, k: float) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-k * (x - 0.5)))


def _hd_curve(x: np.ndarray, p: FilmParams) -> np.ndarray:
    """H&D 特性曲线：中间调 S 形 + 高光 roll-off + 暗部 toe（端点保持 0/1）"""
    x = np.clip(x, 0.0, 1.0)
    if p.gamma != 1.0:
        x = np.power(x, p.gamma)

    # 中间调 S 曲线：归一化 sigmoid，保证 0→0、1→1
    if p.contrast != 1.0:
        k = 4.5 * (p.contrast - 1.0)
        if abs(k) > 1e-4:
            if k > 0:
                s = _sigmoid(x, k)
                lo = float(_sigmoid(np.array(0.0), k))
                hi = float(_sigmoid(np.array(1.0), k))
                s = (s - lo) / max(1e-6, hi - lo)
            else:
                s = 0.5 + (x - 0.5) * (1.0 + k * 0.8)   # 低对比：向中间调收缩
            x = x * 0.45 + np.clip(s, 0.0, 1.0) * 0.55

    # 高光 roll-off：仅在高光段生效，接近白时斜率趋零，白点不动
    if p.shoulder > 0.0:
        w = np.clip((x - 0.55) / 0.45, 0.0, 1.0) ** 2
        soft = 1.0 - np.power(np.clip(1.0 - x, 0.0, 1.0), 1.0 + p.shoulder * 0.9)
        x = x * (1.0 - w) + soft * w

    # 暗部 toe：压深黑位，黑点不动
    if p.toe > 0.0:
        x = np.power(x, 1.0 + p.toe * 0.45)

    # 提黑（褪色感）
    if p.lift > 0.0:
        x = x + p.lift * (1.0 - x) * 0.5

    return np.clip(x, 0.0, 1.0)


def _apply_matrix(lin: np.ndarray, matrix) -> np.ndarray:
    m = np.asarray(matrix, dtype=np.float32)
    return np.einsum("...c,cd->...d", lin, m)


def _halation(lin: np.ndarray, amount: float) -> np.ndarray:
    """高光红晕：亮部溢出到周围，胶片感的关键之一"""
    if amount <= 0.0:
        return lin
    lum = lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722
    hot = np.clip(lum - 0.70, 0.0, 1.0)
    if float(hot.max()) <= 1e-4:
        return lin
    blur = cv2.GaussianBlur(hot, (0, 0), 6.0)
    out = lin.copy()
    out[..., 0] += blur * amount * 0.16
    out[..., 1] += blur * amount * 0.05
    return out


def _grain(arr: np.ndarray, amount: float) -> np.ndarray:
    """颗粒：按亮度调制，暗部更明显"""
    if amount <= 0.0:
        return arr
    rng = np.random.default_rng(20240601)
    h, w = arr.shape[:2]
    noise = rng.normal(0.0, 1.0, (h, w)).astype(np.float32)
    noise = cv2.GaussianBlur(noise, (0, 0), 0.6)
    lum = arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114
    weight = 1.15 - lum
    return arr + (noise * amount * 0.045 * weight)[..., None]


def _vignette(arr: np.ndarray, amount: float) -> np.ndarray:
    if amount <= 0.0:
        return arr
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    r = np.sqrt(((xx - cx) / max(cx, 1)) ** 2 + ((yy - cy) / max(cy, 1)) ** 2)
    mask = np.clip(1.0 - amount * np.clip((r - 0.55) / 0.75, 0.0, 1.0) ** 1.6, 0.0, 1.0)
    return arr * mask[..., None]


def apply_film(img: Image.Image, p: FilmParams, strength: float = 1.0) -> Image.Image:
    """把胶片特性作用到图片上（线性空间渲染 + 强度混合）"""
    rgb = img.convert("RGB")
    base = np.asarray(rgb, dtype=np.float32) / 255.0
    lin = _to_linear(base)

    # 0. 通道互换（红外等伪彩效果）
    if tuple(p.channel_swap) != (0, 1, 2):
        lin = lin[..., list(p.channel_swap)]

    # 1. 曝光 / 白平衡（线性增益）
    if p.exposure:
        lin = lin * (2.0 ** p.exposure)
    if p.temperature or p.tint:
        t = p.temperature / 200.0
        ti = p.tint / 200.0
        lin[..., 0] *= (1.0 + t)
        lin[..., 2] *= (1.0 - t)
        lin[..., 1] *= (1.0 - ti)

    # 2. 负片感光曲线（分通道做，制造真实的色彩分离）
    lin = np.stack([
        _hd_curve(lin[..., 0], p),
        _hd_curve(lin[..., 1], p),
        _hd_curve(lin[..., 2], p),
    ], axis=-1)

    # 3. 染料矩阵（通道交叉）
    lin = _apply_matrix(lin, p.matrix)

    # 4. 分层染色：阴影与高光染不同颜色
    if p.tint_strength > 0.0:
        lum = lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722
        shadow_w = np.clip(1.0 - lum / 0.45, 0.0, 1.0) ** 1.5
        high_w = np.clip((lum - 0.55) / 0.45, 0.0, 1.0) ** 1.5
        lin = lin + (np.asarray(p.shadow_tint, dtype=np.float32) *
                     shadow_w[..., None] * p.tint_strength)
        lin = lin + (np.asarray(p.highlight_tint, dtype=np.float32) *
                     high_w[..., None] * p.tint_strength)

    # 5. 高光泛光
    lin = _halation(lin, p.halation)

    # 6. 印相：相纸对比 + 暖调
    if p.print_contrast != 1.0:
        lin = np.clip(lin, 0.0, 1.0) ** (1.0 / max(0.2, p.print_contrast))
    if p.print_warmth:
        w = p.print_warmth * 0.06
        lin[..., 0] *= (1.0 + w)
        lin[..., 2] *= (1.0 - w)

    out = _to_srgb(lin)

    # 7. 色彩与质感（显示空间）
    if p.grayscale:
        g = out[..., 0] * 0.299 + out[..., 1] * 0.587 + out[..., 2] * 0.114
        if any(abs(v) > 1e-4 for v in p.mono_tint):
            tint = np.asarray(p.mono_tint, dtype=np.float32)
            out = np.clip(g[..., None] * (1.0 + tint), 0.0, 1.0)
        else:
            out = np.stack([g, g, g], axis=-1)
    else:
        lum = out[..., 0] * 0.299 + out[..., 1] * 0.587 + out[..., 2] * 0.114
        if p.saturation != 1.0:
            out = lum[..., None] + (out - lum[..., None]) * p.saturation
        if p.vibrance:
            sat = out.max(axis=2) - out.min(axis=2)
            weight = (1.0 - sat)[..., None]
            out = out + (out - lum[..., None]) * p.vibrance * weight

    out = np.clip(out + p.lift * 0.5, 0.0, 1.0)
    out = _grain(out, p.grain)
    out = _vignette(out, p.vignette)
    out = np.clip(out, 0.0, 1.0)

    if strength < 1.0:
        out = base * (1.0 - strength) + out * strength

    return Image.fromarray((out * 255.0).astype(np.uint8))
