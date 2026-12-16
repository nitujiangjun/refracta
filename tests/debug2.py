"""彻底 debug orientation + numpy ↔ PIL 维度"""
from pathlib import Path
import rawpy
import numpy as np
from PIL import Image

p = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009\DSC_2213.NEF")

with rawpy.imread(str(p)) as raw:
    rgb = raw.postprocess(use_camera_wb=True, no_auto_bright=False)

print(f"rawpy raw numpy shape: {rgb.shape}  # (H, W, 3)")
print(f"  也就是 H={rgb.shape[0]}, W={rgb.shape[1]}")

# 转 PIL
img = Image.fromarray(rgb)
print(f"Image.fromarray(rgb).size: {img.size}  # (W, H)")

# orientation=8 → 顺时针 90°
rotated = np.rot90(rgb, k=-1)
print(f"rot90(k=-1) numpy shape: {rotated.shape}  # (H, W, 3)")
print(f"  也就是 H={rotated.shape[0]}, W={rotated.shape[1]}")

img_rotated = Image.fromarray(rotated)
print(f"Image.fromarray(rotated).size: {img_rotated.size}  # (W, H)")

print()
print(f"旋转前方向: {'横' if img.size[0] > img.size[1] else '竖'}  (W={img.size[0]} > H={img.size[1]})")
print(f"旋转后方向: {'横' if img_rotated.size[0] > img_rotated.size[1] else '竖'}  (W={img_rotated.size[0]} > H={img_rotated.size[1]})")

# 也试试 orientation=6
rot6 = np.rot90(rgb, k=1)
print()
print(f"rot90(k=1) numpy shape: {rot6.shape}")
print(f"Image.fromarray(rot6).size: {Image.fromarray(rot6).size}")
