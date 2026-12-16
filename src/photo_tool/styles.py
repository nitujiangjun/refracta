"""风格系统：14 种内置预设 + .cube LUT 导入/导出 + JSON 自定义

架构：三层 StyleRegistry → builtin / imported / custom
每种风格可以是：
  - 摄影参数字典（temperature / contrast / saturation / HSL hue shift / curve）
  - .cube LUT 文件（3D 查找表）
  - 自定义变换函数（高级场景）
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageEnhance

try:
    import color_fx
    HAS_COLOR_FX = True
except ImportError:
    HAS_COLOR_FX = False


# ============================================================
# 数据模型
# ============================================================

@dataclass
class StyleParams:
    """摄影参数式风格定义（与 Lightroom 参数对齐）

    所有参数均为"偏移量"，在原图基础上叠加。
    """
    name: str                                    # 风格代号（CLI 调用用）
    display_name: str                            # 中文显示名
    # 基础参数
    temperature: float = 0.0                     # 色温偏移（K，正负向暖/冷）
    tint: float = 0.0                            # 色调偏移
    exposure: float = 0.0                        # 曝光偏移（-1 到 1）
    contrast: float = 0.0                        # 对比度偏移
    saturation: float = 0.0                      # 饱和度偏移（百分比）
    highlights: float = 0.0                      # 高光
    shadows: float = 0.0                         # 阴影
    # HSL 色相微调
    hsl_red_hue: float = 0.0
    hsl_red_sat: float = 0.0
    hsl_green_hue: float = 0.0
    hsl_green_sat: float = 0.0
    hsl_blue_hue: float = 0.0
    hsl_blue_sat: float = 0.0
    curve: Optional[list[float]] = None          # 色调曲线 7 点采样 [0.0, 0.17, 0.33, 0.5, 0.67, 0.83, 1.0]
    # 可选：附加效果
    grayscale: bool = False                      # 黑白
    vignette_strength: float = 0.0               # 暗角强度 0-1
    fade: float = 0.0                            # 褪色效果 0-1

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


@dataclass
class Style:
    """统一风格容器"""
    name: str
    display_name: str
    kind: str = "builtin"                        # builtin / cube / custom
    params: Optional[StyleParams] = None
    cube_path: Optional[Path] = None
    transform_fn: Optional[Callable[[Image.Image], Image.Image]] = None
    source_file: Optional[Path] = None
    film_params: Optional[object] = None      # film.FilmParams（kind="film"）

    @property
    def is_callable(self) -> bool:
        return self.transform_fn is not None

    @property
    def has_params(self) -> bool:
        return self.params is not None


# ============================================================
# 内置风格（14 种）
# ============================================================

BUILTIN_STYLES: dict[str, StyleParams] = {}


def _register_builtin(name: str, display: str, **kwargs) -> StyleParams:
    sp = StyleParams(name=name, display_name=display, **kwargs)
    BUILTIN_STYLES[name] = sp
    return sp


# --- 摄影效果类（4 种） ---

_register_builtin(
    "vintage", "复古胶片 (Kodak Portra 400)",
    temperature=15, saturation=-5, contrast=5,
    highlights=-15, shadows=10, fade=0.2, curve=[0.0, 0.15, 0.32, 0.5, 0.68, 0.85, 1.0],
)

_register_builtin(
    "teal_orange", "暗调电影感 (Teal & Orange)",
    temperature=-5, contrast=15, saturation=-10,
    highlights=-25, shadows=-15,
    hsl_red_sat=15, hsl_red_hue=3,        # 橙偏移（高光区）
    hsl_green_hue=-8,                      # 阴影青化
    curve=[0.0, 0.12, 0.28, 0.5, 0.7, 0.88, 1.0],
)

_register_builtin(
    "japanese_clean", "日系清新",
    temperature=12, saturation=-12, contrast=-8,
    highlights=20, shadows=15,
    curve=[0.0, 0.16, 0.33, 0.5, 0.67, 0.83, 1.0],
    fade=0.15,
)

_register_builtin(
    "bw_high_contrast", "高对比黑白",
    contrast=25, saturation=-100,
    highlights=-10, shadows=-10,
    curve=[0.0, 0.10, 0.26, 0.5, 0.74, 0.90, 1.0],
    grayscale=True,
)

# --- 品牌影调类（10 种） ---

_register_builtin(
    "leica", "徕卡 Leica",
    temperature=20, saturation=8, contrast=10,
    highlights=-15, shadows=8,
    hsl_red_sat=10, hsl_blue_hue=-5,
    curve=[0.0, 0.15, 0.31, 0.5, 0.70, 0.87, 1.0],
)

_register_builtin(
    "hasselblad", "哈苏 Hasselblad",
    temperature=0, saturation=-2, contrast=0,
    highlights=5, shadows=5,
    curve=[0.0, 0.16, 0.33, 0.5, 0.67, 0.83, 1.0],
)

_register_builtin(
    "ricoh", "理光 Ricoh GR 正片",
    temperature=20, saturation=15, contrast=20,
    shadows=-15,
    curve=[0.0, 0.13, 0.29, 0.5, 0.71, 0.88, 1.0],
)

_register_builtin(
    "canon", "佳能 Canon",
    temperature=10, saturation=10, contrast=5,
    hsl_red_sat=8, hsl_green_sat=5, hsl_blue_sat=10,
    curve=[0.0, 0.15, 0.32, 0.5, 0.68, 0.85, 1.0],
)

_register_builtin(
    "fujifilm", "富士 Fujifilm Velvia",
    temperature=15, saturation=12, contrast=8,
    highlights=-10,
    hsl_red_sat=12, hsl_green_hue=-5, hsl_blue_sat=8,
    curve=[0.0, 0.14, 0.30, 0.5, 0.70, 0.87, 1.0],
)

_register_builtin(
    "panasonic", "松下 Panasonic GH",
    temperature=0, saturation=-5, contrast=-10,
    highlights=10, shadows=10,
    curve=[0.0, 0.17, 0.34, 0.5, 0.67, 0.83, 1.0],
)

_register_builtin(
    "sony", "索尼 Sony S-Cinetone",
    temperature=5, saturation=-3, contrast=-5,
    highlights=8, shadows=8,
    hsl_green_hue=3,
    curve=[0.0, 0.17, 0.34, 0.5, 0.67, 0.83, 1.0],
)

_register_builtin(
    "pentax", "宾得 Pentax",
    temperature=8, saturation=10, contrast=5,
    hsl_blue_sat=8, hsl_green_hue=-3,
    curve=[0.0, 0.15, 0.32, 0.5, 0.68, 0.85, 1.0],
)

_register_builtin(
    "sigma", "适马 Sigma Foveon",
    temperature=12, saturation=5, contrast=8,
    hsl_green_sat=5, hsl_red_sat=5,
    curve=[0.0, 0.15, 0.32, 0.5, 0.68, 0.85, 1.0],
)

_register_builtin(
    "arri", "ARRI 电影机 REVEAL",
    temperature=0, saturation=-5, contrast=-15,
    highlights=15, shadows=15,
    curve=[0.0, 0.18, 0.35, 0.5, 0.65, 0.82, 1.0],
)


# ============================================================
# 参数 → PIL 变换执行器
# ============================================================

def apply_style_params(img: Image.Image, params: StyleParams) -> Image.Image:
    """把 StyleParams 应用到 PIL Image

    执行顺序：色温 → 曝光 → 对比度 → 饱和度 → HSL → 曲线 → 黑白 → 暗角 → 褪色
    """
    arr = np.array(img, dtype=np.float32) / 255.0  # 0-1

    # 1. 色温（RGB 通道增益偏移）
    if params.temperature != 0:
        temp = params.temperature / 200.0  # 归一化
        arr[..., 0] *= (1 + temp)          # R
        arr[..., 2] *= (1 - temp)          # B

    # 2. 曝光（整体亮度）
    if params.exposure != 0:
        arr *= (2 ** params.exposure)

    # 3. 对比度（围绕 0.5 拉伸）
    if params.contrast != 0:
        c = 1 + params.contrast / 100.0
        arr = 0.5 + (arr - 0.5) * c

    # 4. HSL 色相微调（近似实现：对 R/G/B 通道做 hue 偏移）
    if any([params.hsl_red_hue, params.hsl_red_sat,
            params.hsl_green_hue, params.hsl_green_sat,
            params.hsl_blue_hue, params.hsl_blue_sat]):
        arr = _apply_hsl_shifts(arr, params)

    # 5. 色调曲线
    if params.curve:
        arr = _apply_curve(arr, params.curve)

    # 6. 裁剪到 0-1
    arr = np.clip(arr, 0, 1)

    # 转回 uint8 PIL
    arr_uint8 = (arr * 255).astype(np.uint8)
    result = Image.fromarray(arr_uint8)

    # 7. 饱和度（PIL 操作）
    if params.saturation != 0:
        result = ImageEnhance.Color(result).enhance(1 + params.saturation / 100.0)

    # 8. 高光/阴影（近似：对高光区/阴影区分别做 brightness 偏移）
    if params.highlights != 0 or params.shadows != 0:
        result = _apply_highlights_shadows(result, params.highlights, params.shadows)

    # 9. 黑白
    if params.grayscale:
        result = result.convert("L").convert("RGB")

    # 10. 暗角
    if params.vignette_strength > 0:
        result = _apply_vignette(result, params.vignette_strength)

    # 11. 褪色
    if params.fade > 0:
        result = _apply_fade(result, params.fade)

    return result


def _apply_curve(arr: np.ndarray, curve_7point: list[float]) -> np.ndarray:
    """7 点色调曲线插值"""
    x = np.linspace(0, 1, len(curve_7point))
    y = np.array(curve_7point)
    # 针对每个通道做插值
    for c in range(arr.shape[2]):
        arr[..., c] = np.interp(arr[..., c], x, y)
    return arr


def _apply_hsl_shifts(arr: np.ndarray, params: StyleParams) -> np.ndarray:
    """简化的 HSL 色相/饱和度偏移

    把 R/G/B 各通道对应像素做 hue 偏移。这里用近似方法：
    根据 hue 偏移量在相邻通道之间做线性混合。
    """
    # 把 RGB 转到 HSV
    hsv = _rgb_to_hsv(arr)

    # 红色区 hue 偏移
    if params.hsl_red_hue or params.hsl_red_sat:
        h_mask = (hsv[..., 0] < 0.1) | (hsv[..., 0] > 0.9)
        if params.hsl_red_hue:
            hsv[..., 0][h_mask] = (hsv[..., 0][h_mask] + params.hsl_red_hue / 360.0) % 1.0
        if params.hsl_red_sat:
            hsv[..., 1][h_mask] = np.clip(hsv[..., 1][h_mask] + params.hsl_red_sat / 100.0, 0, 1)

    # 绿色区
    if params.hsl_green_hue or params.hsl_green_sat:
        h_mask = (hsv[..., 0] > 0.22) & (hsv[..., 0] < 0.42)
        if params.hsl_green_hue:
            hsv[..., 0][h_mask] = (hsv[..., 0][h_mask] + params.hsl_green_hue / 360.0) % 1.0
        if params.hsl_green_sat:
            hsv[..., 1][h_mask] = np.clip(hsv[..., 1][h_mask] + params.hsl_green_sat / 100.0, 0, 1)

    # 蓝色区
    if params.hsl_blue_hue or params.hsl_blue_sat:
        h_mask = (hsv[..., 0] > 0.55) & (hsv[..., 0] < 0.72)
        if params.hsl_blue_hue:
            hsv[..., 0][h_mask] = (hsv[..., 0][h_mask] + params.hsl_blue_hue / 360.0) % 1.0
        if params.hsl_blue_sat:
            hsv[..., 1][h_mask] = np.clip(hsv[..., 1][h_mask] + params.hsl_blue_sat / 100.0, 0, 1)

    return _hsv_to_rgb(hsv)


def _rgb_to_hsv(rgb: np.ndarray) -> np.ndarray:
    """批量 RGB→HSV (H, S, V)，值范围 0-1"""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = mx - mn

    h = np.zeros_like(r)
    # Red channel max
    mask_r = (mx == r) & (diff != 0)
    h[mask_r] = ((g[mask_r] - b[mask_r]) / diff[mask_r]) % 6
    mask_g = (mx == g) & (diff != 0)
    h[mask_g] = (b[mask_g] - r[mask_g]) / diff[mask_g] + 2
    mask_b = (mx == b) & (diff != 0)
    h[mask_b] = (r[mask_b] - g[mask_b]) / diff[mask_b] + 4
    h /= 6.0

    s = np.where(mx != 0, diff / np.where(mx == 0, 1, mx), 0)
    v = mx

    return np.stack([h, s, v], axis=-1)


def _hsv_to_rgb(hsv: np.ndarray) -> np.ndarray:
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    i = np.floor(h * 6).astype(int)
    f = h * 6 - i
    p = v * (1 - s)
    q = v * (1 - f * s)
    t = v * (1 - (1 - f) * s)

    i = i % 6

    conditions = [i == 0, i == 1, i == 2, i == 3, i == 4, i == 5]
    r_list = [v, q, p, p, t, v]
    g_list = [t, v, v, q, p, p]
    b_list = [p, p, t, v, v, q]

    r = np.select(conditions, r_list, default=v)
    g = np.select(conditions, g_list, default=v)
    b = np.select(conditions, b_list, default=v)

    return np.stack([r, g, b], axis=-1)


def _apply_highlights_shadows(img: Image.Image, highlights: float, shadows: float) -> Image.Image:
    """高光/阴影调整（近似）

    高光：亮度 > 0.6 的像素，brightness 加偏移
    阴影：亮度 < 0.4 的像素，brightness 加偏移
    """
    arr = np.array(img, dtype=np.float32) / 255.0

    brightness = arr.mean(axis=2)

    if highlights != 0:
        mask = brightness > 0.6
        adjustment = highlights / 100.0 * (brightness[mask] - 0.6) / 0.4
        arr[mask] += adjustment[..., None]

    if shadows != 0:
        mask = brightness < 0.4
        adjustment = shadows / 100.0 * (0.4 - brightness[mask]) / 0.4
        arr[mask] += adjustment[..., None]

    arr = np.clip(arr, 0, 1)
    return Image.fromarray((arr * 255).astype(np.uint8))


def _apply_vignette(img: Image.Image, strength: float) -> Image.Image:
    """暗角效果（高斯蒙版）"""
    arr = np.array(img, dtype=np.float32) / 255.0
    h, w = arr.shape[:2]

    # 生成径向高斯蒙版
    y, x = np.mgrid[0:h, 0:w]
    cy, cx = h / 2, w / 2
    dist = np.sqrt((x - cx) ** 2 + (y - cy) ** 2)
    max_dist = np.sqrt(cx ** 2 + cy ** 2)
    dist_norm = dist / max_dist

    # 蒙版：中心=1，边缘=1-strength
    mask = 1 - strength * np.clip(dist_norm, 0, 1) ** 2
    arr = arr * mask[..., None]

    arr = np.clip(arr, 0, 1)
    return Image.fromarray((arr * 255).astype(np.uint8))


def _apply_fade(img: Image.Image, strength: float) -> Image.Image:
    """褪色效果：整体向灰场混合"""
    arr = np.array(img, dtype=np.float32) / 255.0
    midgray = 0.5
    arr = arr * (1 - strength) + midgray * strength
    return Image.fromarray((np.clip(arr, 0, 1) * 255).astype(np.uint8))


# ============================================================
# .cube LUT 支持
# ============================================================

def load_cube_lut(path: Path):
    """加载 .cube LUT 文件，返回 color-fx lut 对象"""
    if not HAS_COLOR_FX:
        raise RuntimeError("需要 color-fx 包来加载 .cube LUT")
    return color_fx.load_lut(str(path))


def apply_cube_lut(img: Image.Image, cube_path: Path, strength: float = 1.0) -> Image.Image:
    """把 .cube LUT 应用到图片

    使用 Pillow 13+ 内置的 Color3DLUT（如果可用），否则用 color-fx。
    """
    from PIL import ImageFilter

    lut_obj = load_cube_lut(cube_path)

    # color-fx 的 lut.table 是 N×N×N×3 的数组
    table = np.array(lut_obj.table, dtype=np.uint8) if lut_obj.table.dtype != np.uint8 else lut_obj.table

    # Pillow Color3DLUT 需要展平成 (N*N*N, 3)
    N = lut_obj.size
    flat = table.reshape(-1, 3)

    pil_lut = ImageFilter.Color3DLUT(size=N, table=flat.tolist(), channels=3)
    result = img.filter(pil_lut)

    # strength 混合（1.0 = 完全应用，0.5 = 半混合）
    if strength < 1.0:
        blend_factor = strength
        import numpy as np2
        base_arr = np2.array(img, dtype=np.float32)
        result_arr = np2.array(result, dtype=np.float32)
        mixed = base_arr * (1 - blend_factor) + result_arr * blend_factor
        result = Image.fromarray(mixed.astype(np.uint8))

    return result


def export_style_to_cube(style: StyleParams, output_path: Path, lut_size: int = 33) -> None:
    """把一个参数化风格导出为 .cube LUT

    方法：对全色域采样（生成 lut_size^3 个 RGB 点），应用 style 变换，
    生成的变换表即 LUT。
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # 生成全色域采样点
    step = 255.0 / (lut_size - 1)
    r_vals = np.arange(0, lut_size) * step
    g_vals = np.arange(0, lut_size) * step
    b_vals = np.arange(0, lut_size) * step

    rr, gg, bb = np.meshgrid(r_vals, g_vals, b_vals, indexing="ij")
    cube = np.stack([rr, gg, bb], axis=-1).astype(np.uint8)

    # 用 PIL Image 包装每个 slice 来应用变换（PIL 处理更可靠）
    # 但完整 cube 处理需要特殊方式。这里用简化：把 cube 当作一个特殊形状的图
    # 方法：把 3D cube 展平成 2D，应用，再 reshape 回来
    flat = cube.reshape(-1, 3)
    dummy = Image.fromarray(flat.reshape(1, -1, 3))
    result = apply_style_params(dummy, style)
    result_arr = np.array(result).reshape(-1, 3)

    # 生成 .cube 文件
    lines = [
        f"TITLE \"{style.display_name}\"",
        f"LUT_3D_SIZE {lut_size}",
        "DATA_RANGE_MIN 0.000000",
        "DATA_RANGE_MAX 1.000000",
    ]
    for row in result_arr:
        lines.append(f"{row[0]/255.0:.6f} {row[1]/255.0:.6f} {row[2]/255.0:.6f}")

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ============================================================
# StyleRegistry — 统一发现和查询
# ============================================================

class StyleRegistry:
    """风格注册表 + 自动发现 builtin / imported / custom 目录"""

    def __init__(self, styles_root: Path):
        self.styles_root = Path(styles_root)
        self.styles: dict[str, Style] = {}
        self._discover_film()
        self._discover_builtin()
        self._discover_imported()
        self._discover_custom()

    def _discover_film(self):
        """注册胶片渲染预设（线性空间 H&D 曲线 + 染料矩阵）"""
        from .film import FILM_STOCKS

        for name, fp in FILM_STOCKS.items():
            self.styles[name] = Style(
                name=name,
                display_name=fp.display_name,
                kind="film",
                film_params=fp,
            )

    def _discover_builtin(self):
        """注册内置 14 种风格"""
        for name, params in BUILTIN_STYLES.items():
            self.styles[name] = Style(
                name=name,
                display_name=params.display_name,
                kind="builtin",
                params=params,
            )

    def _discover_imported(self):
        """扫描 imported/ 目录下的 .cube 文件"""
        import_dir = self.styles_root / "imported"
        if not import_dir.exists():
            return
        for cube_file in import_dir.glob("*.cube"):
            alias = cube_file.stem
            self.styles[alias] = Style(
                name=alias,
                display_name=f"导入: {cube_file.stem}",
                kind="cube",
                cube_path=cube_file,
                source_file=cube_file,
            )

    def _discover_custom(self):
        """扫描 custom/ 目录下的 .json 文件"""
        custom_dir = self.styles_root / "custom"
        if not custom_dir.exists():
            return
        for json_file in custom_dir.glob("*.json"):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                params = StyleParams(
                    name=data.get("name", json_file.stem),
                    display_name=data.get("display_name", json_file.stem),
                    **{k: v for k, v in data.get("params", {}).items()
                       if k in StyleParams.__dataclass_fields__},
                    curve=data.get("curve"),
                )
                alias = params.name
                self.styles[alias] = Style(
                    name=alias,
                    display_name=params.display_name,
                    kind="custom",
                    params=params,
                    source_file=json_file,
                )
            except Exception as e:
                print(f"[StyleRegistry] 跳过无效风格文件 {json_file}: {e}")

    def refresh(self):
        """重新扫描目录（新增 .cube/.json 后调用）"""
        self.styles.clear()
        self._discover_builtin()
        self._discover_imported()
        self._discover_custom()

    def list(self, kinds: Optional[tuple] = None) -> list[Style]:
        """列出可用风格；kinds 可过滤类型（如 ("film",)）"""
        items = list(self.styles.values())
        if kinds:
            items = [s for s in items if s.kind in kinds]
        return sorted(items, key=lambda s: s.display_name)

    def get(self, name: str) -> Optional[Style]:
        return self.styles.get(name)

    def apply(self, img: Image.Image, style_name: str, strength: float = 1.0) -> Image.Image:
        """对图片应用指定风格"""
        style = self.get(style_name)
        if not style:
            raise KeyError(f"未找到风格: {style_name}。可用: {', '.join(self.styles.keys())}")

        if style.kind == "cube":
            return apply_cube_lut(img, style.cube_path, strength=strength)

        if style.kind == "film" and style.film_params is not None:
            from .film import apply_film
            return apply_film(img, style.film_params, strength=strength)

        if style.kind in ("builtin", "custom") and style.has_params:
            # strength 可以整体影响偏移量
            if strength < 1.0:
                modified_params = _scale_params(style.params, strength)
                return apply_style_params(img, modified_params)
            return apply_style_params(img, style.params)

        raise ValueError(f"风格 {style.name} 缺少执行方式")


def _scale_params(params: StyleParams, strength: float) -> StyleParams:
    """按 strength 缩放所有偏移参数"""
    d = params.to_dict()
    for k in ("temperature", "contrast", "saturation", "highlights", "shadows",
              "hsl_red_sat", "hsl_red_hue", "hsl_green_hue", "hsl_green_sat",
              "hsl_blue_hue", "hsl_blue_sat", "exposure"):
        d[k] = d[k] * strength
    return StyleParams(**d)
