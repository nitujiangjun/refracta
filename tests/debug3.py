"""确认横拍和竖拍的 rawpy 原生 shape"""
from pathlib import Path
import rawpy
from PIL import Image

folder = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009")

for fname in ["DSC_2210.NEF", "DSC_2213.NEF"]:
    p = folder / fname
    with rawpy.imread(str(p)) as raw:
        rgb = raw.postprocess(use_camera_wb=True, no_auto_bright=False)
    img = Image.fromarray(rgb)
    print(f"{fname}:")
    print(f"  rawpy numpy shape: {rgb.shape}  (H,W)")
    print(f"  PIL Image.size: {img.size}  (W,H)")
    print(f"  方向(rawpy直接): {'竖' if img.size[0] < img.size[1] else '横'}")

    # 再看 EXIF orientation
    try:
        img2 = Image.open(p)
        ex = img2.getexif()
        ori = ex.get(274, 1)
        print(f"  EXIF orientation: {ori}")
    except Exception:
        pass
    print()
