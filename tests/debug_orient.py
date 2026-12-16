"""Debug orientation rotation"""
from pathlib import Path
from photo_tool.decoder import decode_raw, _apply_exif_orientation
import numpy as np
import rawpy

p = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009\DSC_2213.NEF")

# 手动完整解码流程
with rawpy.imread(str(p)) as raw:
    rgb = raw.postprocess(use_camera_wb=True, no_auto_bright=False)
    print(f"rawpy postprocess 后 shape: {rgb.shape}")  # (3728, 5600, 3) - numpy HW 顺序
    print(f"EXIF orientation: 8")

# orientation 8 = 顺时针 90°
rotated = np.rot90(rgb, k=-1)  # k=-1 顺时针
print(f"rot90(k=-1) 后 shape: {rotated.shape}")  # 应该是 (5600, 3728, 3)

# orientation 6 = 逆时针 90°
rotated2 = np.rot90(rgb, k=1)
print(f"rot90(k=1) 后 shape: {rotated2.shape}")

# 再确认 decoder 内部流程
photo = decode_raw(p)
print()
print(f"decode_raw 返回: {photo.width}x{photo.height}, orientation={photo.exif.get('orientation')}")
print(f"rgb shape: {photo.rgb.shape}")
