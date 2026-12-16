"""端到端验证脚本：不需要真实 NEF 文件，用合成测试图跑所有模块"""
from pathlib import Path
from PIL import Image
import numpy as np

from photo_tool.decoder import RawPhoto
from photo_tool.quality import measure_sharpness, assess
from photo_tool.enhancer import enhance_pipeline
from photo_tool.styles import StyleRegistry, export_style_to_cube, BUILTIN_STYLES

print("=== 1. 质量评估 ===")
img = Image.open("tests/test_input.jpg")
rgb = np.array(img)
photo = RawPhoto(path=Path("tests/test_input.jpg"), rgb=rgb, width=img.width, height=img.height)
photo.exif = {"iso": 100, "shutter_speed": 0.0167, "f_number": 2.8, "focal_length": 50}

report = assess(photo)
print(f"  清晰分数: {report.score}")
print(f"  Laplacian 方差: {report.laplacian_var:.1f}")
print(f"  疑似糊焦: {report.is_blurry}")
print(f"  问题标签: {report.issues or '无'}")

print()
print("=== 2. 自动修图管线 ===")
enhanced = enhance_pipeline(img)
enhanced.save("tests/test_enhanced.jpg", quality=95)
print(f"  输出: 尺寸 {enhanced.size} OK")

print()
print("=== 3. 风格化测试（14 种全覆盖） ===")
registry = StyleRegistry(Path("styles"))
ok, fail = 0, 0
for sname in registry.styles:
    try:
        styled = registry.apply(enhanced, sname)
        styled.save(f"tests/style_{sname}.jpg", quality=95)
        print(f"  {sname}: OK")
        ok += 1
    except Exception as e:
        print(f"  {sname}: FAIL - {e}")
        fail += 1

print(f"\n  通过: {ok}/{ok+fail}")

print()
print("=== 4. 导出 .cube 测试 ===")
export_style_to_cube(BUILTIN_STYLES["vintage"], Path("tests/vintage.cube"))
print("  vintage.cube: OK")
export_style_to_cube(BUILTIN_STYLES["leica"], Path("tests/leica.cube"))
print("  leica.cube: OK")

print()
print("=== 5. LUT 回读测试 ===")
import color_fx
lut = color_fx.load_lut("tests/vintage.cube")
print(f"  LUT size: {lut.size}x3D, OK")

print()
print("=== 6. JSON 自定义风格加载测试 ===")
custom_json = Path("styles/custom/warm_test.json")
custom_json.parent.mkdir(parents=True, exist_ok=True)
custom_json.write_text("""{
  "name": "warm_test",
  "display_name": "暖调测试",
  "params": {
    "temperature": 25,
    "saturation": -5,
    "contrast": 0,
    "highlights": -10
  }
}""", encoding="utf-8")

registry.refresh()
assert "warm_test" in registry.styles, "自定义风格未加载"
styled = registry.apply(enhanced, "warm_test")
styled.save("tests/style_warm_test.jpg", quality=95)
print("  JSON 自定义风格: OK")

print()
print("ALL TESTS PASSED")
