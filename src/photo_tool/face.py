"""人脸检测：YuNet（ONNX Runtime，CPU，约 230KB）

用途：给场景识别判断"画面里有没有人、人多近"。
之前用人脸肤色掩膜占比来猜，结果把红墙、砖木建筑、秋天黄叶都当成人，
174 张真实样片里 105 张被误判成"拍娃"。人脸检测没有这个问题。

模型缺失或推理失败时返回空列表，调用方自动退回旧启发式。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

_MODEL_DIR = Path(__file__).resolve().parent.parent.parent / "models"
_MODEL_NAME = "face_detection_yunet_2023mar.onnx"
_INPUT = 640
_STRIDES = (8, 16, 32)
_SESSION = None
_SESSION_TRIED = False
_CACHE: dict = {}


@dataclass
class Face:
    x: int
    y: int
    w: int
    h: int
    score: float

    @property
    def area(self) -> int:
        return self.w * self.h


def model_available() -> bool:
    return (_MODEL_DIR / _MODEL_NAME).exists()


def _session():
    """惰性加载（只尝试一次），限制线程数避免和扫描抢 CPU"""
    global _SESSION, _SESSION_TRIED
    if _SESSION is not None:
        return _SESSION
    if _SESSION_TRIED:
        return None
    _SESSION_TRIED = True
    try:
        import onnxruntime as ort

        path = _MODEL_DIR / _MODEL_NAME
        if not path.exists():
            return None
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 2
        opt.inter_op_num_threads = 1
        _SESSION = ort.InferenceSession(
            str(path), providers=["CPUExecutionProvider"], sess_options=opt)
    except Exception:
        _SESSION = None
    return _SESSION


def _raw_boxes(sess, canvas_bgr: np.ndarray, threshold: float):
    """一次前向 → 候选框（640×640 画布坐标）"""
    blob = np.transpose(canvas_bgr.astype(np.float32), (2, 0, 1))[None]
    out = sess.run(None, {sess.get_inputs()[0].name: blob})
    boxes = []
    for k, stride in enumerate(_STRIDES):
        cls = out[k].reshape(-1)
        obj = out[k + 3].reshape(-1)
        bbox = out[k + 6].reshape(-1, 4)
        grid = _INPUT // stride
        score = np.sqrt(np.clip(cls, 0.0, 1.0) * np.clip(obj, 0.0, 1.0))
        for idx in np.where(score >= threshold)[0]:
            i, j = divmod(int(idx), grid)
            cx = (j + bbox[idx, 0]) * stride
            cy = (i + bbox[idx, 1]) * stride
            w = float(np.exp(bbox[idx, 2])) * stride
            h = float(np.exp(bbox[idx, 3])) * stride
            boxes.append((cx - w / 2, cy - h / 2, w, h, float(score[idx])))
    return boxes


def _iou(a, b) -> float:
    ax2, ay2 = a[0] + a[2], a[1] + a[3]
    bx2, by2 = b[0] + b[2], b[1] + b[3]
    ix = max(0.0, min(ax2, bx2) - max(a[0], b[0]))
    iy = max(0.0, min(ay2, by2) - max(a[1], b[1]))
    inter = ix * iy
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def _nms(boxes, iou_thr: float = 0.35, keep: int = 20):
    boxes = sorted(boxes, key=lambda b: b[4], reverse=True)
    out = []
    for b in boxes:
        if all(_iou(b, k) < iou_thr for k in out):
            out.append(b)
        if len(out) >= keep:
            break
    return out


def _cache_key(rgb: np.ndarray) -> tuple:
    sample = np.ascontiguousarray(rgb[::48, ::48])
    return (rgb.shape, int(sample.sum()), int(sample.std() * 1000))


def detect_faces(rgb: np.ndarray, threshold: float = 0.55) -> list[Face]:
    """检测人脸，坐标对应传入图像的像素尺寸（按面积从大到小）"""
    sess = _session()
    if sess is None or rgb is None or getattr(rgb, "size", 0) == 0:
        return []

    key = _cache_key(rgb)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached

    try:
        h, w = rgb.shape[:2]
        scale = _INPUT / float(max(h, w))
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        ox, oy = (_INPUT - nw) // 2, (_INPUT - nh) // 2
        canvas = np.zeros((_INPUT, _INPUT, 3), np.uint8)
        canvas[oy:oy + nh, ox:ox + nw] = cv2.resize(
            rgb, (nw, nh), interpolation=cv2.INTER_AREA)

        boxes = _raw_boxes(sess, cv2.cvtColor(canvas, cv2.COLOR_RGB2BGR), threshold)
        boxes = _nms(boxes)

        faces = []
        for bx, by, bw, bh, score in boxes:
            x = int(round((bx - ox) / scale))
            y = int(round((by - oy) / scale))
            bw2 = int(round(bw / scale))
            bh2 = int(round(bh / scale))
            x = max(0, min(w - 1, x))
            y = max(0, min(h - 1, y))
            bw2 = max(1, min(w - x, bw2))
            bh2 = max(1, min(h - y, bh2))
            faces.append(Face(x, y, bw2, bh2, score))
        faces.sort(key=lambda f: f.area, reverse=True)
    except Exception:
        faces = []

    if len(_CACHE) > 8:
        _CACHE.clear()
    _CACHE[key] = faces
    return faces


def face_luminance(rgb: np.ndarray, face: Face) -> float:
    """人脸区域平均亮度（取框内中心 70%，避开头发与背景）"""
    h, w = rgb.shape[:2]
    cx0 = face.x + int(face.w * 0.15)
    cy0 = face.y + int(face.h * 0.15)
    cx1 = min(w, face.x + int(face.w * 0.85))
    cy1 = min(h, face.y + int(face.h * 0.85))
    if cx1 <= cx0 or cy1 <= cy0:
        return 0.0
    patch = rgb[cy0:cy1, cx0:cx1].astype(np.float32) / 255.0
    return float((patch[..., 0] * 0.299 + patch[..., 1] * 0.587
                  + patch[..., 2] * 0.114).mean())
