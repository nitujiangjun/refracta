"""AI 增强：低光增强（Zero-DCE）+ 主体分割（u2netp）+ 局部曝光

- 低光增强：Zero-DCE 的 DCE-Net（7 层卷积，79416 参数，ONNX 312KB），
  按像素估计高阶亮度曲线，专治暗光/夜景的"提亮就发灰、暗部全是噪点"
- 主体分割：u2netp（4.4MB），得到主体/背景蒙版，用于画面分区
- 局部曝光：按局部亮度做逐区域提亮，作为模型不可用时的兜底与补充

模型缺失时自动降级为纯算法路径，不影响其他功能。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import cv2
import numpy as np

_MODEL_DIR = Path(__file__).resolve().parent.parent.parent / "models"
_SESSION = None
_SESSION_TRIED = False
_LL_SESSION = None
_LL_TRIED = False
_MASK_CACHE: dict = {}
_LL_CACHE: dict = {}


def model_available() -> bool:
    return (_MODEL_DIR / "u2netp.onnx").exists()


def lowlight_available() -> bool:
    return (_MODEL_DIR / "zero_dce.onnx").exists()


def _session_options():
    """限制推理线程数，避免和扫描/解码抢 CPU"""
    import onnxruntime as ort

    opt = ort.SessionOptions()
    opt.intra_op_num_threads = 2
    opt.inter_op_num_threads = 1
    return opt


def _session():
    """惰性加载 ONNX 会话（只尝试一次）"""
    global _SESSION, _SESSION_TRIED
    if _SESSION is not None:
        return _SESSION
    if _SESSION_TRIED:
        return None
    _SESSION_TRIED = True
    try:
        import onnxruntime as ort

        path = _MODEL_DIR / "u2netp.onnx"
        if not path.exists():
            return None
        _SESSION = ort.InferenceSession(
            str(path), providers=["CPUExecutionProvider"],
            sess_options=_session_options())
    except Exception:
        _SESSION = None
    return _SESSION


def _ll_session():
    global _LL_SESSION, _LL_TRIED
    if _LL_SESSION is not None:
        return _LL_SESSION
    if _LL_TRIED:
        return None
    _LL_TRIED = True
    try:
        import onnxruntime as ort

        path = _MODEL_DIR / "zero_dce.onnx"
        if not path.exists():
            return None
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 4
        opt.inter_op_num_threads = 1
        opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        _LL_SESSION = ort.InferenceSession(
            str(path), providers=["CPUExecutionProvider"], sess_options=opt)
    except Exception:
        _LL_SESSION = None
    return _LL_SESSION


def _cache_key(rgb: np.ndarray) -> tuple:
    """用降采样像素做键：同一张图反复换风格时不必重复推理"""
    sample = np.ascontiguousarray(rgb[::64, ::64])
    return (rgb.shape, int(sample.sum()), int(sample.std() * 1000), sample.tobytes()[:64])


def subject_mask(rgb: np.ndarray, size: int = 320) -> Optional[np.ndarray]:
    """显著性主体蒙版（0-1 浮点，与原图同尺寸）；模型不可用时返回 None"""
    sess = _session()
    if sess is None or rgb is None or getattr(rgb, "size", 0) == 0:
        return None

    key = _cache_key(rgb)
    cached = _MASK_CACHE.get(key)
    if cached is not None:
        return cached

    try:
        h, w = rgb.shape[:2]
        small = cv2.resize(rgb, (size, size), interpolation=cv2.INTER_AREA)
        x = small.astype(np.float32) / max(1.0, float(small.max()))
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        x = (x - mean) / std
        x = np.transpose(x, (2, 0, 1))[None, ...]

        out = sess.run(None, {sess.get_inputs()[0].name: x})[0]
        m = out[0, 0] if out.ndim == 4 else out[0]
        m = (m - float(m.min())) / max(1e-6, float(m.max() - m.min()))
        m = cv2.resize(m.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
        m = cv2.GaussianBlur(m, (0, 0), 3.0)
        if len(_MASK_CACHE) > 8:
            _MASK_CACHE.clear()
        _MASK_CACHE[key] = m
        return m
    except Exception:
        return None


def lowlight_gain(rgb: np.ndarray, size: int = 160) -> Optional[np.ndarray]:
    """Zero-DCE 估计的亮度增益图（小图，通道与输入同尺寸；结果缓存）

    只保留"提亮"方向（gain >= 1），避免模型把画面压暗。
    """
    sess = _ll_session()
    if sess is None or rgb is None or getattr(rgb, "size", 0) == 0:
        return None

    key = _cache_key(rgb)
    cached = _LL_CACHE.get(key)
    if cached is not None:
        return cached

    try:
        h, w = rgb.shape[:2]
        s = size / float(max(h, w))
        nw, nh = max(64, int(round(w * s))), max(64, int(round(h * s)))
        small = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)
        x = small.astype(np.float32) / 255.0
        out = sess.run(
            None, {sess.get_inputs()[0].name: x.transpose(2, 0, 1)[None]})[0][0]
        out = np.clip(out.transpose(1, 2, 0), 1e-3, 1.0)
        gain = np.clip(out / np.maximum(x, 0.02), 1.0, 6.0)
        gain = cv2.GaussianBlur(gain.astype(np.float32), (0, 0), 1.2)
    except Exception:
        return None

    if len(_LL_CACHE) > 4:
        _LL_CACHE.clear()
    _LL_CACHE[key] = gain
    return gain


def lowlight_enhance(rgb: np.ndarray, strength: float) -> np.ndarray:
    """AI 低光增强（0-1）：按模型曲线提亮暗部，高光软压缩

    模型不可用时退回光照图算法，行为保持一致。
    """
    if strength <= 0.0 or rgb is None or getattr(rgb, "size", 0) == 0:
        return rgb
    k = min(1.0, float(strength))
    gain = lowlight_gain(rgb)
    if gain is None:
        return local_exposure(rgb, k)

    h, w = rgb.shape[:2]
    big = cv2.resize(gain, (w, h), interpolation=cv2.INTER_LINEAR)
    f = rgb.astype(np.float32) / 255.0
    f = f * (1.0 + (big - 1.0) * k)
    # 提亮后高光容易死白，做软压缩（强度随 k 增长）
    over = np.maximum(f - 0.82, 0.0)
    f = f - over * 0.55 * min(1.0, k * 2.0)
    return np.clip(f * 255.0, 0, 255).astype(np.uint8)


def local_exposure(rgb: np.ndarray, strength: float) -> np.ndarray:
    """局部曝光：按光照图分区提亮，暗部提得多、亮部几乎不动"""
    if strength <= 0.0:
        return rgb
    f = rgb.astype(np.float32) / 255.0
    light = f.max(axis=2)
    sigma = max(3.0, min(rgb.shape[:2]) / 60.0)
    light_smooth = cv2.GaussianBlur(light, (0, 0), sigma)

    # 越暗的区域增益越大（上限 4.5 倍），亮部不增益
    gain = np.power(np.maximum(light_smooth, 0.02), -0.55 * strength)
    gain = np.clip(gain, 1.0, 4.5)
    out = f * gain[..., None]

    # 高光软压缩，避免提亮后死白
    over = np.maximum(out - 0.80, 0.0)
    out = out - over * 0.55
    return np.clip(out * 255.0, 0, 255).astype(np.uint8)


def subject_pop(rgb: np.ndarray, strength: float,
                mask: Optional[np.ndarray] = None) -> np.ndarray:
    """主体突出：背景略压暗并降饱和，主体保持原样"""
    if strength <= 0.0:
        return rgb
    if mask is None:
        mask = subject_mask(rgb)
    if mask is None:
        return rgb

    f = rgb.astype(np.float32) / 255.0
    bg = (1.0 - mask) * strength
    lum = (f[..., 0] * 0.299 + f[..., 1] * 0.587 + f[..., 2] * 0.114)[..., None]
    # 背景：压暗 16% + 降饱和 25%
    f = f * (1.0 - 0.16 * bg[..., None])
    f = f + (lum - f) * (0.25 * bg[..., None])
    return np.clip(f * 255.0, 0, 255).astype(np.uint8)
