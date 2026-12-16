"""验证新分数区间的分布是否合理"""
from photo_tool.quality import _score_from_laplacian

print("=== 内嵌 JPEG 预览尺度（GUI 用） ===")
print(f"{'Laplacian':>10} {'分数':>6}   说明")
jpeg_samples = [
    (221, "极糊（DSC_2220）"),
    (445, "偏软（DSC_2212）"),
    (1467, "中等（DSC_2230）"),
    (3549, "清晰（DSC_2211）"),
    (7106, "很清晰（DSC_2221）"),
    (16278, "极清晰（DSC_2210）"),
]
for v, note in jpeg_samples:
    print(f"{v:>10} {_score_from_laplacian(v, 'jpeg_preview'):>6.0f}   {note}")

print()
print("=== 全解码尺度（CLI 用） ===")
print(f"{'Laplacian':>10} {'分数':>6}   说明")
raw_samples = [
    (86, "糊"),
    (223, "偏软"),
    (380, "中等"),
    (3162, "很清晰"),
    (4848, "极清晰"),
]
for v, note in raw_samples:
    print(f"{v:>10} {_score_from_laplacian(v, 'raw'):>6.0f}   {note}")
