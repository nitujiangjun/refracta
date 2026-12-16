"""GUI 启动入口：python -m photo_tool.gui"""
from __future__ import annotations

import sys
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from .main_window import MainWindow

DEFAULT_STYLES_DIR = Path(__file__).resolve().parent.parent.parent.parent / "styles"


def main():
    # 扫描使用多进程，Windows 下必须调用（打包成 exe 时同样需要）
    import multiprocessing

    multiprocessing.freeze_support()

    app = QApplication(sys.argv)
    app.setApplicationName("Z30 照片挑选与修图")

    window = MainWindow(DEFAULT_STYLES_DIR)
    window.show()

    # 支持命令行传目录：python -m photo_tool.gui <folder>
    if len(sys.argv) > 1:
        target = Path(sys.argv[1])
        if target.is_dir():
            window.load_folder(target)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
