"""验证竖构图修复"""
from pathlib import Path
from photo_tool.decoder import decode_raw
from photo_tool.enhancer import enhance_pipeline
from photo_tool.styles import StyleRegistry
from PIL import Image

# 测试竖构图 DSC_2213
p = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009\DSC_2213.NEF")
photo = decode_raw(p)
print("=== 竖构图 DSC_2213.NEF ===")
print(f"解码后尺寸: {photo.width} x {photo.height}")
ori = photo.exif.get("orientation")
print(f"Orientation EXIF: {ori}")
print(f"宽 >= 高 (横图判断): {photo.width >= photo.height}")

img = Image.fromarray(photo.rgb)
print(f"PIL img.size: {img.size}")

enhanced = enhance_pipeline(img)
print(f"裁切后尺寸: {enhanced.size}")

registry = StyleRegistry(Path("styles"))
styled = registry.apply(enhanced, "leica")
print(f"风格化后尺寸: {styled.size}")
styled.save("tests/portrait_leica.jpg", quality=95)
print("已保存 tests/portrait_leica.jpg")

is_portrait = styled.size[1] > styled.size[0]
print(f"方向保持: {'OK ✓ 竖的' if is_portrait else 'FAIL ✗ 还是横的'}")

# 横构图 DSC_2210 对比
print()
print("=== 对比横构图 DSC_2210.NEF ===")
p2 = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009\DSC_2210.NEF")
photo2 = decode_raw(p2)
print(f"解码后尺寸: {photo2.width} x {photo2.height}")
img2 = Image.fromarray(photo2.rgb)
enhanced2 = enhance_pipeline(img2)
print(f"裁切后尺寸: {enhanced2.size}")
styled2 = registry.apply(enhanced2, "leica")
styled2.save("tests/landscape_leica.jpg", quality=95)
print(f"方向: {'横的 ✓' if styled2.size[0] > styled2.size[1] else '竖的 (不对)'}")
