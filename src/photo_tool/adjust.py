"""RAW 深度调整：参数模型 + 色调处理管线

分层设计：
- 解码层（白平衡 / 高光恢复 / 降噪）导出时交给 rawpy，直接作用在传感器数据上
- 色调层（曝光 / 对比 / 高光阴影 / 曲线 / 清晰度 / 饱和 / 锐化）统一在 8bit 图上做
预览只走色调层（内嵌 JPEG，快），导出默认走 RAW 全解码 + 色调层
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter


# 7 点曲线采样（0..1），默认即对角线
DEFAULT_CURVE = [0.0, 0.17, 0.33, 0.5, 0.67, 0.83, 1.0]

# 白平衡滑动范围
TEMP_RANGE = (-100.0, 100.0)
TINT_RANGE = (-100.0, 100.0)


@dataclass
class AdjustParams:
    """单张照片的 RAW 调整参数

    数值约定与 Lightroom 对齐：
    - 曝光为 EV（-3~+3）
    - 色温 / 色调 / 对比 / 高光 / 阴影 / 白 / 黑 / 饱和 / 自然饱和为 -100~+100
    - 清晰度 / 锐化 / 降噪为 0~100
    """

    # 白平衡（解码层）
    temp: float = 0.0
    tint: float = 0.0
    # 光线
    exposure: float = 0.0
    contrast: float = 0.0
    highlights: float = 0.0
    shadows: float = 0.0
    whites: float = 0.0
    blacks: float = 0.0
    # 色彩
    vibrance: float = 0.0
    saturation: float = 0.0
    # 细节
    clarity: float = 0.0
    sharpen: float = 0.0
    denoise_luma: float = 0.0
    denoise_chroma: float = 0.0
    # 除雾（-100~+100）：正值为去雾，负值为加雾
    dehaze: float = 0.0
    # 几何：旋转角度（度）、裁切比例代号、手动裁切框 [x, y, w, h] 归一化
    rotation: float = 0.0
    crop_ratio: str = ""
    crop: Optional[list[float]] = None
    # 肤色保护：0-100，越高肤色区域越少被改动（避免人脸过曝/偏色）
    skin_protect: float = 0.0
    # 人像美化：美白 / 柔肤（0-100，只在肤色 + 人脸范围内生效）
    whiten: float = 0.0
    smooth_skin: float = 0.0
    # AI 增强：局部曝光（0-100）与主体突出（0-100）
    local_boost: float = 0.0
    subject_pop: float = 0.0
    # AI 低光增强（0-100，Zero-DCE 曲线模型）
    ai_lowlight: float = 0.0
    # 曲线（7 点，None = 不做曲线）
    curve: Optional[list[float]] = None

    # ---------- 状态判断 ----------

    def has_curve(self) -> bool:
        if not self.curve or len(self.curve) != len(DEFAULT_CURVE):
            return False
        return any(abs(a - b) > 0.004 for a, b in zip(self.curve, DEFAULT_CURVE))

    def is_default(self) -> bool:
        values = (
            self.temp, self.tint, self.exposure, self.contrast,
            self.highlights, self.shadows, self.whites, self.blacks,
            self.vibrance, self.saturation,
            self.clarity, self.sharpen,
            self.denoise_luma, self.denoise_chroma, self.dehaze,
            self.rotation, self.skin_protect,
            self.whiten, self.smooth_skin,
            self.local_boost, self.subject_pop, self.ai_lowlight,
        )
        return (not any(values) and not self.has_curve()
                and not self.crop_ratio and not self.crop)

    def copy(self) -> "AdjustParams":
        return replace(self, curve=list(self.curve) if self.curve else None)

    # ---------- 序列化 ----------

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, data: dict) -> "AdjustParams":
        allowed = set(cls.__dataclass_fields__.keys())
        return cls(**{k: v for k, v in (data or {}).items() if k in allowed})


# ============================================================
# 色调处理
# ============================================================

# apply_tone 各阶段的相对权重：仅用于把进度条分段（顺序与管线一致），
# 数值大表示该阶段通常更耗时，让条在慢阶段（降噪/除雾/美化）停留更久
_TONE_STAGES = (
    ("局部曝光", 6),
    ("白平衡", 2),
    ("除雾", 13),
    ("曝光", 2),
    ("分区", 6),
    ("低光增强", 10),
    ("对比", 2),
    ("曲线", 4),
    ("色彩", 4),
    ("降噪", 20),
    ("清晰度", 3),
    ("锐化", 3),
    ("人像美化", 14),
    ("肤色保护", 3),
    ("旋转", 1),
    ("裁切", 1),
    ("主体突出", 9),
)


def apply_tone(rgb: np.ndarray, p: AdjustParams,
               skip_wb: bool = False,
               progress_cb=None) -> np.ndarray:
    """把调整参数应用到 (H,W,3) uint8 图像，返回 uint8

    Args:
        skip_wb: True 时跳过白平衡（导出走 RAW user_wb 时避免二次叠加）
        progress_cb: 可选回调 progress_cb(fraction: float, name: str)，
            在每个处理阶段完成时调用（fraction 0~1，name 为阶段名），
            供 UI 显示渲染进度。为 None 时零开销、行为与之前完全一致。
    """
    if rgb is None or p is None or p.is_default():
        return rgb

    # 进度上报：cb 为 None 时用空函数，保证常规路径无额外分支成本
    if progress_cb is not None:
        _weights = [w for _, w in _TONE_STAGES]
        _total = float(sum(_weights))
        _acc = 0.0

        def _step(idx: int):
            nonlocal _acc
            _acc += _weights[idx]
            try:
                progress_cb(min(0.999, _acc / _total), _TONE_STAGES[idx][0])
            except Exception:
                pass
    else:
        def _step(idx: int):
            pass

    # 0. AI 局部曝光：按光照图分区提亮，暗部提得多、天空不跟着爆
    if p.local_boost:
        from .ai_enhance import local_exposure
        rgb = local_exposure(rgb, min(1.0, p.local_boost / 100.0))
    _step(0)

    arr = rgb.astype(np.float32) / 255.0

    # 1. 白平衡（通道增益）
    if not skip_wb and (p.temp or p.tint):
        t = p.temp / 100.0
        ti = p.tint / 100.0
        arr[..., 0] *= (1.0 + 0.45 * t)
        arr[..., 2] *= (1.0 - 0.45 * t)
        arr[..., 1] *= (1.0 - 0.25 * ti)
    _step(1)

    # 1b. 除雾：先把大气散射还原掉，再谈明暗与色彩，
    #     否则后面的对比/清晰度只是把灰雾一起拉硬
    if p.dehaze:
        arr = _dehaze_float(np.clip(arr, 0.0, 1.0), p.dehaze / 100.0)
    _step(2)

    # 2. 曝光
    if p.exposure:
        arr *= 2.0 ** p.exposure

    arr = np.clip(arr, 0.0, 1.0)
    _step(3)

    # 3. 高光 / 阴影 / 白 / 黑（按亮度分区）
    if p.highlights or p.shadows or p.whites or p.blacks:
        arr = _apply_zones(arr, p)
    _step(4)

    # 3b. AI 低光增强：放在曝光与分区之后，只补剩下的暗部，
    #     避免和曝光叠加成"双重提亮"（Zero-DCE 曲线模型）
    if p.ai_lowlight:
        from .ai_enhance import lowlight_enhance
        tmp = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
        tmp = lowlight_enhance(tmp, min(1.0, p.ai_lowlight / 100.0))
        arr = tmp.astype(np.float32) / 255.0
    _step(5)

    # 4. 对比度（围绕 0.5 拉伸）
    if p.contrast:
        c = 1.0 + p.contrast / 100.0
        arr = 0.5 + (arr - 0.5) * c
    _step(6)

    # 5. 曲线
    if p.has_curve():
        arr = _apply_curve(arr, p.curve)
    _step(7)

    arr = np.clip(arr, 0.0, 1.0)
    img = Image.fromarray((arr * 255.0).astype(np.uint8))

    # 6. 自然饱和度 / 饱和度
    if p.vibrance:
        img = _apply_vibrance(img, p.vibrance)
    if p.saturation:
        img = ImageEnhance.Color(img).enhance(max(0.0, 1.0 + p.saturation / 100.0))
    _step(8)

    # 7. 降噪：亮度走双边（保边），色度走亮度引导（防串色）
    if p.denoise_luma:
        img = _denoise_luma(img, min(1.0, p.denoise_luma / 100.0))
    if p.denoise_chroma:
        img = _denoise_chroma(img, min(1.0, p.denoise_chroma / 100.0))
    _step(9)

    # 8. 清晰度（大半径局部对比）
    if p.clarity:
        img = img.filter(ImageFilter.UnsharpMask(
            radius=14, percent=int(p.clarity * 1.1), threshold=2))
    _step(10)

    # 9. 锐化（小半径）
    if p.sharpen:
        img = img.filter(ImageFilter.UnsharpMask(
            radius=1.6, percent=int(p.sharpen * 1.4), threshold=2))
    _step(11)

    # 9.3 人像美化：美白 + 柔肤（必须放在锐化之后，否则柔肤会被锐化抵消）
    if p.whiten or p.smooth_skin:
        base8 = np.asarray(img)
        # 美白同样收窄到人脸范围内：肤色掩膜单独用在红墙/木头/秋叶上会误伤
        mask = _beauty_mask(base8, want_face=True)
        if p.whiten:
            base8 = _whiten_skin(base8, min(100.0, p.whiten), mask)
        if p.smooth_skin:
            base8 = _smooth_skin(base8, min(100.0, p.smooth_skin), mask)
        img = Image.fromarray(base8)
    _step(12)

    # 9.5 肤色保护（几何变换前做，尺寸一致）
    if p.skin_protect:
        img = _protect_skin(img, rgb, min(1.0, p.skin_protect / 100.0))
    _step(13)

    # 10. 旋转矫正（自动裁掉旋转产生的黑边）
    if p.rotation:
        img = _rotate_keep_inner(img, p.rotation)
    _step(14)

    # 11. 裁切：手动框优先，其次比例居中裁切
    if p.crop:
        W, H = img.size
        x, y, cw, ch = p.crop
        left = max(0, min(W - 2, int(x * W)))
        top = max(0, min(H - 2, int(y * H)))
        right = max(left + 2, min(W, int((x + cw) * W)))
        bottom = max(top + 2, min(H, int((y + ch) * H)))
        img = img.crop((left, top, right, bottom))
    elif p.crop_ratio:
        img = _center_crop_ratio(img, p.crop_ratio)
    _step(15)

    out = np.array(img)

    # 12. AI 主体突出：按显著性蒙版压暗、降饱和背景
    if p.subject_pop:
        from .ai_enhance import subject_pop
        out = subject_pop(out, min(1.0, p.subject_pop / 100.0))
    _step(16)

    return out


CROP_RATIOS = {
    "1:1": 1.0,
    "4:3": 4.0 / 3.0,
    "3:4": 3.0 / 4.0,
    "16:9": 16.0 / 9.0,
    "3:2": 3.0 / 2.0,
    "2:3": 2.0 / 3.0,
}


def _center_crop_ratio(img: Image.Image, ratio_name: str) -> Image.Image:
    """按目标宽高比居中裁切"""
    ratio = CROP_RATIOS.get(ratio_name)
    if not ratio:
        return img
    w, h = img.size
    cur = w / h
    if abs(cur - ratio) < 0.01:
        return img
    if cur > ratio:            # 太宽 → 裁左右
        nw = int(h * ratio)
        left = (w - nw) // 2
        return img.crop((left, 0, left + nw, h))
    nh = int(w / ratio)        # 太高 → 裁上下
    top = (h - nh) // 2
    return img.crop((0, top, w, top + nh))


def _largest_inner_rect(w: int, h: int, angle_deg: float) -> tuple[float, float]:
    """旋转后仍能完整保留在画面内的最大矩形尺寸"""
    angle = math.radians(abs(angle_deg) % 90.0)
    sin_a, cos_a = math.sin(angle), math.cos(angle)
    if sin_a < 1e-6 or cos_a < 1e-6:
        return float(w), float(h)

    long_side, short_side = (w, h) if w >= h else (h, w)
    if short_side <= 2 * sin_a * cos_a * long_side or abs(sin_a - cos_a) < 1e-10:
        x = 0.5 * short_side
        if w >= h:
            return x / sin_a, x / cos_a
        return x / cos_a, x / sin_a

    cos_2a = cos_a * cos_a - sin_a * sin_a
    return ((w * cos_a - h * sin_a) / cos_2a,
            (h * cos_a - w * sin_a) / cos_2a)


def _rotate_keep_inner(img: Image.Image, angle_deg: float) -> Image.Image:
    """旋转并裁掉黑边（保持最大可用矩形）"""
    w, h = img.size
    rot = img.rotate(angle_deg, resample=Image.BICUBIC, expand=False,
                     fillcolor=(0, 0, 0))
    wr, hr = _largest_inner_rect(w, h, angle_deg)
    wr, hr = int(wr), int(hr)
    if wr < 16 or hr < 16:
        return rot
    left = (w - wr) // 2
    top = (h - hr) // 2
    return rot.crop((left, top, left + wr, top + hr))


def skin_mask(rgb: np.ndarray) -> np.ndarray:
    """YCbCr 肤色掩膜（0-255 软边）"""
    try:
        import cv2
    except Exception:
        return np.zeros(rgb.shape[:2], dtype=np.uint8)
    ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    y, cr, cb = ycrcb[..., 0], ycrcb[..., 1], ycrcb[..., 2]
    mask = ((y > 50) & (cr > 133) & (cr < 180) & (cb > 77) & (cb < 130))
    m = cv2.morphologyEx(mask.astype(np.uint8) * 255, cv2.MORPH_OPEN,
                         np.ones((3, 3), np.uint8))
    return cv2.GaussianBlur(m, (0, 0), 3)


def _protect_skin(adjusted: Image.Image, base_rgb: np.ndarray,
                  strength: float) -> Image.Image:
    """把肤色区域向原图回拉，避免提亮后过曝 / 偏色"""
    out = np.asarray(adjusted).astype(np.float32)
    base = np.asarray(base_rgb)
    if base.shape[:2] != out.shape[:2]:
        base = np.array(Image.fromarray(base).resize(
            (out.shape[1], out.shape[0]), Image.BILINEAR))
    base = base.astype(np.float32)
    m = skin_mask(np.asarray(adjusted)).astype(np.float32) / 255.0
    k = (m * strength)[..., None]
    blended = out * (1.0 - k) + base * k
    return Image.fromarray(np.clip(blended, 0, 255).astype(np.uint8))


def _beauty_mask(rgb: np.ndarray, want_face: bool = True) -> np.ndarray:
    """人像美化的作用范围（float32 0~1）

    肤色掩膜单独用并不可靠：红墙、砖木、秋叶都会被当成皮肤（实测里 174 张
    样片有 105 张误判）。所以有柔肤需求时再用 YuNet 人脸框收窄范围，
    只保留脸框内的皮肤；模型缺失或没检出人脸就不做，宁可不动也不误磨。
    """
    m = skin_mask(rgb).astype(np.float32) / 255.0
    if not want_face:
        return m

    try:
        from .face import detect_faces, model_available

        if not model_available():
            return m
        faces = detect_faces(rgb)
    except Exception:
        return m

    if not faces:
        return np.zeros_like(m)

    h, w = m.shape
    face_mask = np.zeros((h, w), np.float32)
    for f in faces[:8]:
        cx = f.x + f.w / 2.0
        cy = f.y + f.h / 2.0
        cv2.ellipse(face_mask, (int(round(cx)), int(round(cy))),
                    (max(2, int(f.w * 0.60)), max(2, int(f.h * 0.64))),
                    0, 0, 360, 1.0, -1)
    face_mask = cv2.GaussianBlur(face_mask, (0, 0), max(2.0, min(h, w) * 0.012))
    # 1.8 倍把皮肤掩膜推到接近 1，保证强度拉满时确实有力度（羽化边缘仍平滑）
    return np.clip(m * face_mask * 1.8, 0.0, 1.0)


def _whiten_skin(rgb: np.ndarray, amount: float, mask: np.ndarray) -> np.ndarray:
    """美白：肤色区域内提亮 + 去黄，而不是全图加白

    - Lab 的 L 只提中低调（(1-L)^1.5 衰减），高光几乎不动，避免死白
    - b* 往中性收，压掉蜡黄，比直接加白更接近"透亮"
    - 强度按肤色掩膜羽化过渡，脸和脖子不会出现分界线
    """
    s = min(1.0, amount / 100.0)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2Lab).astype(np.float32)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    lum = L / 255.0

    weight = mask * np.clip(1.0 - lum, 0.0, 1.0) ** 0.5
    lift = s * 62.0 * weight * (1.0 - lum)
    L2 = np.clip(L + lift, 0.0, 255.0)
    b2 = 128.0 + (b - 128.0) * (1.0 - 0.32 * s * mask)

    out_lab = np.stack([L2, a, np.clip(b2, 0.0, 255.0)], axis=2)
    return cv2.cvtColor(np.clip(out_lab, 0, 255).astype(np.uint8),
                        cv2.COLOR_Lab2RGB)


def _smooth_skin(rgb: np.ndarray, amount: float, mask: np.ndarray) -> np.ndarray:
    """柔肤：保边平滑层 + 细节回贴（频率分离）

    单纯高斯/双边滤镜会把皮肤磨成塑料。这里把画面拆成"平滑层 + 细节层"，
    只压低频色块与浅层瑕疵，再按比例把细节贴回去（毛孔、发丝、绒边还在）。
    眉眼唇等五官（强边缘 / 很暗 / 高饱和）自动降权，不会被磨平。
    """
    s = min(1.0, amount / 100.0) ** 0.8     # 低档位也有感知，高档位不至于过头
    h, w = rgb.shape[:2]
    if s <= 0.005 or float(mask.max()) < 0.01:
        return rgb

    half = (max(16, w // 2), max(16, h // 2))
    small = cv2.resize(rgb, half, interpolation=cv2.INTER_AREA)
    small_f = small.astype(np.float32) / 255.0
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0

    # 五官保护：强边缘（眉毛/睫毛/鼻翼）、很暗、高饱和（嘴唇）
    # 阈值取皮肤区域自身的高频分位数，避免不同曝光下"全保护"或"全不保护"
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.GaussianBlur(np.abs(gx) + np.abs(gy), (0, 0), 2.0)
    sat = small_f.max(axis=2) - small_f.min(axis=2)
    mask_small = cv2.resize(mask, half, interpolation=cv2.INTER_AREA)
    skin_px = edge[mask_small > 0.3]
    thr = float(np.percentile(skin_px, 72)) if skin_px.size > 200 else 0.6
    guard = 1.0 - np.clip((edge - thr) / (2.2 * thr + 1e-3), 0.0, 1.0)
    guard *= np.clip((gray - 0.10) / 0.14, 0.0, 1.0)
    guard *= np.clip((0.38 - sat) / 0.16, 0.0, 1.0)

    weight = np.clip(mask_small * guard * s * 1.7, 0.0, 1.0).astype(np.float32)
    if float(weight.max()) < 0.01:
        return rgb

    radius = max(3, int((4.0 + 10.0 * s) * min(half) / 600))
    # 只平滑亮度层，再按亮度比例映射到 RGB：一次引导滤波即可，速度快、不串色
    smooth_y = _guided_filter(gray, gray, radius, eps=2e-3)
    smooth_y = cv2.resize(smooth_y, (w, h), interpolation=cv2.INTER_LINEAR) * 255.0

    orig = rgb.astype(np.float32)
    orig_y = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    ratio = np.clip((smooth_y + 1.0) / (orig_y + 1.0), 0.55, 1.65)

    # 合成一次增益：O = I*(1-w+keep*w) + I*ratio*w*(1-keep) = I * gain
    keep = 1.0 - 0.92 * s          # 细节保留比例
    w_full = cv2.resize(weight, (w, h), interpolation=cv2.INTER_LINEAR)
    gain = (1.0 - w_full + keep * w_full) + ratio * (w_full * (1.0 - keep))
    out = orig * gain[..., None]
    np.clip(out, 0, 255, out=out)
    return out.astype(np.uint8)


def _apply_zones(arr: np.ndarray, p: AdjustParams) -> np.ndarray:
    lum = arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114
    shadow_w = (1.0 - np.clip(lum / 0.55, 0.0, 1.0)) ** 2
    highlight_w = np.clip((lum - 0.45) / 0.55, 0.0, 1.0) ** 2

    delta = np.zeros_like(arr)
    if p.shadows:
        delta += (p.shadows / 100.0 * 0.35) * shadow_w[..., None]
    if p.highlights:
        delta += (p.highlights / 100.0 * 0.35) * highlight_w[..., None]
    if p.whites:
        delta += (p.whites / 100.0 * 0.22) * (lum ** 2)[..., None]
    if p.blacks:
        delta += (p.blacks / 100.0 * 0.22) * ((1.0 - lum) ** 2)[..., None]
    return arr + delta


def _apply_curve(arr: np.ndarray, curve: list[float]) -> np.ndarray:
    x = np.linspace(0.0, 1.0, len(curve))
    y = np.array(curve, dtype=np.float32)
    for c in range(arr.shape[2]):
        arr[..., c] = np.interp(arr[..., c], x, y)
    return arr


def _apply_vibrance(img: Image.Image, amount: float) -> Image.Image:
    arr = np.array(img, dtype=np.float32) / 255.0
    sat = arr.max(axis=2) - arr.min(axis=2)
    weight = (1.0 - sat)[..., None]
    gray = (arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114)[..., None]
    arr = arr + (arr - gray) * (amount / 100.0) * weight
    return Image.fromarray((np.clip(arr, 0.0, 1.0) * 255.0).astype(np.uint8))


def _guided_filter(guide: np.ndarray, src: np.ndarray,
                   radius: int, eps: float = 1e-3) -> np.ndarray:
    """引导滤波（He et al.），boxFilter 实现，边缘保留且 O(1)/像素"""
    r = max(1, int(radius))
    ksize = (2 * r + 1, 2 * r + 1)
    mean_i = cv2.boxFilter(guide, -1, ksize)
    mean_p = cv2.boxFilter(src, -1, ksize)
    corr_i = cv2.boxFilter(guide * guide, -1, ksize)
    corr_ip = cv2.boxFilter(guide * src, -1, ksize)
    var_i = corr_i - mean_i * mean_i
    cov_ip = corr_ip - mean_i * mean_p
    a = cov_ip / (var_i + eps)
    b = mean_p - a * mean_i
    return cv2.boxFilter(a, -1, ksize) * guide + cv2.boxFilter(b, -1, ksize)


def _noise_sigma(gray: np.ndarray) -> float:
    """用高通残差的 MAD 估计噪声强度（0~255 尺度）

    比"拉滑块猜"更靠谱：同一档强度在 ISO 400 的干净图上只轻压，
    在 ISO 12800 的噪图上会自动下重手。中位数在 1/16 抽样上算即可。
    """
    resid = gray.astype(np.int16) - cv2.GaussianBlur(gray, (0, 0), 1.2).astype(np.int16)
    sample = np.abs(resid[::4, ::4])
    return float(np.median(sample)) * 1.4826


def _denoise_luma(img: Image.Image, amount: float) -> Image.Image:
    """亮度降噪：双边滤波（保边）+ 按噪声强度自适应

    旧实现是"整图高斯模糊按强度混合"，高 ISO 噪点压不住、细节先糊；
    双边滤波按色差加权，平坦区强平均、边缘不跨越，配合噪声估计定半径。
    """
    arr = np.asarray(img)
    ycc = cv2.cvtColor(arr, cv2.COLOR_RGB2YCrCb)
    y = ycc[..., 0]
    sigma = _noise_sigma(y)

    # d 上限 5：7x7 的代价约 3 倍，靠 sigma_color / sigma_space 补回力度
    d = 3 if sigma < 4.0 else (4 if sigma < 9.0 else 5)
    sigma_color = float(np.clip(sigma * 2.6 + amount * 30.0, 10.0, 70.0))
    sigma_space = 1.5 + amount * 5.0
    den = cv2.bilateralFilter(y, d, sigma_color, sigma_space)

    k = min(0.95, amount * 0.95)
    y2 = y.astype(np.float32) * (1.0 - k) + den.astype(np.float32) * k
    ycc[..., 0] = np.clip(y2, 0, 255).astype(np.uint8)
    return Image.fromarray(cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB))


def _denoise_chroma(img: Image.Image, amount: float) -> Image.Image:
    """色度降噪：以亮度为引导平滑 Cb/Cr

    直接高斯模糊色度会把发丝/边缘的彩色拖成色块；用引导滤波后只在
    亮度相近处平均，彩噪压掉而边界不串色。色度是低频信息，半分辨率
    处理再上采样，速度提升约 4 倍。
    """
    arr = np.asarray(img)
    ycc = cv2.cvtColor(arr, cv2.COLOR_RGB2YCrCb)
    h, w = ycc.shape[:2]
    half = (max(16, w // 2), max(16, h // 2))

    guide = cv2.resize(ycc[..., 0], half, interpolation=cv2.INTER_AREA)
    guide = guide.astype(np.float32) / 255.0
    radius = max(2, int(3 + amount * 8))
    for ch in (1, 2):
        src = cv2.resize(ycc[..., ch], half, interpolation=cv2.INTER_AREA)
        src = src.astype(np.float32) / 255.0
        smooth = _guided_filter(guide, src, radius, eps=1e-3)
        smooth = cv2.resize(smooth, (w, h), interpolation=cv2.INTER_LINEAR)
        smooth_u8 = np.clip(smooth * 255.0, 0, 255).astype(np.uint8)
        # uint8 上做混合，比 float 全图运算快一个量级
        ycc[..., ch] = cv2.addWeighted(ycc[..., ch], 1.0 - amount,
                                       smooth_u8, amount, 0.0)
    return Image.fromarray(cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB))


def _dehaze_float(arr: np.ndarray, strength: float) -> np.ndarray:
    """暗通道先验去雾（float32 0~1 输入输出）

    大气散射模型 I = J·t + A·(1-t)，反解得 J = (I-A)/max(t,t0) + A。
    - A（大气光）：暗通道最亮 0.1% 像素处的原图均值
    - t（透射率）：1 - ω·dark/A，用亮度引导滤波细化，避免光晕
    - 强度：t' = 1 - s·(1-t)，s>0 去雾、s<0 加雾（负值用于做朦胧氛围）
    - 天空保护：亮且暗通道不低的区域（天空/灯光）降低力度，防止压灰压暗
    为控制耗时，t 在 480px 小图上估计后再上采样。
    """
    h, w = arr.shape[:2]
    if h < 16 or w < 16 or abs(strength) < 0.005:
        return arr

    s = float(np.clip(strength, -1.0, 1.0))
    small = arr
    scale = 480.0 / max(h, w)
    if scale < 1.0:
        small = cv2.resize(arr, (max(16, int(w * scale)), max(16, int(h * scale))),
                           interpolation=cv2.INTER_AREA)

    dark = small.min(axis=2)
    k = max(3, (min(small.shape[:2]) // 24) * 2 + 1)
    dark = cv2.erode(dark, np.ones((k, k), np.uint8))

    # 大气光 A：暗通道最亮的 0.1% 像素
    flat_dark = dark.reshape(-1)
    n = max(1, int(flat_dark.size * 0.001))
    idx = np.argpartition(flat_dark, -n)[-n:]
    ys, xs = np.unravel_index(idx, dark.shape)
    A = np.clip(np.array([small[ys, xs, c].mean() for c in range(3)],
                         dtype=np.float32), 0.35, 0.98)

    omega = 0.92
    t_small = 1.0 - omega * (dark / max(1e-3, float(A.mean())))
    t_small = np.clip(t_small, 0.05, 1.0)
    gray_small = (small[..., 0] * 0.299 + small[..., 1] * 0.587
                  + small[..., 2] * 0.114)
    t_small = _guided_filter(gray_small, t_small,
                             max(4, min(small.shape[:2]) // 40), eps=1e-3)

    t = cv2.resize(t_small, (w, h), interpolation=cv2.INTER_LINEAR)

    # 天空/高光保护：亮区（天空、灯光、白墙）去雾力度衰减。
    # 只按亮度判，不看透射率——浓雾下天空的 t 本来就很低，用 t 判会失保护，
    # 把天空压成深灰。掩膜是低频的，缩略图上算完再上采样。
    lum_s = small[..., 0] * 0.299 + small[..., 1] * 0.587 + small[..., 2] * 0.114
    sky_s = np.clip((lum_s - 0.70) / 0.22, 0.0, 1.0).astype(np.float32)
    sky = cv2.resize(sky_s, (w, h), interpolation=cv2.INTER_LINEAR)
    eff = np.clip(s * (1.0 - 0.80 * sky), -1.0, 1.0).astype(np.float32)

    A3 = A[None, None, :]
    # 合成一次仿射变换：O = I * gain + A * (m * (1-g))
    # 比逐项 (I-A)/t + A 再插值少 2~3 遍全图读写
    g = (1.0 / np.maximum(t, 0.25)).astype(np.float32) if s > 0 else t.astype(np.float32)
    m = np.abs(eff).astype(np.float32)
    gain = 1.0 - m + m * g
    bias = A3 * (m * (1.0 - g))[..., None]
    out = arr.copy()
    out *= gain[..., None]
    out += bias
    np.clip(out, 0.0, 1.0, out=out)
    return out


def white_balance_from_sample(r: int, g: int, b: int) -> tuple[float, float]:
    """用中性灰采样点反推色温 / 色调滑块值

    画面偏蓝（b>r）→ 需要加暖 → temp 为正；画面偏绿（g 偏高）→ tint 为正（加品红）
    """
    r = max(int(r), 1)
    g = max(int(g), 1)
    b = max(int(b), 1)

    temp = math.log2(b / r) * 55.0
    tint = math.log2(max(1.0, (r + b) / 2.0) / g) * 45.0
    return (max(TEMP_RANGE[0], min(TEMP_RANGE[1], temp)),
            max(TINT_RANGE[0], min(TINT_RANGE[1], tint)))


# ============================================================
# 自动：水平校正 + 一键修图
# ============================================================

def estimate_tilt(rgb: np.ndarray, max_angle: float = 12.0) -> float:
    """用长直线估计画面倾角，返回需要旋转的角度（度，正值逆时针）

    没有可信直线时返回 0，调用方按「无需校正」处理。
    """
    try:
        import cv2
    except Exception:
        return 0.0
    try:
        arr = np.asarray(rgb)
        h, w = arr.shape[:2]
        s = 900.0 / max(h, w)
        if s < 1:
            arr = cv2.resize(arr, (int(w * s), int(h * s)),
                             interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 60, 160)
        lines = cv2.HoughLinesP(
            edges, 1, np.pi / 180, threshold=80,
            minLineLength=max(gray.shape) // 6, maxLineGap=12)
        if lines is None:
            return 0.0

        weights: list[float] = []
        for x1, y1, x2, y2 in lines[:, 0]:
            a = math.degrees(math.atan2(float(y2 - y1), float(x2 - x1)))
            if a > 90:
                a -= 180
            if a < -90:
                a += 180
            if abs(a) <= max_angle:
                length = math.hypot(x2 - x1, y2 - y1)
                weights.extend([a] * max(1, int(length / 20)))
        if not weights:
            return 0.0
        return round(float(np.median(weights)), 1)
    except Exception:
        return 0.0


def auto_adjust(rgb: np.ndarray, iso: Optional[int] = None) -> AdjustParams:
    """一键修图：按画面统计自动给出色调参数（不动几何）"""
    p = AdjustParams()
    if rgb is None or getattr(rgb, "size", 0) == 0:
        return p
    try:
        arr = np.asarray(rgb)
        h, w = arr.shape[:2]
        step = max(1, max(h, w) // 900)
        if step > 1:
            arr = arr[::step, ::step]

        f = arr.astype(np.float32) / 255.0
        lum = 0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]
        mean_l = float(lum.mean())

        # 曝光（目标 0.46）
        if mean_l > 0.01:
            ev = math.log2(0.46 / max(0.05, mean_l))
            p.exposure = round(max(-2.0, min(2.0, ev)), 2)

        # 白平衡（灰度世界）
        means = np.array([f[..., 0].mean(), f[..., 1].mean(), f[..., 2].mean()],
                         dtype=np.float32) + 1e-6
        r, g, b = float(means[0]), float(means[1]), float(means[2])
        p.temp = round(max(-35.0, min(35.0, math.log2(b / r) * 55.0)), 1)
        p.tint = round(max(-30.0, min(30.0,
                                     math.log2(max(1e-6, (r + b) / 2.0) / g) * 45.0)), 1)

        # 影调
        std_l = float(lum.std())
        if std_l < 0.20:
            p.contrast = round(min(45.0, (0.20 - std_l) * 320.0), 1)

        clip_hi = float((lum > 0.96).mean())
        clip_lo = float((lum < 0.04).mean())
        if clip_hi > 0.02:
            p.highlights = -round(min(60.0, clip_hi * 500.0), 1)
        if clip_lo > 0.08:
            p.shadows = round(min(55.0, clip_lo * 260.0), 1)

        # 色彩
        sat = float((f.max(axis=2) - f.min(axis=2)).mean())
        if sat < 0.28:
            p.vibrance = round(min(35.0, (0.28 - sat) * 140.0), 1)
        elif sat > 0.45:
            p.saturation = -round(min(20.0, (sat - 0.45) * 100.0), 1)

        # 细节
        p.clarity = 10.0
        p.sharpen = 22.0
        if iso and iso >= 3200:
            p.denoise_luma = 20.0 if iso < 6400 else 35.0
            p.denoise_chroma = 15.0 if iso < 6400 else 25.0

        # 除雾：暗通道整体偏高 + 反差偏低 → 灰蒙画面
        if mean_l > 0.22:
            dark = cv2.erode(f.min(axis=2), np.ones((7, 7), np.uint8))
            haze = float(np.clip((float(dark.mean()) - 0.15) / 0.40, 0.0, 1.0)
                         * np.clip((0.26 - std_l) / 0.14, 0.0, 1.0))
            if haze > 0.30:
                p.dehaze = round(min(45.0, 12.0 + haze * 45.0), 1)
                p.contrast = max(0.0, p.contrast - 6.0)
    except Exception:
        return p
    return p
