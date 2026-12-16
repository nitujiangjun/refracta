"""自动冲印：分析 → SpektraLab CLI 冲印 → 导出（可叠加非胶片滤镜）"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Optional

from PIL import Image
from PyQt6.QtCore import QSize, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .. import spektra
from ..auto import FILM_BY_SCENE, SceneAnalysis, analyze, build_patch
from ..decoder import RAW_EXT
from ..styles import StyleRegistry
from .workers import fast_decode


# 兜底导出预设（读不到用户预设时使用）
FALLBACK_RECIPES = [
    "JPEG — Display P3",
    "TIFF 16-bit — ProPhoto",
    "PNG 8-bit — sRGB",
]


def load_recipes() -> list[str]:
    """读取 SpektraLab 的导出预设名（直接读 AppData，无需启动引擎）

    注意：CLI 的 --recipe 按预设显示名匹配，不是 id。
    """
    appdata = os.environ.get("APPDATA")
    if appdata:
        p = Path(appdata) / "app.spektralab.desktop" / "Export" / "recipes.json"
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            names = [r.get("name") or r.get("id") for r in data if r.get("id")]
            names = [n for n in names if n]
            if names:
                return names
        except Exception:
            pass
    return FALLBACK_RECIPES


class AnalyzeWorker(QThread):
    """逐张分析场景与曝光（缩略图，快）"""

    one_ready = pyqtSignal(int, object)   # index, SceneAnalysis
    finished_all = pyqtSignal(int)

    def __init__(self, paths: list[Path]):
        super().__init__()
        self.paths = paths
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        for i, path in enumerate(self.paths):
            if self._stop:
                break
            rgb = fast_decode(path, max_size=800)
            if rgb is None:
                continue
            try:
                self.one_ready.emit(i, analyze(rgb))
            except Exception:
                continue
        self.finished_all.emit(len(self.paths))


class DevelopWorker(QThread):
    """调用 SpektraLab CLI：edit → process → preview → export"""

    progress = pyqtSignal(int, int, str)          # done, total, filename
    item_done = pyqtSignal(str, bool, str)        # path, ok, message
    finished_all = pyqtSignal(int, int, str)      # done, failed, out_dir

    def __init__(self, jobs: list[tuple[Path, dict]], registry: StyleRegistry,
                 filter_name: Optional[str], filter_strength: float,
                 out_dir: Path, recipe: Optional[str], do_export: bool):
        super().__init__()
        self.jobs = jobs
        self.registry = registry
        self.filter_name = filter_name
        self.filter_strength = filter_strength
        self.out_dir = out_dir
        self.recipe = recipe
        self.do_export = do_export
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        total = len(self.jobs)
        done = 0
        failed = 0

        for i, (path, patch) in enumerate(self.jobs):
            if self._stop:
                break
            try:
                spektra.edit(path, patch)
                spektra.process(path)

                if self.do_export:
                    self.out_dir.mkdir(parents=True, exist_ok=True)
                    resp = spektra.export(path, self.recipe, self.out_dir)
                    out_file = self._locate_output(path, resp)
                    if out_file is not None and self.filter_name:
                        self._apply_filter(out_file)
                else:
                    with tempfile.TemporaryDirectory() as td:
                        tmp = Path(td) / f"{path.stem}_preview.jpg"
                        spektra.preview(path, tmp, 1400)
                        if self.filter_name:
                            self._apply_filter(tmp)

                done += 1
                self.item_done.emit(str(path), True, "")
            except Exception as e:
                failed += 1
                self.item_done.emit(str(path), False, str(e))
            self.progress.emit(i + 1, total, path.name)

        self.finished_all.emit(done, failed, str(self.out_dir))

    def _locate_output(self, source: Path, resp: dict) -> Optional[Path]:
        outcome = resp.get("outcome")
        if isinstance(outcome, dict):
            val = outcome.get("path")
            if isinstance(val, str) and Path(val).exists():
                return Path(val)
        files = resp.get("files")
        if isinstance(files, list) and files:
            first = Path(str(files[0]))
            if first.exists():
                return first
        for key in ("output", "path", "file"):
            val = resp.get(key)
            if isinstance(val, str) and Path(val).exists():
                return Path(val)
        matches = sorted(self.out_dir.glob(f"{source.stem}*"),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        return matches[0] if matches else None

    def _apply_filter(self, img_path: Path):
        """在冲印结果上叠加非胶片滤镜（青橙等）"""
        try:
            with Image.open(img_path) as im:
                img = im.convert("RGB")
                img = self.registry.apply(img, self.filter_name,
                                          strength=self.filter_strength)
                img.save(img_path, "JPEG", quality=95, subsampling=0)
        except Exception:
            pass


class PreviewJobWorker(QThread):
    """生成单张冲印预览（写参数 → process → preview → 可选滤镜）"""

    ready = pyqtSignal(int, str, bool, str)   # index, image path, ok, message

    def __init__(self, index: int, path: Path, patch: dict,
                 registry: StyleRegistry, filter_name: Optional[str],
                 out_dir: Path):
        super().__init__()
        self.index = index
        self.path = path
        self.patch = patch
        self.registry = registry
        self.filter_name = filter_name
        self.out_dir = out_dir
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            spektra.edit(self.path, self.patch)
            spektra.process(self.path)
            if self._stop:
                return
            out = self.out_dir / f"preview_{self.index}.jpg"
            spektra.preview(self.path, out, 1000)
            if self.filter_name and not self._stop:
                with Image.open(out) as im:
                    img = self.registry.apply(im.convert("RGB"), self.filter_name,
                                              strength=1.0)
                    img.save(out, "JPEG", quality=92, subsampling=0)
            self.ready.emit(self.index, str(out), True, "")
        except Exception as e:
            self.ready.emit(self.index, "", False, str(e))


class DevelopDialog(QDialog):
    """自动冲印面板"""

    def __init__(self, parent, paths: list[Path], registry: StyleRegistry):
        super().__init__(parent)
        self.setWindowTitle("SpektraLab 自动冲印")
        self.resize(1120, 780)

        self.paths = paths
        self.registry = registry
        self.analyses: dict[int, SceneAnalysis] = {}
        self.analyze_worker: Optional[AnalyzeWorker] = None
        self.develop_worker: Optional[DevelopWorker] = None
        self.preview_worker: Optional[PreviewJobWorker] = None
        self._preview_cache: dict[tuple[int, str, str], Path] = {}
        self._preview_dir = Path(tempfile.mkdtemp(prefix="spk_prev_"))
        self._pending_preview: Optional[int] = None
        self._preview_key: Optional[tuple] = None

        self._build_ui()
        self._start_analyze()

    # ---------------- UI ----------------

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        title = QLabel(f"自动冲印 {len(self.paths)} 张")
        title.setObjectName("PreviewTitle")
        root.addWidget(title)

        hint = QLabel("先用缩略图分析曝光与白平衡，再交给 SpektraLab 冲印："
                      "自动选胶片 → 冲印 → 导出到照片旁的 SpektraLab 目录")
        hint.setObjectName("MetaText")
        hint.setWordWrap(True)
        root.addWidget(hint)

        # 选项行
        opt = QHBoxLayout()
        opt.setSpacing(10)

        opt.addWidget(QLabel("胶片"))
        self.film_combo = QComboBox()
        self.film_combo.addItem("自动（按场景推荐）", None)
        for name, (film, paper, label) in FILM_BY_SCENE.items():
            self.film_combo.addItem(f"{label} · {film}", (film, paper))
        self.film_combo.currentIndexChanged.connect(self._on_params_changed)
        opt.addWidget(self.film_combo, 1)

        opt.addWidget(QLabel("叠加滤镜"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItem("不叠加（纯胶片）", None)
        for s in self.registry.list(kinds=("film",)):
            self.filter_combo.addItem(s.display_name, s.name)
        self.filter_combo.currentIndexChanged.connect(self._on_params_changed)
        opt.addWidget(self.filter_combo, 1)
        root.addLayout(opt)

        # 表格
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["照片", "场景", "胶片", "曝光补偿", "色温"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, 5):
            self.table.horizontalHeader().setSectionResizeMode(
                c, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setStyleSheet(
            "QTableWidget { background:#1b1814; border:1px solid #3b3327;"
            " border-radius:8px; gridline-color:#2b251b; }"
            "QHeaderView::section { background:#26211b; color:#a89a82;"
            " border:none; padding:6px; }"
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._on_row_selected)

        # 左表格 / 右预览
        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self.table, 3)

        right = QVBoxLayout()
        right.setSpacing(6)
        self.preview_label = QLabel("选中照片后显示冲印效果")
        self.preview_label.setObjectName("PreviewImage")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(440, 340)
        right.addWidget(self.preview_label, 1)
        self.preview_status = QLabel("")
        self.preview_status.setObjectName("HintText")
        right.addWidget(self.preview_status)
        body.addLayout(right, 2)

        root.addLayout(body, 1)
        self._fill_table()

        # 导出选项
        export_row = QHBoxLayout()
        export_row.setSpacing(8)
        self.export_check = QCheckBox("批量导出（不勾选则只写入冲印参数）")
        self.export_check.setChecked(True)
        self.export_check.stateChanged.connect(self._on_export_toggle)
        export_row.addWidget(self.export_check)

        export_row.addWidget(QLabel("预设"))
        self.recipe_combo = QComboBox()
        for rname in load_recipes():
            # CLI 的 --recipe 按显示名匹配，不是 id
            self.recipe_combo.addItem(rname, rname)
        export_row.addWidget(self.recipe_combo, 1)
        root.addLayout(export_row)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        dir_row.addWidget(QLabel("输出目录"))
        self.out_dir_edit = QLineEdit(str(self._default_out_dir()))
        dir_row.addWidget(self.out_dir_edit, 1)
        self.out_dir_btn = QPushButton("浏览…")
        self.out_dir_btn.setObjectName("MiniBtn")
        self.out_dir_btn.clicked.connect(self._choose_out_dir)
        dir_row.addWidget(self.out_dir_btn)
        self.open_dir_btn = QPushButton("打开目录")
        self.open_dir_btn.setObjectName("MiniBtn")
        self.open_dir_btn.setEnabled(False)
        self.open_dir_btn.clicked.connect(self._open_out_dir)
        dir_row.addWidget(self.open_dir_btn)
        root.addLayout(dir_row)

        # 进度
        self.status = QLabel("正在分析…")
        self.status.setObjectName("MetaText")
        root.addWidget(self.status)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        # 按钮
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.close_btn = QPushButton("关闭")
        self.close_btn.clicked.connect(self.reject)
        btns.addWidget(self.close_btn)
        self.start_btn = QPushButton("开始冲印")
        self.start_btn.setObjectName("PrimaryBtn")
        self.start_btn.setEnabled(False)
        self.start_btn.clicked.connect(self._start_develop)
        btns.addWidget(self.start_btn)
        root.addLayout(btns)

    def _fill_table(self):
        self.table.setRowCount(len(self.paths))
        for i, p in enumerate(self.paths):
            self.table.setItem(i, 0, QTableWidgetItem(p.name))
            for c in range(1, 5):
                self.table.setItem(i, c, QTableWidgetItem("—"))

    # ---------------- 冲印预览 ----------------

    def _current_row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _on_row_selected(self):
        idx = self._current_row()
        if idx >= 0:
            self._request_preview(idx)

    def _on_params_changed(self, *_):
        """胶片/滤镜改了：清缓存并重算当前行"""
        self._preview_cache.clear()
        idx = self._current_row()
        if idx >= 0:
            self._request_preview(idx)

    def _request_preview(self, index: int):
        a = self.analyses.get(index)
        if a is None:
            return

        manual_film = self.film_combo.currentData()
        if manual_film:
            a = replace(a, film=manual_film[0], print_stock=manual_film[1])

        filter_name = self.filter_combo.currentData() or ""
        key = (index, a.film, filter_name)
        cached = self._preview_cache.get(key)
        if cached is not None and cached.exists():
            self._show_preview(cached)
            return

        if self.preview_worker is not None and self.preview_worker.isRunning():
            self._pending_preview = index
            return

        is_raw = self.paths[index].suffix.lower() in RAW_EXT
        patch = build_patch(a, is_raw=is_raw)
        self._preview_key = key
        self.preview_label.setText("正在冲印预览…")
        self.preview_status.setText(f"正在生成 {self.paths[index].name} 的冲印预览…")

        self.preview_worker = PreviewJobWorker(
            index, self.paths[index], patch, self.registry,
            self.filter_combo.currentData(), self._preview_dir,
        )
        self.preview_worker.ready.connect(self._on_preview_ready)
        self.preview_worker.start()

    def _on_preview_ready(self, index: int, path: str, ok: bool, message: str):
        self.preview_worker = None
        if ok and path:
            img_path = Path(path)
            self._preview_cache[self._preview_key] = img_path
            if index == self._current_row():
                self._show_preview(img_path)
        else:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("预览生成失败")
            self.preview_status.setText(f"预览失败：{message}")

        if self._pending_preview is not None:
            nxt = self._pending_preview
            self._pending_preview = None
            self._request_preview(nxt)

    def _show_preview(self, path: Path):
        pix = QPixmap(str(path))
        if pix.isNull():
            return
        area = self.preview_label.size() - QSize(8, 8)
        self.preview_label.setPixmap(pix.scaled(
            area, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
        idx = self._current_row()
        film = self._preview_key[1] if (self._preview_key and
                                        self._preview_key[0] == idx) else ""
        name = self.paths[idx].name if idx >= 0 else path.name
        self.preview_status.setText(f"{name} · {film}" if film else name)

    # ---------------- 分析 ----------------

    def _start_analyze(self):
        self.analyze_worker = AnalyzeWorker(self.paths)
        self.analyze_worker.one_ready.connect(self._on_analysis)
        self.analyze_worker.finished_all.connect(self._on_analyze_done)
        self.analyze_worker.start()

    def _on_analysis(self, index: int, a: SceneAnalysis):
        self.analyses[index] = a
        self.table.setItem(index, 1, QTableWidgetItem(a.scene_label))
        self.table.setItem(index, 2, QTableWidgetItem(a.film))
        self.table.setItem(index, 3, QTableWidgetItem(f"{a.ev:+.1f} EV"))
        self.table.setItem(index, 4, QTableWidgetItem(f"{a.kelvin} K"))

    def _on_analyze_done(self, total: int):
        self.status.setText(f"分析完成：{len(self.analyses)}/{total} 张可冲印")
        self.start_btn.setEnabled(True)
        if self.analyses and self._current_row() < 0:
            self.table.selectRow(0)

    # ---------------- 导出目录 / 预设 ----------------

    def _default_out_dir(self) -> Path:
        return self.paths[0].parent / "SpektraLab"

    def _on_export_toggle(self, _state):
        if not self.export_check.isChecked():
            self.recipe_combo.setEnabled(False)
            self.out_dir_edit.setEnabled(False)
            self.out_dir_btn.setEnabled(False)

    def _choose_out_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self, "选择导出目录", str(self._default_out_dir()))
        if folder:
            self.out_dir_edit.setText(folder)

    def _open_out_dir(self):
        folder = Path(self.out_dir_edit.text().strip() or str(self._default_out_dir()))
        if folder.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ---------------- 开始冲印 ----------------

    def _start_develop(self):
        if not spektra.is_installed():
            QMessageBox.warning(self, "未找到 SpektraLab",
                                "没有找到 SpektraLab CLI，请先安装 SpektraLab for Windows。")
            return
        if not spektra.agents_enabled():
            QMessageBox.warning(
                self, "需要开启 Agents",
                "请先打开 SpektraLab → 设置 → Agents，开启「命令行与代理访问」，再试一次。")
            return

        manual_film = self.film_combo.currentData()
        filter_name = self.filter_combo.currentData()

        jobs: list[tuple[Path, dict]] = []
        for i, path in enumerate(self.paths):
            a = self.analyses.get(i)
            if a is None:
                continue
            if manual_film:
                a.film, a.print_stock = manual_film
            is_raw = path.suffix.lower() in RAW_EXT
            jobs.append((path, build_patch(a, is_raw=is_raw)))

        if not jobs:
            QMessageBox.information(self, "没有可冲印的照片",
                                    "当前没有分析成功的照片，请检查文件是否可读。")
            return

        out_dir = Path(self.out_dir_edit.text().strip() or str(self._default_out_dir()))
        recipe = self.recipe_combo.currentData()
        self.develop_worker = DevelopWorker(
            jobs, self.registry, filter_name, 1.0, out_dir, recipe,
            self.export_check.isChecked(),
        )
        self.develop_worker.progress.connect(self._on_progress)
        self.develop_worker.item_done.connect(self._on_item_done)
        self.develop_worker.finished_all.connect(self._on_finished)

        self.start_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, len(jobs))
        self.progress.setValue(0)
        self.status.setText(f"正在冲印 0/{len(jobs)}…")
        self.develop_worker.start()

    def _on_progress(self, done: int, total: int, name: str):
        self.progress.setValue(done)
        self.status.setText(f"正在冲印 {done}/{total} · {name}")

    def _on_item_done(self, path: str, ok: bool, message: str):
        name = Path(path).name
        if not ok:
            self.status.setText(f"{name} 冲印失败：{message}")

    def _on_finished(self, done: int, failed: int, out_dir: str):
        self.progress.setVisible(False)
        self.close_btn.setEnabled(True)
        self.start_btn.setEnabled(True)
        msg = f"冲印完成 · 成功 {done} 张"
        if failed:
            msg += f" · 失败 {failed} 张"
        if self.export_check.isChecked():
            msg += f" · 输出 {out_dir}"
            self.open_dir_btn.setEnabled(True)
        self.status.setText(msg)

    def closeEvent(self, event):
        for w in (self.analyze_worker, self.develop_worker, self.preview_worker):
            if w is not None and w.isRunning():
                w.stop()
                w.wait(2000)
        shutil.rmtree(self._preview_dir, ignore_errors=True)
        super().closeEvent(event)
