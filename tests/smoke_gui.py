"""GUI 冒烟测试：offscreen 模式下构造主窗口，验证无异常"""
import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtWidgets import QApplication

from photo_tool.gui.main_window import MainWindow

styles_dir = Path("styles").resolve()
app = QApplication(sys.argv)
win = MainWindow(styles_dir)
print("主窗口构造成功")
print(f"  风格下拉项数: {win.style_combo.count()}")
print(f"  风格列表: {[win.style_combo.itemText(i) for i in range(min(5, win.style_combo.count()))]} ...")
win.show()
print("show() 成功")

# 模拟加载文件夹（只取少量文件，避免慢）
from photo_tool.decoder import SUPPORTED_EXT
folder = Path(r"c:\Users\wangz\Pictures\Nikon Transfer 2\009")
files = sorted(p for p in folder.glob("*.NEF"))[:3]
print(f"测试文件数: {len(files)}")

# 直接构造扫描线程验证信号链路（必须让事件循环运行，否则 QueuedConnection 不投递）
from photo_tool.gui.workers import ScanWorker
worker = ScanWorker(files)
results = []
worker.thumbnail_ready.connect(lambda *a: results.append(a))
worker.finished_all.connect(lambda n: app.quit())
worker.start()
app.exec()

print(f"扫描线程完成，收到 {len(results)} 条结果")
for r in results:
    idx, path, qimg, score, blurry, issues, meta = r
    print(f"  {Path(path).name}: score={score:.0f} blurry={blurry} size={qimg.width()}x{qimg.height()}")
    print(f"    issues={issues}")
    print(f"    meta={meta}")

app.quit()
print("SMOKE TEST PASSED")
