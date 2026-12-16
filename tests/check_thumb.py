"""验证 NEF 内嵌 JPEG 预览：尺寸、方向、耗时"""
import io
import time
from pathlib import Path

import rawpy
from PIL import Image, ImageOps

folder = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009")
files = ["DSC_2210.NEF", "DSC_2213.NEF"]

for name in files:
    p = folder / name
    t0 = time.time()
    with rawpy.imread(str(p)) as raw:
        thumb = raw.extract_thumb()
        fmt = "JPEG" if thumb.format == rawpy.ThumbFormat.JPEG else "BITMAP"
        print(f"{name}")
        print(f"  thumb format: {fmt}, bytes: {len(thumb.data) if fmt == 'JPEG' else thumb.data.nbytes}")

        if fmt == "JPEG":
            img = Image.open(io.BytesIO(thumb.data))
            print(f"  原始尺寸: {img.size}")
            img = ImageOps.exif_transpose(img)
            print(f"  方向纠正后: {img.size}")

            # 缩略图
            thumb_img = img.copy()
            thumb_img.thumbnail((320, 320))
            print(f"  缩略图: {thumb_img.size}")
    print(f"  耗时: {(time.time()-t0)*1000:.0f}ms")
    print()
