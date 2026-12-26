"""线稿上色管线：线稿提取 → 区域分割 → 对话上色 → 风格化 → 合成

五个阶段彼此独立：每个阶段只吃上一步的图像 / 蒙版 + 本阶段参数，
输入输出都是 numpy 数组，便于界面逐步预览、逐步重算与按阶段缓存。

只依赖 opencv + numpy，不引入新的第三方包；AI 只负责读懂"想要什么颜色"，
具体上色全部在本地算，因此每一步都可回退、可微调、可复现。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional, Sequence

import cv2
import numpy as np

STAGES = ("line", "segment", "color", "style", "compose")

STAGE_TITLES = {
    "line": "线稿提取",
    "segment": "区域分割",
    "color": "对话上色",
    "style": "风格化",
    "compose": "合成导出",
}

LINE_STYLES = {"pencil": "铅笔速写", "ink": "墨线", "woodcut": "木刻"}
PAINT_STYLES = {"watercolor": "水彩", "marker": "马克笔",
                "cel": "赛璐璐", "screen": "丝网印"}
PAPERS = {"none": "纸白", "warm": "暖相纸", "cool": "冷压纸"}

# 内置调色板（已按亮度从暗到亮排好）；AI 不可用时直接选
PALETTES: dict[str, tuple[str, list[str]]] = {
    "morandi": ("莫兰迪", ["#3f4045", "#7d7a72", "#b6ada0", "#d8cfc0", "#efe8db"]),
    "dusk": ("暮色青紫", ["#232433", "#3d4a63", "#6f7f9a", "#a9a7b8", "#e3d9d2"]),
    "warm": ("暖阳", ["#4a3427", "#8c5a3c", "#c98b52", "#e8c08a", "#f6e8cd"]),
    "teal": ("青橙", ["#1f2b2e", "#2f5d63", "#6ba0a1", "#d9a06a", "#f2ddc4"]),
    "ink": ("水墨", ["#2b2b2b", "#5b5450", "#8d8478", "#c4bcae", "#f0ece2"]),
}

PAPER_WHITE = np.array([250.0, 247.0, 240.0], np.float32)
INK_COLOR = np.array([38.0, 32.0, 26.0], np.float32)   # 暖黑，不用纯黑

# 语义分区：先按画面内容分成"功能块"，再用功能色重新上色，
# 颜色不再复刻原片，而是编码"这块是什么"。
SEMANTIC_CLASSES = ("sky", "vegetation", "water", "building", "road",
                    "person", "other")

CLASS_TITLES = {
    "sky": "天空",
    "vegetation": "植被",
    "water": "水体",
    "building": "建筑",
    "road": "道路",
    "person": "人物",
    "other": "其他",
}

# 每套方案给每个类别一个功能色；图例与铺色共用同一份
SEMANTIC_SCHEMES: dict[str, tuple[str, dict[str, str]]] = {
    "plan": ("规划示意", {
        "sky": "#A8C4D9", "vegetation": "#8FB07A", "water": "#6FA8B8",
        "building": "#D9C8A6", "road": "#BEB8AC", "person": "#D97B54",
        "other": "#E3DCCB"}),
    "warm": ("暖色科普", {
        "sky": "#F0C88E", "vegetation": "#A8A05A", "water": "#7FA8A0",
        "building": "#D9A66F", "road": "#C9B79C", "person": "#C96A4A",
        "other": "#EFE2C8"}),
    "cool": ("冷科技", {
        "sky": "#7FA8C9", "vegetation": "#7FB39A", "water": "#5C8FB0",
        "building": "#A9B8C9", "road": "#8C9AA8", "person": "#C9785A",
        "other": "#E2E8ED"}),
    "muted": ("低饱和分类", {
        "sky": "#B9C4CC", "vegetation": "#A9B29B", "water": "#9FB3B8",
        "building": "#C9BFAE", "road": "#B5AFA4", "person": "#C79A86",
        "other": "#DCD6C9"}),
}


# ============================================================
# 参数模型（每个阶段一组，界面上每步只展示自己那一组）
# ============================================================

@dataclass
class LineParams:
    style: str = "pencil"      # pencil / ink / woodcut
    strength: int = 65         # 笔画浓度（结构线）
    width: int = 30            # 线宽
    detail: int = 55           # 细节密度
    cleanup: int = 35          # 去噪（去掉零星碎点）
    struct: int = 70           # 结构线浓度（轮廓 / 边缘）
    texture: int = 30          # 纹理线浓度（砖缝、叶脉、织物；0 = 关闭）


@dataclass
class SegmentParams:
    simplify: int = 55         # 区域简化（色块数量）
    min_region: int = 25       # 最小区域（小碎块并入邻近色）


@dataclass
class ColorParams:
    prompt: str = ""
    mode: str = "semantic"     # semantic 语义功能色 / palette 调色板亮度
    scheme: str = "plan"       # 语义配色方案
    palette: list[str] = field(
        default_factory=lambda: list(PALETTES["morandi"][1]))
    density: int = 70          # 上色浓度（越低越像淡彩）
    layers: int = 3            # 明暗分层数
    saturation: int = 55       # 饱和度
    keep_subject: bool = True  # 主体保留原色（仅 palette 模式）


@dataclass
class StyleParams:
    style: str = "watercolor"  # watercolor / marker / cel / screen
    strength: int = 60         # 风格强度
    texture: int = 40          # 纸纹
    edge: int = 40             # 边缘重描


@dataclass
class ComposeParams:
    line_opacity: int = 90     # 线稿压色深度
    paper: str = "warm"        # none / warm / cool
    grain: int = 15            # 颗粒


@dataclass
class SketchParams:
    line: LineParams = field(default_factory=LineParams)
    segment: SegmentParams = field(default_factory=SegmentParams)
    color: ColorParams = field(default_factory=ColorParams)
    style: StyleParams = field(default_factory=StyleParams)
    compose: ComposeParams = field(default_factory=ComposeParams)

    def stage_params(self, stage: str):
        return getattr(self, stage)

    def stage_signature(self, stage: str) -> tuple:
        """阶段参数签名：变了就说明该阶段及之后都要重算。"""
        return tuple(sorted(asdict(self.stage_params(stage)).items()))


# ============================================================
# 小工具
# ============================================================

def hex_to_rgb(value: str) -> Optional[np.ndarray]:
    s = (value or "").strip().lstrip("#")
    if len(s) != 6:
        return None
    try:
        return np.array([int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)],
                        np.float32)
    except ValueError:
        return None


def sort_palette(colors: Sequence[str]) -> list[str]:
    """按亮度从暗到亮排序，上色时才好按层次铺。"""
    valid = []
    for c in colors:
        arr = hex_to_rgb(c)
        if arr is not None:
            valid.append((float(arr @ np.array([0.299, 0.587, 0.114])), "#" + c.strip().lstrip("#").upper()))
    valid.sort(key=lambda x: x[0])
    return [c for _, c in valid]


def palette_rgb(colors: Sequence[str]) -> np.ndarray:
    """调色板 → (N,3) float32，太短时用莫兰迪兜底。"""
    arrs = [a for a in (hex_to_rgb(c) for c in colors) if a is not None]
    if len(arrs) < 2:
        arrs = [hex_to_rgb(c) for c in PALETTES["morandi"][1]]
    return np.stack(arrs).astype(np.float32)


def _pct(value: int, lo: float = 0.0, hi: float = 1.0) -> float:
    """0-100 的界面值 → lo..hi 的系数。"""
    return lo + (hi - lo) * max(0.0, min(100.0, float(value))) / 100.0


def _paper_texture(h: int, w: int, amount: int) -> np.ndarray:
    """确定性纸纹：同一张图反复渲染纹理不变，预览不会闪。"""
    rng = np.random.default_rng(20240521)
    fine = rng.normal(0.0, 1.0, (h, w)).astype(np.float32)
    fine = cv2.GaussianBlur(fine, (0, 0), 1.1)
    fiber = rng.normal(0.0, 1.0, (max(2, h // 3), max(2, w // 3))).astype(np.float32)
    fiber = cv2.resize(fiber, (w, h), interpolation=cv2.INTER_LINEAR)
    noise = fine * 0.65 + fiber * 0.35
    noise /= (float(noise.std()) + 1e-6)
    return noise * (_pct(amount) * 12.0)


def _posterize(img: np.ndarray, levels: int) -> np.ndarray:
    levels = max(2, int(levels))
    step = 255.0 / (levels - 1)
    return (np.round(img / step) * step).astype(np.float32)


def _halftone(gray: np.ndarray, cell: int = 6) -> np.ndarray:
    """网点：暗的地方点大，亮的地方点小。"""
    h, w = gray.shape
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.sqrt(((xx % cell) - cell / 2.0) ** 2 +
                   ((yy % cell) - cell / 2.0) ** 2)
    radius = (1.0 - gray / 255.0) * (cell * 0.62)
    return (dist < radius).astype(np.float32)


def _keep_large_components(mask: np.ndarray, min_area: int) -> np.ndarray:
    n, labels, stats, _ = cv2.connectedComponentsWithStats(
        (mask > 0).astype(np.uint8), 8)
    if n <= 1:
        return mask
    keep = np.zeros(n, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
    return np.where(keep[labels], mask, 0).astype(np.uint8)


# ============================================================
# 阶段 1：线稿提取
# ============================================================

def extract_line(rgb: np.ndarray, p: LineParams) -> np.ndarray:
    """兼容入口：只要合成后的线稿（结构线 + 纹理线）。"""
    return extract_lines(rgb, p)["ink"]


def extract_lines(rgb: np.ndarray, p: LineParams) -> dict:
    """把线稿拆成结构线与纹理线。

    结构线回答"这是什么形状"（轮廓、边缘，保留铅笔/墨线/木刻的画风），
    纹理线回答"表面有什么"（砖缝、叶脉、织物、草叶），可以单独关掉。
    重新填色时结构线保证可读，纹理线决定细节多少。

    Returns:
        {"struct": uint8, "texture": uint8, "ink": uint8}，255 = 笔画
    """
    struct = _structure_lines(rgb, p)
    texture = _texture_lines(rgb, p)
    return {"struct": struct, "texture": texture,
            "ink": _merge_lines(struct, texture)}


def _structure_lines(rgb: np.ndarray, p: LineParams) -> np.ndarray:
    """结构线：轮廓与边缘，按画风走原有提取逻辑。"""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    gray = cv2.medianBlur(gray, 3)

    if p.style in ("ink", "woodcut"):
        block = 2 * int(round(4 + p.detail / 100.0 * 10)) + 1      # 9..29
        c = 3 + int(round(p.strength / 100.0 * 10))                # 3..13
        smooth = cv2.bilateralFilter(gray, 5, 40, 40)
        ink = cv2.adaptiveThreshold(
            smooth, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV, block, c)
        if p.style == "woodcut":
            ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    else:
        sigma = 8.0 - p.detail / 100.0 * 6.0                        # 8..2
        inv = 255 - gray
        blur = 255.0 - cv2.GaussianBlur(inv, (0, 0), sigma).astype(np.float32)
        dodge = cv2.divide(gray, np.maximum(blur, 1.0).astype(np.uint8), scale=256)
        ink = (255 - dodge).astype(np.float32)
        black = (100 - p.strength) * 0.45                           # 浓度→黑场
        ink = np.clip((ink - black) / max(1.0, 255 - black) * 255.0, 0, 255)
        ink = ink.astype(np.uint8)

    width = int(round(p.width / 100.0 * 3)) + (1 if p.style == "woodcut" else 0)
    if width > 0:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                           (2 * width + 1, 2 * width + 1))
        ink = cv2.dilate(ink, kernel)
    if p.cleanup > 0:
        ink = _keep_large_components(ink, int(4 + p.cleanup * 1.2))
    # 结构线浓度：0 时保留三成（还看得出形），100 时加重
    factor = 0.3 + 1.0 * _pct(p.struct)
    return np.clip(ink.astype(np.float32) * factor, 0, 255).astype(np.uint8)


def _texture_lines(rgb: np.ndarray, p: LineParams) -> np.ndarray:
    """纹理线：高频细节（Difference of Gaussian），独立控制浓度。"""
    if p.texture <= 0:
        return np.zeros(rgb.shape[:2], np.uint8)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    fine = cv2.GaussianBlur(gray, (0, 0), 1.0)
    coarse = cv2.GaussianBlur(gray, (0, 0), 3.2)
    dog = np.abs(fine - coarse)                     # 只留表面细节
    thr = 12.0 - p.detail / 100.0 * 6.0             # 12..6，细节越高越敏感
    tex = np.clip((dog - thr) / max(1.0, thr * 3.0) * 255.0, 0, 255)
    tex = cv2.GaussianBlur(tex, (0, 0), 0.6)        # 抗锯齿，像笔尖
    tex = np.clip(tex, 0, 255).astype(np.uint8)
    if p.cleanup > 0:
        tex = _keep_large_components(tex, int(3 + p.cleanup * 0.9))
    return np.clip(tex.astype(np.float32) * _pct(p.texture), 0, 255).astype(np.uint8)


def _merge_lines(struct: np.ndarray, texture: np.ndarray) -> np.ndarray:
    """结构线优先：已经被轮廓占掉的像素不再叠纹理，避免糊成一团。"""
    if texture is None or not texture.any():
        return struct
    free = struct < 32
    return np.maximum(struct, np.where(free, texture, 0)).astype(np.uint8)


def line_preview(ink: np.ndarray) -> np.ndarray:
    """线稿单独看：暖白纸面 + 暖黑笔画。"""
    paper = np.empty(ink.shape + (3,), np.uint8)
    paper[...] = (250, 247, 240)
    alpha = (ink.astype(np.float32) / 255.0)[..., None]
    return np.clip(paper * (1 - alpha) + INK_COLOR * alpha, 0, 255).astype(np.uint8)


# ============================================================
# 阶段 2：区域分割
# ============================================================

def segment_regions(rgb: np.ndarray, ink: np.ndarray,
                    p: SegmentParams) -> dict:
    """把画面压成若干闭环色块，作为上色的底版。

    在小图上做 k-means（快），再把标签最近邻放大回原尺寸；
    被线稿覆盖的像素不算进任何区域，避免线条被染色。
    """
    h, w = rgb.shape[:2]
    scale = min(1.0, 640.0 / max(h, w))
    small = cv2.resize(rgb, (max(1, int(round(w * scale))),
                             max(1, int(round(h * scale)))),
                       interpolation=cv2.INTER_AREA)

    k = 4 + int(round(max(0, min(100, p.simplify)) / 100.0 * 8))    # 4..12
    samples = small.reshape(-1, 3).astype(np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 14, 1.0)
    _, labels_small, _ = cv2.kmeans(
        samples, k, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
    labels_small = labels_small.reshape(small.shape[:2]).astype(np.uint8)

    # kmeans 只按颜色聚类，同一块会散落全图；再拆成空间连通的区域，
    # 位置 / 形状 / 纹理这些特征才有意义，功能色也就是真正的"分区"。
    min_px = max(1, int(labels_small.size * _pct(p.min_region, 0.0005, 0.006)))
    region_small, centers = _relabel_connected(labels_small, small, min_px)

    labels = cv2.resize(region_small.astype(np.int16), (w, h),
                        interpolation=cv2.INTER_NEAREST)
    labels[ink > 200] = 255                     # 线条像素不属于任何色块
    c8 = np.clip(centers, 0, 255).astype(np.uint8)
    preview = c8[np.where(labels == 255, 0, labels)]
    return {"labels": labels.astype(np.int16), "centers": centers,
            "preview": preview,
            "features": _region_features(small, region_small, centers)}


_MAX_REGIONS = 200      # 区域过多时只留最大的这些，其余用最近邻填充


def _relabel_connected(labels_small: np.ndarray, rgb_small: np.ndarray,
                       min_px: int) -> tuple[np.ndarray, np.ndarray]:
    """把颜色标签拆成空间连通的区域，返回 (区域图, 每区域平均色)。"""
    region = np.full(labels_small.shape, -1, np.int32)
    centers: list[np.ndarray] = []
    areas: list[int] = []

    for color_id in np.unique(labels_small):
        mask = (labels_small == color_id).astype(np.uint8)
        n, cc, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        for c in range(1, n):
            area = int(stats[c, cv2.CC_STAT_AREA])
            if area < min_px:
                continue
            sel = cc == c
            region[sel] = len(centers)
            centers.append(rgb_small[sel].mean(axis=0).astype(np.float32))
            areas.append(area)

    if not centers:                       # 全是碎块：整张算一块
        mean = rgb_small.reshape(-1, 3).mean(axis=0).astype(np.float32)
        return np.zeros(labels_small.shape, np.int32), mean[None, :]

    if len(centers) > _MAX_REGIONS:       # 只保留最大的若干区域
        keep = sorted(np.argsort(areas)[-_MAX_REGIONS:].tolist())
        remap = np.full(len(centers), -1, np.int32)
        kept: list[np.ndarray] = []
        for old in keep:
            remap[old] = len(kept)
            kept.append(centers[old])
        valid = region >= 0
        region[valid] = remap[region[valid]]
        centers = kept

    unknown = region < 0
    if unknown.any():                     # 碎块像素归到最近的大区域
        for _ in range(64):               # 逐层向外传播，碎块尺度远小于 64 像素
            if not unknown.any():
                break
            padded = np.pad(region, 1, constant_values=-1)
            cand = np.where(
                padded[:-2, 1:-1] >= 0, padded[:-2, 1:-1],
                np.where(padded[2:, 1:-1] >= 0, padded[2:, 1:-1],
                         np.where(padded[1:-1, :-2] >= 0, padded[1:-1, :-2],
                                  padded[1:-1, 2:])))
            fill = unknown & (cand >= 0)
            region[fill] = cand[fill]
            unknown = region < 0
        if unknown.any():
            region[unknown] = 0

    return region, np.stack(centers)


def _region_features(rgb_small: np.ndarray, labels_small: np.ndarray,
                     centers: np.ndarray) -> list[dict]:
    """每个色块的统计特征（供语义分类与图例使用，均归一化）。

    在小图上算：区域数 ≤ 12，整体几十毫秒，不影响拖动滑杆的手感。
    """
    h, w = labels_small.shape
    k = len(centers)
    total = max(1, h * w)
    counts = np.bincount(labels_small.ravel(), minlength=k)
    gray = cv2.cvtColor(rgb_small, cv2.COLOR_RGB2GRAY).astype(np.float32)
    grad = (np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
            + np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)))

    feats: list[dict] = []
    for i in range(k):
        mask = labels_small == i
        area = int(counts[i]) if i < len(counts) else 0
        r, g, b = (float(x) for x in centers[i])
        hi, lo = max(r, g, b), min(r, g, b)
        item = {
            "id": i,
            "rgb": (int(r), int(g), int(b)),
            "area": area / total,
            "cx": 0.5, "cy": 0.5, "bw": 0.0, "bh": 0.0,
            "top": 0.0, "bottom": 0.0,
            "sat": 0.0 if hi <= 1 else (hi - lo) / hi,
            "val": hi / 255.0,
            "green": (g - (r + b) / 2.0) / 255.0,
            "blue": (b - (r + g) / 2.0) / 255.0,
            "tex": 0.0,
        }
        if area > 0:
            ys, xs = np.nonzero(mask)
            item["cx"] = float(xs.mean()) / max(1, w - 1)
            item["cy"] = float(ys.mean()) / max(1, h - 1)
            item["bw"] = (float(xs.max() - xs.min()) + 1) / max(1, w)
            item["bh"] = (float(ys.max() - ys.min()) + 1) / max(1, h)
            item["top"] = float((ys < h / 3.0).mean())
            item["bottom"] = float((ys > h * 2.0 / 3.0).mean())
            item["tex"] = float(grad[mask].mean()) / 255.0
        feats.append(item)
    return feats


# ============================================================
# 阶段 3：对话式上色（AI 只给调色板，本地按层次铺色）
# ============================================================

def colorize(rgb: np.ndarray, seg: dict, p: ColorParams,
             subject: Optional[np.ndarray] = None) -> np.ndarray:
    """按调色板给色块铺色。

    调色板按亮度从暗到亮排序，画面里越亮的色块取到越靠后的颜色，
    所以"天空压成灰紫"这类要求，对应的是让 AI 把灰紫放在亮部一格。
    """
    labels = seg["labels"]
    centers = np.asarray(seg["centers"], np.float32)
    k = centers.shape[0]

    pal = palette_rgb(p.palette)
    lum = centers @ np.array([0.299, 0.587, 0.114], np.float32)
    order = np.argsort(lum)

    # 每个色块按亮度排队，从调色板里取对应的一档
    block_color = np.zeros((k, 3), np.float32)
    for rank, ci in enumerate(order):
        t = 0.0 if len(order) == 1 else rank / (len(order) - 1)
        block_color[ci] = pal[int(round(t * (len(pal) - 1)))]

    safe_labels = np.where(labels == 255, 0, labels)
    base = block_color[safe_labels]

    # 明暗分层：同一色块内部再压出几档，避免大平面死板
    layers = max(1, min(5, int(p.layers)))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    band = np.clip((gray * layers).astype(np.int32), 0, layers - 1)
    shade = 0.82 + 0.28 * band / max(1, layers - 1)
    out = np.minimum(base * shade[..., None], 252.0)   # 高光留一点余量，别死白

    # 主体保留原色：原片色相留七成，只向画风靠三成
    if p.keep_subject and subject is not None:
        m = np.clip(subject.astype(np.float32), 0.0, 1.0)[..., None]
        subject_col = rgb.astype(np.float32) * 0.7 + base * 0.3
        out = out * (1 - m) + subject_col * shade[..., None] * m

    density = _pct(p.density)
    out = PAPER_WHITE * (1 - density) + out * density

    hsv = cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8),
                       cv2.COLOR_RGB2HSV).astype(np.float32)
    hsv[..., 1] *= _pct(p.saturation, 0.2, 1.8)
    out = cv2.cvtColor(np.clip(hsv, 0, 255).astype(np.uint8),
                       cv2.COLOR_HSV2RGB)
    return out


# ============================================================
# 阶段 3b：语义分区上色（颜色编码"这块是什么"，而不是复刻原片）
# ============================================================

def classify_regions(seg: dict,
                     subject: Optional[np.ndarray] = None) -> dict[int, str]:
    """把每个色块归到一个语义类别（本地启发式，不联网）。

    判据只有四类信息：颜色偏向（绿/蓝）、明暗与饱和度、画面位置与形状、
    以及可选的主体蒙版重叠率。粗但稳定，换照片不会突变。
    """
    feats = seg.get("features") or []
    k = len(feats)
    subj_ratio: dict[int, float] = {}
    if subject is not None and k:
        mask = subject > 0.5
        frac = float(mask.mean())
        # u2netp 对剪影 / 大场景会输出接近全图，这种蒙版没有区分力，直接忽略
        if 0.02 <= frac <= 0.4:
            labels = seg["labels"]
            hit = np.bincount(labels[mask].ravel(), minlength=k)
            total = np.bincount(labels.ravel(), minlength=k)
            for i in range(k):
                if total[i] > 0:
                    subj_ratio[i] = float(hit[i]) / float(total[i])

    out: dict[int, str] = {}
    for f in feats:
        cid = int(f["id"])
        if subj_ratio.get(cid, 0.0) >= 0.7 and f["area"] < 0.3:
            out[cid] = "person"           # 只认"面积不大且几乎整块是主体"的
        elif f["area"] <= 0.0015:
            out[cid] = "other"
        elif ((f["cy"] < 0.45 or f["top"] > 0.22) and f["val"] > 0.52
              and f["sat"] < 0.45 and f["green"] < 0.03):
            out[cid] = "sky"
        elif f["blue"] > 0.04 and f["sat"] > 0.10 and f["tex"] < 0.3:
            out[cid] = "water"
        elif ((f["green"] > 0.03 and f["sat"] > 0.10)
              or (f["val"] < 0.42 and f["tex"] > 0.2)):
            out[cid] = "vegetation"       # 含逆光剪影：暗、高频、无绿色
        elif (f["bottom"] > 0.35 and f["sat"] < 0.15 and f["bh"] < 0.55):
            out[cid] = "road"
        else:
            out[cid] = "building"
    return out


def colorize_semantic(rgb: np.ndarray, seg: dict, classes: dict[int, str],
                      p: ColorParams) -> np.ndarray:
    """按语义类别铺功能色：同一类同一色，类内保留原图明暗层次。"""
    labels = seg["labels"]
    centers = np.asarray(seg["centers"], np.float32)
    k = centers.shape[0]
    scheme = SEMANTIC_SCHEMES.get(p.scheme, SEMANTIC_SCHEMES["plan"])[1]

    block = np.zeros((k, 3), np.float32)
    for i in range(k):
        color = scheme.get(classes.get(i, "other"), scheme["other"])
        arr = hex_to_rgb(color)
        block[i] = arr if arr is not None else PAPER_WHITE

    safe_labels = np.where(labels == 255, 0, labels)
    base = block[safe_labels]

    # 类内明暗：按原图亮度分档，避免整块死平
    layers = max(1, min(5, int(p.layers)))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    band = np.clip((gray * layers).astype(np.int32), 0, layers - 1)
    shade = 0.86 + 0.20 * band / max(1, layers - 1)
    out = np.minimum(base * shade[..., None], 252.0)

    density = _pct(p.density)
    out = PAPER_WHITE * (1 - density) + out * density

    hsv = cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8),
                       cv2.COLOR_RGB2HSV).astype(np.float32)
    hsv[..., 1] *= _pct(p.saturation, 0.3, 1.6)
    return cv2.cvtColor(np.clip(hsv, 0, 255).astype(np.uint8),
                        cv2.COLOR_HSV2RGB)


def region_legend(seg: dict, classes: dict[int, str],
                  scheme_key: str = "plan") -> list[tuple[str, str, float]]:
    """按类别汇总面积占比，返回 [(类别名, 功能色, 占比)]，占比从大到小。"""
    scheme = SEMANTIC_SCHEMES.get(
        scheme_key, SEMANTIC_SCHEMES["plan"])[1]
    total: dict[str, float] = {}
    for f in seg.get("features") or []:
        cls = classes.get(int(f["id"]), "other")
        total[cls] = total.get(cls, 0.0) + max(0.0, float(f["area"]))
    rows = [(CLASS_TITLES.get(c, c), scheme.get(c, scheme["other"]), r)
            for c, r in total.items() if r > 0.001]
    rows.sort(key=lambda row: -row[2])
    return rows


# ============================================================
# 阶段 4：风格化
# ============================================================

def apply_style(colored: np.ndarray, ink: np.ndarray,
                p: StyleParams) -> np.ndarray:
    k = _pct(p.strength)
    out = colored.astype(np.float32)

    if p.style == "watercolor":
        smooth = cv2.bilateralFilter(colored, 7, 60, 60).astype(np.float32)
        bleed = cv2.GaussianBlur(colored, (0, 0), 2.2).astype(np.float32)
        out = out * (1 - k) + (smooth * 0.6 + bleed * 0.4) * k
    elif p.style == "marker":
        flat = _posterize(colored.astype(np.float32), 10)
        out = out * (1 - k) + flat * k
    elif p.style == "cel":
        hsv = cv2.cvtColor(colored, cv2.COLOR_RGB2HSV)
        steps = 3
        v = hsv[..., 2].astype(np.float32) / 255.0
        q = np.clip((v * steps).astype(np.int32), 0, steps - 1)
        hsv2 = hsv.copy()
        hsv2[..., 2] = np.clip((q + 0.5) / steps * 255.0, 0, 255).astype(np.uint8)
        cel = cv2.cvtColor(hsv2, cv2.COLOR_HSV2RGB).astype(np.float32)
        out = out * (1 - k) + cel * k
    elif p.style == "screen":
        flat = _posterize(colored.astype(np.float32), 4)
        gray = cv2.cvtColor(colored, cv2.COLOR_RGB2GRAY).astype(np.float32)
        dots = _halftone(gray)[..., None]
        screened = flat * (0.55 + 0.75 * dots)
        out = out * (1 - k) + screened * k

    if p.texture > 0:
        h, w = colored.shape[:2]
        tex = _paper_texture(h, w, p.texture)[..., None]
        out = out * (1.0 + tex / 255.0)

    if p.edge > 0:
        halo = cv2.GaussianBlur((ink > 40).astype(np.float32), (0, 0), 1.6)
        out *= (1.0 - halo[..., None] * _pct(p.edge) * 0.35)

    return np.clip(out, 0, 255).astype(np.uint8)


# ============================================================
# 阶段 5：合成（压线稿 + 纸色 + 颗粒）
# ============================================================

def compose(styled: np.ndarray, ink: np.ndarray, p: ComposeParams) -> np.ndarray:
    alpha = (ink.astype(np.float32) / 255.0) * _pct(p.line_opacity)
    out = styled.astype(np.float32) * (1 - alpha[..., None]) \
        + INK_COLOR * alpha[..., None]

    if p.paper == "warm":
        out *= np.array([1.030, 1.000, 0.955], np.float32)
    elif p.paper == "cool":
        out *= np.array([0.975, 1.000, 1.040], np.float32)

    if p.grain > 0:
        h, w = styled.shape[:2]
        out += _paper_texture(h, w, p.grain)[..., None] * 0.8
    return np.clip(out, 0, 255).astype(np.uint8)


# ============================================================
# 主体蒙版（可选，模型缺失时返回 None，功能自动降级）
# ============================================================

def subject_mask(rgb: np.ndarray) -> Optional[np.ndarray]:
    try:
        from .ai_enhance import subject_mask as _mask
        return _mask(rgb)
    except Exception:
        return None
