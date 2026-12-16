"""美学评分：构图 / 色彩 / 影调 / 主体

纯启发式（不依赖模型），在缩小图上计算，单张约 50ms。
输出 0-100 的四个子维度分与综合美学分，以及可读的改进提示。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

MAX_EDGE = 900


@dataclass
class AestheticReport:
    score: float = 50.0          # 综合美学分 0-100
    composition: float = 50.0    # 构图（三分法 / 平衡 / 主体集中度）
    color: float = 50.0          # 色彩（彩度 / 饱和度 / 色偏）
    tone: float = 50.0           # 影调（曝光 / 高光阴影 / 对比 / 动态）
    subject: float = 50.0        # 主体（中心锐度 / 位置）
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "aesthetic": round(self.score, 1),
            "composition": round(self.composition, 1),
            "color": round(self.color, 1),
            "tone": round(self.tone, 1),
            "subject": round(self.subject, 1),
            "aesthetic_notes": self.notes,
        }


def _clamp(v: float) -> float:
    return float(max(0.0, min(100.0, v)))


def _downscale(rgb: np.ndarray, max_edge: int = MAX_EDGE) -> np.ndarray:
    h, w = rgb.shape[:2]
    s = max_edge / max(h, w)
    if s < 1:
        return cv2.resize(rgb, (max(1, int(w * s)), max(1, int(h * s))),
                          interpolation=cv2.INTER_AREA)
    return rgb


def assess_aesthetic(rgb: np.ndarray) -> AestheticReport:
    """对 (H,W,3) uint8 RGB 图像做美学评估"""
    rep = AestheticReport()
    if rgb is None or getattr(rgb, "size", 0) == 0:
        return rep
    try:
        small = _downscale(np.asarray(rgb))
        f = small.astype(np.float32) / 255.0
        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
        h, w = gray.shape
        if h < 8 or w < 8:
            return rep

        r, g, b = f[..., 0], f[..., 1], f[..., 2]
        sat = f.max(axis=2) - f.min(axis=2)
        lum = 0.299 * r + 0.587 * g + 0.114 * b

        # ---- 显著性（局部对比 + 饱和度）----
        blur = cv2.GaussianBlur(gray, (0, 0), 3.0)
        local = np.abs(gray - blur)
        sal = cv2.GaussianBlur(0.65 * local + 0.35 * sat, (0, 0), 5.0)
        total = float(sal.sum()) + 1e-6
        ys, xs = np.mgrid[0:h, 0:w]
        cx = float((sal * xs).sum() / total) / max(1, w - 1)
        cy = float((sal * ys).sum() / total) / max(1, h - 1)

        # ---- 1. 构图 ----
        thirds = [(1 / 3, 1 / 3), (1 / 3, 2 / 3), (2 / 3, 1 / 3), (2 / 3, 2 / 3)]
        d = min(((cx - tx) ** 2 + (cy - ty) ** 2) ** 0.5 for tx, ty in thirds)
        rule = 100.0 * (1.0 - min(1.0, d / 0.32))

        lx = float(sal[:, : w // 2].sum())
        rx = float(sal[:, w // 2:].sum())
        bal_x = 100.0 * (1.0 - abs(lx - rx) / (lx + rx + 1e-6))
        ty_s = float(sal[: h // 2].sum())
        by_s = float(sal[h // 2:].sum())
        bal_y = 100.0 * (1.0 - abs(ty_s - by_s) / (ty_s + by_s + 1e-6))

        flat = np.sort(sal.ravel())[::-1]
        k = max(1, int(0.10 * flat.size))
        conc = float(flat[:k].sum()) / total
        conc_s = 100.0 * (1.0 - min(1.0, abs(conc - 0.45) / 0.45))

        rep.composition = _clamp(0.60 * rule + 0.18 * bal_x + 0.12 * bal_y + 0.10 * conc_s)

        # ---- 2. 色彩 ----
        rg = r - g
        yb = 0.5 * (r + g) - b
        cf = float(np.std(rg) + np.std(yb) +
                   0.3 * (np.mean(np.abs(rg)) + np.mean(np.abs(yb)))) * 100.0
        cf_s = 100.0 * float(np.clip((cf - 6.0) / 34.0, 0.0, 1.0))
        cf_s *= (1.0 - 0.4 * float(np.clip((cf - 55.0) / 30.0, 0.0, 1.0)))

        mean_sat = float(sat.mean())
        sat_s = 100.0 * (1.0 - min(1.0, abs(mean_sat - 0.32) / 0.32))

        means = np.array([r.mean(), g.mean(), b.mean()], dtype=np.float32) + 1e-6
        dev = float(means.std() / means.mean())
        cast_s = 100.0 * float(np.clip(1.0 - dev / 0.16, 0.0, 1.0))

        rep.color = _clamp(0.45 * cf_s + 0.30 * sat_s + 0.25 * cast_s)

        # ---- 3. 影调 ----
        mean_l = float(lum.mean())
        expo_s = 100.0 * float(np.exp(-((mean_l - 0.46) ** 2) / (2 * 0.16 ** 2)))
        clip_hi = float((lum > 0.96).mean())
        clip_lo = float((lum < 0.03).mean())
        clip_s = 100.0 * float(np.clip(1.0 - (clip_hi * 3.0 + clip_lo * 2.0) / 0.10, 0.0, 1.0))
        std_l = float(lum.std())
        con_s = 100.0 * float(np.exp(-((std_l - 0.21) ** 2) / (2 * 0.11 ** 2)))
        p2, p98 = np.percentile(lum, [2, 98])
        range_s = 100.0 * float(np.clip((p98 - p2) / 0.75, 0.0, 1.0))

        rep.tone = _clamp(0.34 * expo_s + 0.26 * clip_s + 0.22 * con_s + 0.18 * range_s)

        # ---- 4. 主体 ----
        gray_u8 = (gray * 255.0).astype(np.uint8)
        lap = np.abs(cv2.Laplacian(gray_u8, cv2.CV_32F))
        ch0, ch1 = h // 4, 3 * h // 4
        cw0, cw1 = w // 4, 3 * w // 4
        center_lap = float(lap[ch0:ch1, cw0:cw1].mean()) + 1e-6
        all_lap = float(lap.mean()) + 1e-6
        ratio = center_lap / all_lap
        ratio_s = 100.0 * float(np.clip((ratio - 0.85) / 1.0, 0.0, 1.0))
        pos_s = 100.0 * (1.0 - min(1.0, abs(cx - 0.45) / 0.45))
        rep.subject = _clamp(0.55 * ratio_s + 0.45 * pos_s)

        # ---- 综合 ----
        rep.score = _clamp(0.30 * rep.composition + 0.25 * rep.color +
                           0.25 * rep.tone + 0.20 * rep.subject)

        # ---- 提示 ----
        notes = rep.notes
        if clip_hi > 0.03:
            notes.append("高光有溢出")
        if clip_lo > 0.08:
            notes.append("暗部死黑偏多")
        if mean_l < 0.32:
            notes.append("整体偏暗")
        elif mean_l > 0.62:
            notes.append("整体偏亮")
        if d > 0.30:
            notes.append("主体偏离三分点")
        if cf < 12.0:
            notes.append("色彩偏寡淡")
        elif cf > 55.0:
            notes.append("色彩偏浓")
        if dev > 0.12:
            notes.append("存在明显色偏")
        if ratio < 0.9:
            notes.append("主体不够突出")

        for name in ("score", "composition", "color", "tone", "subject"):
            setattr(rep, name, round(getattr(rep, name), 1))
        return rep
    except Exception:
        return rep
