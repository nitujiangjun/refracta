"""自动修图管线：裁切 → 白平衡 → 曝光 → 锐化

每个效果函数输入 PIL.Image 返回 PIL.Image，独立可组合。
风格系统通过叠加"色彩变换层"实现。
"""
from __future__ import annotations

from typing import Optional

import numpy as np
from PIL import Image, ImageEnhance


# ---------- 效果函数（独立，可组合） ----------

def auto_crop(img: Image.Image, target_ratio: Optional[tuple[int, int]] = None) -> Image.Image:
    """智能裁切：人脸检测 + 三分法则 + 自动方向适配

    - target_ratio 为 None 时：横图用 4:3，竖图自动用 3:4（保持方向）
    - target_ratio 显式指定时：严格按指定比例
    - 检测人脸 → 以人脸中心为裁剪锚点，对齐三分线
    - 无脸 → 中心裁剪
    """
    w, h = img.size
    is_landscape = w >= h

    # 自动选择方向匹配的默认比例
    if target_ratio is None:
        target_ratio = (4, 3) if is_landscape else (3, 4)

    tw, th = target_ratio

    # 如果当前比例已接近目标，不裁剪
    if abs(w * th - h * tw) < 10:
        return img

    # 确保裁剪框不超过原图边界（面积最大化策略）
    # crop_w / crop_h 是我们想要的最大尺寸，满足 crop_w * th == crop_h * tw
    # 取 min(能塞进宽方向的最大 crop_w, 能塞进高方向的最大 crop_h 对应的 crop_w)
    max_crop_w_by_width = w
    max_crop_w_by_height = h * tw // th
    crop_w = min(max_crop_w_by_width, max_crop_w_by_height)
    crop_h = crop_w * th // tw

    # 人脸检测 → 锚点
    anchor_x, anchor_y = w // 2, h // 2
    face_center = _detect_face_center(np.array(img))
    if face_center:
        fx, fy = face_center
        # 水平三分线对齐
        cx = w // 3
        if fx < cx:
            anchor_x = w // 6           # 左三分线
        elif fx > 2 * cx:
            anchor_x = 5 * w // 6       # 右三分线
        else:
            anchor_x = w // 2           # 中间
        # 垂直：人脸放在上方三分线（人像通用）
        anchor_y = h // 3

    # 居中裁剪，锚点附近
    left = max(0, min(w - crop_w, anchor_x - crop_w // 2))
    top = max(0, min(h - crop_h, anchor_y - crop_h // 2))
    right = left + crop_w
    bottom = top + crop_h

    return img.crop((left, top, right, bottom))


def _detect_face_center(rgb: np.ndarray) -> Optional[tuple[int, int]]:
    """OpenCV Haar 人脸检测，返回第一个人脸中心坐标

    cv2 5.x 把 CascadeClassifier 移到 contrib 包，这里做兼容处理：
    - 优先用 Haar（快速）
    - 失败则 fallback 到 None，auto_crop 自动走中心裁剪
    """
    try:
        import cv2
        if not hasattr(cv2, "CascadeClassifier"):
            return None  # cv2 >= 5.1 移走了
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(cascade_path)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(50, 50))
        if len(faces) == 0:
            return None
        fx, fy, fw, fh = faces[0]
        return (fx + fw // 2, fy + fh // 2)
    except Exception:
        return None


def auto_white_balance(img: Image.Image) -> Image.Image:
    """简单自动白平衡：灰世界假设 + 通道均值拉平"""
    arr = np.array(img, dtype=np.float32)
    means = arr.mean(axis=(0, 1))  # [R, G, B]
    gray_ref = means.mean()

    # 拉平各通道到相同均值
    gains = gray_ref / (means + 1e-6)
    arr *= gains
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def auto_exposure(img: Image.Image) -> Image.Image:
    """自动曝光：基于直方图的自动 levels 拉伸

    找到直方图 1% 分位的黑/白点，做线性映射到 0-255。
    """
    arr = np.array(img, dtype=np.float32)

    # 计算整体亮度
    gray = arr.mean(axis=2)
    p1 = np.percentile(gray, 1)     # 黑场 1%
    p99 = np.percentile(gray, 99)   # 白场 99%

    if p99 - p1 < 5:  # 对比度太低，跳过
        return img

    arr = (arr - p1) / (p99 - p1) * 255
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def auto_contrast(img: Image.Image, strength: float = 1.2) -> Image.Image:
    """对比度调整"""
    enhancer = ImageEnhance.Contrast(img)
    return enhancer.enhance(strength)


def auto_saturation(img: Image.Image, strength: float = 1.05) -> Image.Image:
    """饱和度微调"""
    enhancer = ImageEnhance.Color(img)
    return enhancer.enhance(strength)


def auto_sharpen(img: Image.Image, strength: float = 1.15) -> Image.Image:
    """锐化"""
    enhancer = ImageEnhance.Sharpness(img)
    return enhancer.enhance(strength)


# ---------- 管线（Pipeline） ----------

def enhance_pipeline(
    img: Image.Image,
    do_crop: bool = True,
    do_wb: bool = True,
    do_exposure: bool = True,
    do_contrast: bool = True,
    do_sharpen: bool = True,
    crop_ratio: Optional[tuple[int, int]] = None,
) -> Image.Image:
    """自动修图管线

    Args:
        img: 输入 PIL Image
        do_*: 各步骤开关
        crop_ratio: 目标裁剪比例（None = 自动按原图方向选 4:3 或 3:4）

    Returns:
        处理后的 PIL Image
    """
    if do_crop:
        img = auto_crop(img, crop_ratio)
    if do_wb:
        img = auto_white_balance(img)
    if do_exposure:
        img = auto_exposure(img)
    if do_contrast:
        img = auto_contrast(img, strength=1.15)
    if do_sharpen:
        img = auto_sharpen(img, strength=1.15)
    return img
