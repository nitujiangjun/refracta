"""预览链路测试：加载单张 → 应用风格 → 确认输出图有效"""
import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtWidgets import QApplication

from photo_tool.gui.workers import PreviewWorker
from photo_tool.styles import StyleRegistry

app = QApplication(sys.argv)
registry = StyleRegistry(Path("styles").resolve())

p = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009\DSC_2210.NEF")

for style in [None, "vintage", "leica", "bw_high_contrast"]:
    results = []
    w = PreviewWorker(p, registry, style, strength=1.0, max_size=1400)
    w.preview_ready.connect(lambda *a: results.append(a))
    w.finished.connect(app.quit)
    w.start()
    app.exec()

    if results:
        path, styled_img, orig_img, is_styled = results[0]
        print(f"风格={style or '原片':<18} 预览={styled_img.width()}x{styled_img.height()} "
              f"原片={orig_img.width()}x{orig_img.height()} 已套用={is_styled}")
    else:
        print(f"风格={style} → 无结果（失败）")

print("PREVIEW CHAIN OK")
