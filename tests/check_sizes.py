"""Verify output sizes of mixed landscape/portrait batch"""
from pathlib import Path
from PIL import Image

out_dir = Path(r"tests\final\_enhanced")
print("前 12 张输出尺寸检查:")
for f in sorted(out_dir.glob("*.jpg"))[:12]:
    img = Image.open(f)
    w, h = img.size
    direction = "竖" if w < h else "横"
    ratio = round(w / h, 3)
    print(f"  {f.name}: {w}x{h} [{direction}] ratio={ratio}")
