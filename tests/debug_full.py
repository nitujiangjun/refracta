"""Debug full pipeline on real portrait NEF"""
from pathlib import Path
from photo_tool.decoder import decode_raw
from photo_tool.enhancer import enhance_pipeline, auto_crop, auto_white_balance, auto_exposure
from PIL import Image

p = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009\DSC_2213.NEF")
photo = decode_raw(p)
print(f"1. decode_raw: width={photo.width}, height={photo.height}")
print(f"   rgb.shape: {photo.rgb.shape}  (numpy H,W)")

img = Image.fromarray(photo.rgb)
print(f"2. Image.fromarray: size={img.size}  (PIL W,H)")
w, h = img.size
print(f"   方向: {'竖' if w < h else '横'}")

# 单步测试 crop
cropped = auto_crop(img)
print(f"3. auto_crop only: size={cropped.size}")

# 完整管线
enhanced = enhance_pipeline(img)
print(f"4. enhance_pipeline full: size={enhanced.size}")

# 看 enhance_pipeline 内部
img2 = Image.fromarray(photo.rgb)
img2 = auto_white_balance(img2)
print(f"5. after wb: {img2.size}")
img2 = auto_exposure(img2)
print(f"   after exposure: {img2.size}")
