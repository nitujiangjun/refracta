"""Test auto_crop direction fix"""
from photo_tool.enhancer import auto_crop
from PIL import Image
import numpy as np

# 模拟竖图 3728x5600 (W,H)
arr = np.random.randint(0, 255, (5600, 3728, 3), dtype=np.uint8)
img = Image.fromarray(arr)
print(f"输入 size: {img.size}  (W,H)")
print(f"  is_landscape (w>=h): {img.size[0] >= img.size[1]}")

cropped = auto_crop(img)
print(f"裁切后 size: {cropped.size}")
w, h = cropped.size
direction = "横" if w >= h else "竖"
print(f"  方向: {direction}")
print(f"  比例 w/h: {round(w/h, 3)} (竖图目标 3:4=0.75)")

# 模拟横图 5600x3728
arr2 = np.random.randint(0, 255, (3728, 5600, 3), dtype=np.uint8)
img2 = Image.fromarray(arr2)
cropped2 = auto_crop(img2)
print()
print(f"横图输入: {img2.size}")
print(f"裁切后: {cropped2.size}")
print(f"  比例 w/h: {round(cropped2.size[0]/cropped2.size[1], 3)} (横图目标 4:3=1.333)")
