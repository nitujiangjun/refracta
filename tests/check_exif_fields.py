"""检查 rawpy raw.other 可用的 EXIF 字段名"""
from pathlib import Path
import rawpy

p = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009\DSC_2210.NEF")
with rawpy.imread(str(p)) as raw:
    other = raw.other
    print("raw.other 属性列表:")
    for attr in dir(other):
        if attr.startswith("_"):
            continue
        try:
            val = getattr(other, attr)
            if val is not None:
                print(f"  {attr} = {val!r}")
        except Exception as e:
            print(f"  {attr} <error: {e}>")
