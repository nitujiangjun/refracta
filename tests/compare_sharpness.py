"""对比：内嵌 JPEG 预览 vs 全解码，在同一批模板上的 Laplacian 分数差异

目的：确认内嵌 JPEG 能否用于质量筛选（相机内锐化会不会让糊片也显得清晰）
"""
from pathlib import Path

import numpy as np
import rawpy
from PIL import Image, ImageOps

from photo_tool.quality import measure_sharpness

folder = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009")
# 已知：全解码下 2212=82, 2220=52(糊), 2210=100
samples = ["DSC_2210.NEF", "DSC_2212.NEF", "DSC_2220.NEF", "DSC_2221.NEF", "DSC_2230.NEF"]


def embedded_rgb(path, max_size=None):
    with rawpy.imread(str(path)) as raw:
        thumb = raw.extract_thumb()
        img = Image.open(__import__("io").BytesIO(thumb.data))
        img = ImageOps.exif_transpose(img).convert("RGB")
    if max_size:
        img.thumbnail((max_size, max_size), Image.LANCZOS)
    return np.array(img)


def full_rgb(path):
    with rawpy.imread(str(path)) as raw:
        return raw.postprocess(use_camera_wb=True, no_auto_bright=False)


print(f"{'文件':<14} {'内嵌JPEG(全尺寸)':>16} {'内嵌JPEG(1600)':>15} {'全解码':>10}")
print("-" * 62)
for name in samples:
    p = folder / name
    e_full = measure_sharpness(embedded_rgb(p, None))
    e_1600 = measure_sharpness(embedded_rgb(p, 1600))
    f_full = measure_sharpness(full_rgb(p))
    print(f"{name:<14} {e_full:>16.0f} {e_1600:>15.0f} {f_full:>10.0f}")

print()
print("结论判断：若内嵌 JPEG 的分数全挤在高位且区分度差，则需要改用全解码或补偿策略")
