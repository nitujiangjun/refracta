"""线稿工作台：把照片拆成五步，逐步确认地做成线稿 + 上色插画。

流程与界面一一对应：
    ① 线稿提取 → ② 区域分割 → ③ 对话上色 → ④ 风格化 → ⑤ 合成导出

每一步只吃上一步的产物与本步参数，出结果后停住，用户确认（或继续调滑块）
再点「下一步」。回退不重算，改某一步的参数只重算该步及之后。
上色由 AI 读懂要求后给调色板，铺色全在本地完成（sketch.colorize）。
"""
from __future__ import annotations

import io
import time
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import sketch
from ..ai import imagegen
from ..ai import settings as ai_settings
from .panel import SliderRow
from .theme import BORDER, QSS
from .workers import (ImageGenWorker, SemanticWorker, SketchPlanWorker,
                      SketchTaskWorker, fast_decode, numpy_to_qimage)

# 阶段 → 结果存在哪个属性上
_STAGE_ATTR = {
    "line": "ink",
    "segment": "seg",
    "color": "colored",
    "style": "styled",
    "compose": "final",
}


class SketchDialog(QDialog):
    """五步线稿工作台。"""

    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"线稿工作台 — {path.name}")
        self.resize(1300, 860)
        self.setMinimumSize(980, 640)
        self.setStyleSheet(QSS)

        self.path = path
        self.params = sketch.SketchParams()
        self.src: Optional[np.ndarray] = None
        self.ink = None
        self.struct = None          # 结构线（线稿第①步产物之一）
        self.texture = None         # 纹理线
        self.seg = None
        self.classes: dict[int, str] = {}   # 色块 id → 语义类别
        self.colored = None
        self.styled = None
        self.final = None

        self._sig: dict[str, tuple] = {}      # 已算过的阶段及其参数签名
        self._step = 0
        self._busy = False
        self._pending: Optional[int] = None   # 连算时的目标阶段
        self._task: Optional[SketchTaskWorker] = None
        self._plan_worker: Optional[SketchPlanWorker] = None
        self._gen_worker: Optional[ImageGenWorker] = None
        self._sem_worker: Optional[SemanticWorker] = None
        self._planning = False
        self._generating = False
        self._semantic_busy = False
        self._classes_source = "local"         # local 启发式 / ai 模型标注
        self.color_source = "local"            # local 本地铺色 / ai 生图重画
        self._ai_candidates: list[np.ndarray] = []
        self._rows: dict[str, SliderRow] = {}
        self._current_arr = None
        self._guard = False

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_current)

        self._build_ui()
        self._load_source()

    # ========================================================
    # 界面
    # ========================================================

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_rail())
        body.addWidget(self._build_center(), 1)
        body.addWidget(self._build_side())
        host = QWidget()
        host.setLayout(body)
        root.addWidget(host, 1)
        root.addWidget(self._build_bottom())
        self._update_step_list()
        self._sync_buttons()

    def _build_rail(self) -> QFrame:
        rail = QFrame()
        rail.setObjectName("StepRail")
        rail.setFixedWidth(158)
        v = QVBoxLayout(rail)
        v.setContentsMargins(10, 12, 10, 10)
        v.setSpacing(8)

        title = QLabel("五步")
        title.setObjectName("SideTitle")
        v.addWidget(title)

        self.step_list = QListWidget()
        self.step_list.setObjectName("StepList")
        self.step_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.step_list.setUniformItemSizes(True)
        for i, key in enumerate(sketch.STAGES):
            QListWidgetItem(f"{i + 1}  {sketch.STAGE_TITLES[key]}", self.step_list)
        self.step_list.setCurrentRow(0)
        self.step_list.currentRowChanged.connect(self._on_step_clicked)
        v.addWidget(self.step_list, 1)

        hint = QLabel("每步出结果会停住，\n确认后再点「下一步」。\n改参数只重算当前步及之后。")
        hint.setObjectName("HintText")
        hint.setWordWrap(True)
        v.addWidget(hint)
        return rail

    def _build_center(self) -> QWidget:
        center = QWidget()
        v = QVBoxLayout(center)
        v.setContentsMargins(12, 12, 12, 10)
        v.setSpacing(8)

        self.preview = QLabel("正在载入照片…")
        self.preview.setObjectName("SketchPreview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(540, 380)
        v.addWidget(self.preview, 1)

        self.status = QLabel("")
        self.status.setObjectName("HintText")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        return center

    def _build_side(self) -> QScrollArea:
        side = QScrollArea()
        side.setWidgetResizable(True)
        side.setFrameShape(QFrame.Shape.NoFrame)
        side.setFixedWidth(318)
        side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._page_line())
        self.pages.addWidget(self._page_segment())
        self.pages.addWidget(self._page_color())
        self.pages.addWidget(self._page_style())
        self.pages.addWidget(self._page_compose())
        side.setWidget(self.pages)
        return side

    @staticmethod
    def _page(title: str, hint: str):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(9)
        t = QLabel(title)
        t.setObjectName("SideTitle")
        v.addWidget(t)
        h = QLabel(hint)
        h.setObjectName("HintText")
        h.setWordWrap(True)
        v.addWidget(h)
        return page, v

    def _page_line(self) -> QWidget:
        page, v = self._page(
            "① 线稿提取",
            "结构线管形状（轮廓、边缘），纹理线管表面（砖缝、叶脉、织物）。"
            "把纹理线关到 0 只留结构线，画面更干净，也更好按功能填色。")
        self.line_style_combo = self._combo(
            v, "线条", sketch.LINE_STYLES, self.params.line.style,
            lambda key: self._set_str(self.params.line, "style", key))
        p = self.params.line
        self._add_slider(v, p, "struct", "结构线", 0, 100)
        self._add_slider(v, p, "texture", "纹理线", 0, 100)
        self._add_slider(v, p, "strength", "浓度", 0, 100)
        self._add_slider(v, p, "width", "线宽", 0, 100)
        self._add_slider(v, p, "detail", "细节", 0, 100)
        self._add_slider(v, p, "cleanup", "去噪", 0, 100)
        v.addStretch(1)
        return page

    def _page_segment(self) -> QWidget:
        page, v = self._page("② 区域分割",
                             "把画面压成若干色块，作为上色的底版。色块越少越大平涂，越多越接近原图明暗。")
        p = self.params.segment
        self._add_slider(v, p, "simplify", "色块数", 0, 100)
        self._add_slider(v, p, "min_region", "最小块", 0, 100)
        tip = QLabel("提示：这一步只决定“色块怎么分”，颜色在下一步才铺。")
        tip.setObjectName("HintText")
        tip.setWordWrap(True)
        v.addWidget(tip)
        v.addStretch(1)
        return page

    def _page_color(self) -> QWidget:
        page, v = self._page(
            "③ 对话上色",
            "语义功能色：先认出天空/植被/建筑/道路等区域，用功能色重新赋色，"
            "颜色不再复刻原片；调色板亮度：按一套色板复刻原片明暗。")

        self.source_combo = self._combo(
            v, "来源", {"local": "本地铺色（快）", "ai": "AI 生图（多张挑）"},
            self.color_source, lambda key: self._on_source_changed(key))

        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setPlaceholderText(
            "仅「AI 生图」与「AI 出配色」会用这段话；本地铺色不需要填。\n"
            "例如：偏规划示意图，天空压浅蓝，绿地统一成黄绿，整体低饱和")
        self.prompt_edit.setFixedHeight(72)
        v.addWidget(self.prompt_edit)

        self.local_box = QWidget()
        lv = QVBoxLayout(self.local_box)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(8)

        self.color_mode_combo = self._combo(
            lv, "配色", {"semantic": "语义功能色", "palette": "调色板亮度"},
            self.params.color.mode,
            lambda key: self._on_color_mode_changed(key))

        # --- 语义功能色：只调全局方案，不做逐块点选 ---
        self.semantic_box = QWidget()
        sv = QVBoxLayout(self.semantic_box)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(6)
        self.scheme_combo = self._combo(
            sv, "方案", {k: val[0] for k, val in sketch.SEMANTIC_SCHEMES.items()},
            self.params.color.scheme,
            lambda key: self._on_scheme_changed(key))
        self.legend_label = QLabel("")
        self.legend_label.setObjectName("HintText")
        self.legend_label.setWordWrap(True)
        self.legend_label.setTextFormat(Qt.TextFormat.RichText)
        self.legend_label.setText("完成第②步后这里会列出各类区域占比。")
        sv.addWidget(self.legend_label)

        self.sem_btn = QPushButton("AI 识别区域")
        self.sem_btn.setObjectName("ToolBtn")
        self.sem_btn.setToolTip("把画面与色块清单发给 DeepSeek，让它判断每块是"
                                "天空/植被/建筑/道路…；不点就用本地启发式分类")
        self.sem_btn.clicked.connect(self._ask_semantics)
        sv.addWidget(self.sem_btn)

        self.sem_status = QLabel("")
        self.sem_status.setObjectName("HintText")
        self.sem_status.setWordWrap(True)
        sv.addWidget(self.sem_status)
        lv.addWidget(self.semantic_box)

        # --- 调色板亮度：原有的一套 ---
        self.palette_box = QWidget()
        pv = QVBoxLayout(self.palette_box)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(8)

        self.ai_btn = QPushButton("让 AI 出配色")
        self.ai_btn.setObjectName("PrimaryBtn")
        self.ai_btn.setToolTip("把当前画面与上面的描述发给 DeepSeek，换回一套调色板")
        self.ai_btn.clicked.connect(self._ask_ai)
        pv.addWidget(self.ai_btn)

        self.palette_combo = QComboBox()
        self.palette_combo.addItem("选一个预设色板", "")
        for key, (name, _colors) in sketch.PALETTES.items():
            self.palette_combo.addItem(name, key)
        self.palette_combo.setCurrentIndex(
            max(0, self.palette_combo.findData("morandi")))
        self.palette_combo.currentIndexChanged.connect(self._on_palette_preset)
        pv.addWidget(self.palette_combo)

        self.palette_strip = QLabel()
        self.palette_strip.setFixedHeight(22)
        pv.addWidget(self.palette_strip)
        self._paint_palette()

        self.keep_subject_cb = QCheckBox("主体保留原色（人物不被改色）")
        self.keep_subject_cb.setChecked(self.params.color.keep_subject)
        self.keep_subject_cb.toggled.connect(
            lambda on: self._set_bool(self.params.color, "keep_subject", on))
        pv.addWidget(self.keep_subject_cb)
        lv.addWidget(self.palette_box)

        p = self.params.color
        self._add_slider(lv, p, "density", "上色浓度", 0, 100)
        self._add_slider(lv, p, "layers", "明暗层次", 1, 5)
        self._add_slider(lv, p, "saturation", "饱和", 0, 100)
        v.addWidget(self.local_box)

        self._apply_color_mode_visibility()

        self.ai_box = QWidget()
        av = QVBoxLayout(self.ai_box)
        av.setContentsMargins(0, 0, 0, 0)
        av.setSpacing(8)

        ai_hint = QLabel("提示词用上面那一段。服务商按张计费，生成会覆盖本地铺色结果。")
        ai_hint.setObjectName("HintText")
        ai_hint.setWordWrap(True)
        av.addWidget(ai_hint)

        ref_row = QWidget()
        rh = QHBoxLayout(ref_row)
        rh.setContentsMargins(0, 0, 0, 0)
        rh.setSpacing(6)
        ref_lab = QLabel("参考图")
        ref_lab.setObjectName("ParamName")
        ref_lab.setFixedWidth(56)
        rh.addWidget(ref_lab)
        self.ref_combo = QComboBox()
        self.ref_combo.addItem("线稿（保构图）", "line")
        self.ref_combo.addItem("原片（保颜色）", "src")
        self.ref_combo.addItem("不带参考图（纯文字）", "none")
        rh.addWidget(self.ref_combo, 1)
        av.addWidget(ref_row)

        cnt_row = QWidget()
        ch = QHBoxLayout(cnt_row)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.setSpacing(6)
        cnt_lab = QLabel("候选数")
        cnt_lab.setObjectName("ParamName")
        cnt_lab.setFixedWidth(56)
        ch.addWidget(cnt_lab)
        self.count_combo = QComboBox()
        for i in range(1, imagegen.MAX_COUNT + 1):
            self.count_combo.addItem(f"{i} 张", i)
        self.count_combo.setCurrentIndex(max(
            0, self.count_combo.findData(ai_settings.get_image_count())))
        ch.addWidget(self.count_combo, 1)
        av.addWidget(cnt_row)

        self.seed_edit = QComboBox()          # 可编辑，留空表示随机
        self.seed_edit.setEditable(True)
        self.seed_edit.addItem("随机", "")
        self.seed_edit.setToolTip("同一个 seed + 同一段提示词，结果可复现")
        av.addWidget(self.seed_edit)

        self.gen_btn = QPushButton("AI 生成候选")
        self.gen_btn.setObjectName("PrimaryBtn")
        self.gen_btn.clicked.connect(self._generate_ai)
        av.addWidget(self.gen_btn)

        self.cand_row = QHBoxLayout()
        self.cand_row.setContentsMargins(0, 4, 0, 0)
        self.cand_row.setSpacing(6)
        av.addLayout(self.cand_row)

        self.ai_status = QLabel("")
        self.ai_status.setObjectName("HintText")
        self.ai_status.setWordWrap(True)
        av.addWidget(self.ai_status)

        self.ai_box.setVisible(False)
        v.addWidget(self.ai_box)
        v.addStretch(1)
        return page

    def _page_style(self) -> QWidget:
        page, v = self._page("④ 风格化",
                             "水彩偏晕染、马克笔偏平涂、赛璐璐偏硬边、丝网印偏网点。纸纹和重描决定手作感。")
        self.paint_style_combo = self._combo(
            v, "画风", sketch.PAINT_STYLES, self.params.style.style,
            lambda key: self._set_str(self.params.style, "style", key))
        p = self.params.style
        self._add_slider(v, p, "strength", "强度", 0, 100)
        self._add_slider(v, p, "texture", "纸纹", 0, 100)
        self._add_slider(v, p, "edge", "边缘重描", 0, 100)
        v.addStretch(1)
        return page

    def _page_compose(self) -> QWidget:
        page, v = self._page("⑤ 合成导出",
                             "把线稿压回画面，再叠一层纸色与颗粒。满意后点「导出」存成图片。")
        p = self.params.compose
        self._add_slider(v, p, "line_opacity", "线稿压色", 0, 100)
        self.paper_combo = self._combo(
            v, "纸色", sketch.PAPERS, p.paper,
            lambda key: self._set_str(p, "paper", key))
        self._add_slider(v, p, "grain", "颗粒", 0, 100)
        v.addStretch(1)
        return page

    def _build_bottom(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("ZoomBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(14, 6, 14, 8)
        h.setSpacing(8)

        tip = QLabel("本地铺色靠调色板渲染，AI 生图整张重画；两条路都能继续走到导出。")
        tip.setObjectName("HintText")
        h.addWidget(tip, 1)

        self.prev_btn = QPushButton("← 上一步")
        self.prev_btn.setObjectName("ToolBtn")
        self.prev_btn.clicked.connect(lambda: self._go(self._step - 1))
        h.addWidget(self.prev_btn)

        self.next_btn = QPushButton("下一步 →")
        self.next_btn.setObjectName("PrimaryBtn")
        self.next_btn.clicked.connect(lambda: self._go(self._step + 1))
        h.addWidget(self.next_btn)

        self.export_btn = QPushButton("导出…")
        self.export_btn.setObjectName("ToolBtn")
        self.export_btn.setToolTip("把最后一步的成品存成 JPG / PNG")
        self.export_btn.clicked.connect(self._export)
        h.addWidget(self.export_btn)

        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        h.addWidget(close_btn)
        return bar

    # ---------------- 通用控件工厂 ----------------

    def _combo(self, layout, label: str, mapping: dict, current,
               on_change) -> QComboBox:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        lab = QLabel(label)
        lab.setObjectName("ParamName")
        lab.setFixedWidth(56)
        h.addWidget(lab)

        combo = QComboBox()
        combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for key, text in mapping.items():
            combo.addItem(text, key)
        idx = combo.findData(current)
        combo.setCurrentIndex(max(0, idx))
        combo.currentIndexChanged.connect(
            lambda _i: on_change(combo.currentData()))
        h.addWidget(combo, 1)
        layout.addWidget(row)
        return combo

    def _add_slider(self, layout, obj, attr: str, label: str,
                    lo: int, hi: int, fmt: str = "int"):
        row = SliderRow(label, lo, hi, int(getattr(obj, attr)), fmt)
        row.value_changed.connect(
            lambda v, o=obj, a=attr: self._set_num(o, a, v))
        layout.addWidget(row)
        self._rows[f"{type(obj).__name__}.{attr}"] = row
        return row

    def _set_num(self, obj, attr: str, value: int):
        setattr(obj, attr, int(value))
        self._on_param_touched()

    def _set_str(self, obj, attr: str, value: str):
        setattr(obj, attr, value)
        self._on_param_touched()

    def _set_bool(self, obj, attr: str, value: bool):
        setattr(obj, attr, bool(value))
        self._on_param_touched()

    # ========================================================
    # 载入与阶段计算
    # ========================================================

    def _load_source(self):
        self._set_busy(True, "正在解码照片…")
        self._task = SketchTaskWorker(fast_decode, self.path, 1600, parent=self)
        self._task.done.connect(self._on_source_ready)
        self._task.failed.connect(self._on_task_failed)
        self._task.start()

    def _on_source_ready(self, rgb):
        self._set_busy(False)
        if rgb is None or getattr(rgb, "size", 0) == 0:
            self.status.setText("无法解码这张照片（格式或文件可能有问题）。")
            return
        self.src = np.asarray(rgb)
        h, w = self.src.shape[:2]
        self.status.setText(f"原片已载入 {w}×{h} · 先调第 ① 步：线稿")
        self._compute(0)

    def _job_for(self, stage: str):
        """每个阶段的闭包：只读当前参数与上一步产物。"""
        p = self.params
        if stage == "line":
            return lambda: sketch.extract_lines(self.src, p.line)
        if stage == "segment":
            return lambda: sketch.segment_regions(self.src, self.ink, p.segment)
        if stage == "color":
            if p.color.mode == "semantic":
                def job_semantic():
                    if self._classes_source == "ai" and self.classes:
                        classes = dict(self.classes)   # 复用模型标注
                    else:
                        classes = sketch.classify_regions(
                            self.seg, sketch.subject_mask(self.src))
                    arr = sketch.colorize_semantic(self.src, self.seg, classes,
                                                   p.color)
                    return {"arr": arr, "classes": classes}
                return job_semantic

            def job():
                subject = (sketch.subject_mask(self.src)
                           if p.color.keep_subject else None)
                return sketch.colorize(self.src, self.seg, p.color, subject)
            return job
        if stage == "style":
            return lambda: sketch.apply_style(self.colored, self.ink, p.style)
        return lambda: sketch.compose(self.styled, self.ink, p.compose)

    def _compute(self, index: int):
        if self.src is None or self._busy:
            return
        index = max(0, min(len(sketch.STAGES) - 1, index))
        stage = sketch.STAGES[index]
        if stage == "color" and self.color_source == "ai":
            # AI 上色不是"算"出来的，而是点按钮生成候选后采纳，这里不跑本地管线
            self._pending = None
            self._step = 2
            self._set_busy(False)
            self._update_step_list(follow=True)
            self._show_current()
            self.status.setText(
                "AI 上色：在右栏点「AI 生成候选」，挑一张采纳后再走第④步。")
            return
        note = f"正在计算第 {index + 1} 步：{sketch.STAGE_TITLES[stage]}…"
        if (stage == "color" and self.params.color.mode == "palette"
                and self.params.color.keep_subject):
            note += "（首次含主体分割，会稍慢）"
        self._set_busy(True, note)

        # 信号必须连到本对话框的绑定方法：连 lambda 会退化成直连，
        # 阶段回调跑到工作线程里更新界面，容易卡死或丢结果。
        self._task_stage = index
        self._task_started = time.time()
        worker = SketchTaskWorker(self._job_for(stage), parent=self)
        worker.done.connect(self._on_stage_result)
        worker.failed.connect(self._on_task_failed)
        worker.finished.connect(worker.deleteLater)
        self._task = worker
        worker.start()

    def _on_stage_result(self, result):
        index = getattr(self, "_task_stage", -1)
        started = getattr(self, "_task_started", time.time())
        if index < 0:
            return
        self._on_stage_done(index, result, started)

    def _on_stage_done(self, index: int, result, started: float):
        self._set_busy(False)
        stage = sketch.STAGES[index]
        if stage == "line" and isinstance(result, dict):
            self.struct = result.get("struct")
            self.texture = result.get("texture")
            result = result.get("ink")
        elif stage == "color" and isinstance(result, dict):
            self.classes = result.get("classes") or {}
            result = result.get("arr")
        setattr(self, _STAGE_ATTR[stage], result)
        self._sig[stage] = self.params.stage_signature(stage)

        # 下游结果作废（参数或输入变了，必须重算）
        for s in sketch.STAGES[index + 1:]:
            self._sig.pop(s, None)
            setattr(self, _STAGE_ATTR[s], None)

        # 上游画面变了，之前那批 AI 候选就没意义了
        if index < 2 and self.color_source == "ai":
            self._clear_candidates()
            self.ai_status.setText("上游画面已变，之前的候选作废，请重新生成。")
        if index < 2:                      # 分割变了，AI 语义标注也失效
            self._classes_source = "local"
            self.classes = {}

        self._step = index
        self._update_step_list(follow=True)
        self._show_current()
        if stage == "color":
            self._update_legend()
        elapsed = int((time.time() - started) * 1000)
        self.status.setText(
            f"第 {index + 1} 步完成（{elapsed} ms）· 满意就点「下一步」，也可以继续调参数")

        if self._pending is not None:
            if index < self._pending:
                self._compute(index + 1)
            else:
                self._pending = None

    def _on_task_failed(self, msg: str):
        self._set_busy(False)
        self.status.setText(f"计算失败：{msg}")
        QMessageBox.warning(self, "线稿工作台", f"计算失败：{msg}")

    # ========================================================
    # 步骤切换与刷新
    # ========================================================

    def _on_step_clicked(self, row: int):
        if self._guard or row < 0:
            return
        self._go(row)

    def _go(self, index: int):
        index = max(0, min(len(sketch.STAGES) - 1, index))
        stage = sketch.STAGES[index]
        if self._busy:
            # 正在算的时候点了后面某步：记下目标，算完自动接着推进
            self._pending = index
            self.status.setText(
                f"正在计算… 完成后自动推进到第 {index + 1} 步")
            return
        if stage in self._sig:
            self._step = index
            self._update_step_list(follow=True)
            self._show_current()
            self.status.setText(
                f"第 {index + 1} 步：{sketch.STAGE_TITLES[stage]}（已有结果，可直接调参）")
            return
        # 需要计算：从第一个失效阶段开始，顺序推进到目标步
        start = index
        for i, key in enumerate(sketch.STAGES[:index + 1]):
            if key not in self._sig:
                start = i
                break
        self._step = index
        self._pending = index if index > start else None
        self._update_step_list(follow=True)
        self._compute(start)

    def _refresh_current(self):
        """参数改动后重算当前步（停手 220ms 才跑，避免拖动滑杆时狂算）。"""
        if self.src is None or self._busy:
            return
        self._compute(self._step)

    def _on_param_touched(self):
        if self.src is None:
            return
        stage = sketch.STAGES[self._step]
        started = False
        for key in sketch.STAGES:
            if key == stage:
                started = True
            if started:
                self._sig.pop(key, None)
        self._update_step_list()
        self._refresh_timer.start(220)

    def _update_step_list(self, follow: bool = False):
        self._guard = True
        for i, key in enumerate(sketch.STAGES):
            item = self.step_list.item(i)
            mark = "✓" if key in self._sig else "·"
            item.setText(f"{mark}  {i + 1}  {sketch.STAGE_TITLES[key]}")
        if follow:
            self.step_list.setCurrentRow(self._step)
        self._guard = False

    def _display_array(self, index: int):
        stage = sketch.STAGES[index]
        if stage == "line":
            return None if self.ink is None else sketch.line_preview(self.ink)
        if stage == "segment":
            return None if self.seg is None else self.seg["preview"]
        if stage == "color":
            return self.colored
        if stage == "style":
            return self.styled
        return self.final

    def _show_current(self):
        self.pages.setCurrentIndex(self._step)
        arr = self._display_array(self._step)
        self._current_arr = arr
        if arr is None:
            # 必须先撤掉 pixmap：QLabel 有图时文本不显示
            self.preview.setPixmap(QPixmap())
            if self._step == 2 and self.color_source == "ai":
                self.preview.setText("AI 上色：在右栏点「AI 生成候选」，"
                                     "挑一张采纳后这里就有画面了")
            else:
                self.preview.setText(
                    f"第 {self._step + 1} 步还没有结果，点「下一步」开始计算")
        else:
            self._paint_preview()
        self._sync_buttons()

    def _paint_preview(self):
        arr = self._current_arr
        if arr is None:
            return
        pix = QPixmap.fromImage(numpy_to_qimage(arr))
        area = self.preview.size()
        if area.width() > 40 and area.height() > 40:
            pix = pix.scaled(area.width() - 12, area.height() - 12,
                             Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        self.preview.setPixmap(pix)

    def _sync_buttons(self):
        last = len(sketch.STAGES) - 1
        self.prev_btn.setEnabled(not self._busy and self._step > 0)
        self.next_btn.setEnabled(not self._busy and self._step < last)
        self.next_btn.setText("下一步 →" if self._step < last else "已完成")
        self.export_btn.setEnabled(not self._busy and self.final is not None)
        self.ai_btn.setEnabled(self.src is not None
                               and not self._busy and not self._planning)
        self.gen_btn.setEnabled(self.src is not None
                                and not self._busy and not self._generating)
        if not self._generating:
            self.gen_btn.setText("AI 生成候选")
        self.sem_btn.setEnabled(self.seg is not None and not self._semantic_busy)
        if not self._semantic_busy:
            self.sem_btn.setText("AI 识别区域")

    def _set_busy(self, busy: bool, note: str = ""):
        self._busy = busy
        if note:
            self.status.setText(note)
        self._sync_buttons()

    # ========================================================
    # 调色板与 AI
    # ========================================================

    def _paint_palette(self):
        colors = self.params.color.palette
        pm = QPixmap(280, 22)
        pm.fill(QColor(BORDER))
        if colors:
            painter = QPainter(pm)
            w = pm.width() / len(colors)
            for i, hex_color in enumerate(colors):
                painter.fillRect(int(i * w), 0, int(w) + 1, pm.height(),
                                 QColor(hex_color))
            painter.end()
        self.palette_strip.setPixmap(pm)

    def _apply_palette(self, colors: list[str]):
        self.params.color.palette = list(colors)
        self._paint_palette()

    def _on_palette_preset(self, _index: int):
        key = self.palette_combo.currentData()
        if not key or key not in sketch.PALETTES:
            return
        self._apply_palette(sketch.PALETTES[key][1])
        self._on_param_touched()

    def _on_color_mode_changed(self, mode: str):
        self.params.color.mode = mode or "semantic"
        self._apply_color_mode_visibility()
        self._on_param_touched()

    def _apply_color_mode_visibility(self):
        semantic = self.params.color.mode == "semantic"
        self.semantic_box.setVisible(semantic)
        self.palette_box.setVisible(not semantic)

    def _on_scheme_changed(self, key: str):
        self.params.color.scheme = key or "plan"
        self._update_legend()
        self._on_param_touched()

    def _update_legend(self):
        """图例：把语义分类结果摊开成"类别 + 功能色 + 占比"。"""
        if not self.seg or not self.classes:
            self.legend_label.setText("完成第②步后这里会列出各类区域占比。")
            return
        rows = sketch.region_legend(self.seg, self.classes,
                                    self.params.color.scheme)
        if not rows:
            self.legend_label.setText("")
            return
        self.legend_label.setText("　".join(
            f'<span style="font-size:15px; color:{color};">■</span>'
            f' {name} {ratio * 100:.0f}%'
            for name, color, ratio in rows))

    def _ask_semantics(self):
        """让看图模型给每块区域贴语义标签，比本地启发式准。"""
        if self.src is None or self.seg is None or self._semantic_busy:
            return
        key = ai_settings.get_api_key().strip()
        if not key:
            QMessageBox.information(
                self, "需要 API Key",
                "先点主界面工具栏的 ⚙ 填好 DeepSeek API Key。\n"
                "没有 Key 时用本地启发式分类，五步照样能走完。")
            return

        regions = [{"id": f["id"],
                    "rgb": "#{:02X}{:02X}{:02X}".format(*f["rgb"]),
                    "area": f["area"], "cy": f["cy"]}
                   for f in (self.seg.get("features") or [])]
        if not regions:
            return
        img = Image.fromarray(np.asarray(self.src)).convert("RGB")
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)

        self._semantic_busy = True
        self.sem_btn.setText("识别中…")
        self._sync_buttons()
        self.sem_status.setText("正在让 AI 判断每块区域是什么…")
        self._sem_worker = SemanticWorker(buf.getvalue(), regions, key,
                                          ai_settings.get_base_url(), self)
        self._sem_worker.done.connect(self._on_semantics)
        self._sem_worker.failed.connect(self._on_semantics_failed)
        self._sem_worker.start()

    def _on_semantics(self, result: dict):
        self._semantic_busy = False
        self._sync_buttons()
        if not result:
            self._on_semantics_failed("没有返回可用的标签")
            return
        classes = sketch.classify_regions(self.seg, None)   # 没标注到的用本地兜底
        classes.update({int(k): v for k, v in result.items()})
        self.classes = classes
        self._classes_source = "ai"
        self._update_legend()
        self.sem_status.setText(
            f"AI 已标注 {len(result)} 块区域，正按新分类重新上色…")
        self._step = 2
        self._update_step_list(follow=True)
        self._compute(2)

    def _on_semantics_failed(self, msg: str):
        self._semantic_busy = False
        self._sync_buttons()
        self.sem_status.setText(f"AI 识别失败，继续用本地分类：{msg}")

    def _ask_ai(self):
        if self.src is None:
            return
        key = ai_settings.get_api_key().strip()
        if not key:
            QMessageBox.information(
                self, "需要 API Key",
                "先点主界面工具栏的 ⚙ 填好 DeepSeek API Key。\n"
                "没有 Key 也可以直接用下面的预设色板。")
            return
        prompt = self.prompt_edit.toPlainText().strip()
        img = Image.fromarray(np.asarray(self.src)).convert("RGB")
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)

        self.ai_btn.setEnabled(False)
        self.ai_btn.setText("分析中…")
        self._planning = True
        self.status.setText("正在让 AI 读画面、出配色…")
        self._plan_worker = SketchPlanWorker(
            buf.getvalue(), prompt, key, ai_settings.get_base_url(), self)
        self._plan_worker.done.connect(self._on_plan)
        self._plan_worker.failed.connect(self._on_plan_failed)
        self._plan_worker.start()

    def _on_plan(self, plan: dict):
        self._planning = False
        self.ai_btn.setText("让 AI 出配色")
        self._apply_palette(plan.get("palette") or [])
        line_style = plan.get("line_style") or self.params.line.style
        paint_style = plan.get("paint_style") or self.params.style.style
        self.params.line.style = line_style
        self.params.style.style = paint_style

        # AI 可能同时改了线条与画风，从头重算，最后停在上色步看效果
        self._guard = True
        self.line_style_combo.setCurrentIndex(
            max(0, self.line_style_combo.findData(line_style)))
        self.paint_style_combo.setCurrentIndex(
            max(0, self.paint_style_combo.findData(paint_style)))
        self._guard = False

        self._sig.clear()
        self._update_step_list()
        self.status.setText(f"AI：{plan.get('reason') or '配色已更新'}"
                            " · 正在重算前两步…")
        self._step = 2
        self._pending = 2
        self._update_step_list(follow=True)
        self._compute(0)

    def _on_plan_failed(self, msg: str):
        self._planning = False
        self.ai_btn.setText("让 AI 出配色")
        self._sync_buttons()
        self.status.setText(f"AI 配色失败：{msg}")
        QMessageBox.warning(self, "AI 配色失败", msg)

    # ========================================================
    # 第③步的另一条路：AI 生图（多张候选挑一张）
    # ========================================================

    def _on_source_changed(self, source: str):
        source = source or "local"
        if source == self.color_source:
            return
        self.color_source = source
        ai = source == "ai"
        self.ai_box.setVisible(ai)
        self.local_box.setVisible(not ai)

        # 换来源等于换第③步的输入，本步与下游全部作废
        for key in sketch.STAGES[2:]:
            self._sig.pop(key, None)
        self.colored = None
        self.styled = None
        self.final = None
        self._clear_candidates()
        self.ai_status.setText("")
        self._update_step_list()
        self._show_current()

        if ai:
            self.status.setText(
                "已切到 AI 生图：写一句要求，选参考图与张数，点「AI 生成候选」。")
            return
        if self.seg is not None and self.ink is not None and not self._busy:
            self._step = 2
            self._update_step_list(follow=True)
            self._compute(2)
        elif not self._busy:
            self._go(2)          # 上游还没算过：从失效处补齐，再铺色

    def _reference_jpeg(self) -> Optional[bytes]:
        """把参考图压成 JPEG 字节：线稿利于保构图，原片利于保固有色。"""
        ref = self.ref_combo.currentData() or "line"
        if ref == "line":
            arr = None if self.ink is None else sketch.line_preview(self.ink)
        elif ref == "src":
            arr = self.src
        else:
            return None                       # 纯文生图
        if arr is None:
            return None
        img = Image.fromarray(np.asarray(arr)).convert("RGB")
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue()

    def _gen_prompt(self) -> str:
        """把对话要求 + 当前画风/调色板拼成给生图模型的提示词。"""
        user = self.prompt_edit.toPlainText().strip()
        style = sketch.PAINT_STYLES.get(self.params.style.style, "水彩")
        palette = "、".join(self.params.color.palette)
        parts = []
        if user:
            parts.append(f"画面要求：{user}")
        parts.append(f"画风：{style}风格插画；成组配色参考 {palette}，克制、协调，"
                     "不要荧光色与纯黑。")
        parts.append("以参考图为准保持构图、主体位置和主要轮廓，只做重新上色与风格化；"
                     "线条干净，画面里不要出现文字、水印、边框。")
        return "\n".join(parts)

    def _generate_ai(self):
        if self.src is None or self._generating:
            return
        provider = ai_settings.get_image_provider() or imagegen.DEFAULT_PROVIDER
        profile = imagegen.profile_for(provider)
        key = ai_settings.get_image_key(provider).strip()
        if not key:
            QMessageBox.information(
                self, "需要生图 Key",
                f"先在 ⚙ AI 设置里选好「{profile.name}」并填入 Key。\n"
                "没有 Key 时用「本地铺色」照样能走完五步。")
            return

        count = int(self.count_combo.currentData() or 1)
        if count > 1:
            answer = QMessageBox.question(
                self, "确认生成",
                f"将向 {profile.name} 请求 {count} 张候选，服务商按张计费。\n继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes)
            if answer != QMessageBox.StandardButton.Yes:
                return

        seed_text = self.seed_edit.currentText().strip()
        try:
            seed = int(seed_text) if seed_text else None
        except ValueError:
            seed = None
        request = {
            "provider": provider,
            "api_key": key,
            "base_url": ai_settings.get_image_base_url(provider).strip(),
            "model": ai_settings.get_image_model(provider).strip(),
            "prompt": self._gen_prompt(),
            "image_bytes": self._reference_jpeg(),
            "size": ai_settings.get_image_size().strip(),
            "seed": seed,
            "n": count,
        }

        self._generating = True
        self.gen_btn.setText("生成中…")
        self._sync_buttons()
        self.ai_status.setText(
            f"正在请求 {profile.name} 生成 {count} 张，通常要十几秒…")
        self.status.setText("AI 生图中…")

        # 信号必须连到绑定方法，连 lambda 会在工作线程里直接回调
        self._gen_worker = ImageGenWorker(request, parent=self)
        self._gen_worker.done.connect(self._on_generated)
        self._gen_worker.failed.connect(self._on_generate_failed)
        self._gen_worker.start()

    def _on_generated(self, images):
        self._generating = False
        self._sync_buttons()
        self._clear_candidates()
        raws = [b for b in (images or []) if b]
        if not raws:
            self._on_generate_failed("服务商没有返回图片。")
            return

        h, w = self.src.shape[:2]
        for raw in raws:
            arr = self._fit_candidate(raw, w, h)
            if arr is not None:
                self._ai_candidates.append(arr)
        if not self._ai_candidates:
            self._on_generate_failed("返回的图片无法解码。")
            return

        self._build_candidates()
        self.ai_status.setText(
            f"拿到 {len(self._ai_candidates)} 张候选，点缩略图采纳；"
            "采纳后第④⑤步会按新底图重算。")
        self.status.setText(f"AI 已生成 {len(self._ai_candidates)} 张候选")

    def _on_generate_failed(self, msg: str):
        self._generating = False
        self._sync_buttons()
        QMessageBox.warning(
            self, "AI 生图失败",
            f"{msg}\n\n已自动切回本地铺色，五步流程可以继续走完。")
        if self.color_source == "ai":
            idx = self.source_combo.findData("local")
            if idx >= 0:
                self.source_combo.setCurrentIndex(idx)   # 触发降级与重算
        # 降级会清空 ai_status，失败原因放到最后写，别被覆盖
        self.ai_status.setText(f"生成失败，已回退本地铺色：{msg}")

    @staticmethod
    def _fit_candidate(raw: bytes, w: int, h: int) -> Optional[np.ndarray]:
        """生成结果居中裁成工作图尺寸，保证第④⑤步能接着算。"""
        try:
            img = Image.open(io.BytesIO(raw)).convert("RGB")
        except Exception:
            return None
        scale = max(w / img.width, h / img.height)
        resample = getattr(Image, "Resampling", Image).LANCZOS
        img = img.resize((max(w, int(round(img.width * scale))),
                          max(h, int(round(img.height * scale)))), resample)
        left = max(0, (img.width - w) // 2)
        top = max(0, (img.height - h) // 2)
        return np.asarray(img.crop((left, top, left + w, top + h)))

    def _build_candidates(self):
        for i, arr in enumerate(self._ai_candidates):
            pix = QPixmap.fromImage(numpy_to_qimage(arr)).scaled(
                84, 84, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            btn = QPushButton()
            btn.setObjectName("ToolBtn")
            btn.setCheckable(True)
            btn.setFixedSize(92, 92)
            btn.setIcon(QIcon(pix))
            btn.setIconSize(pix.size())
            btn.setToolTip(f"采纳第 {i + 1} 张")
            btn.clicked.connect(lambda _checked, k=i: self._adopt_candidate(k))
            self.cand_row.addWidget(btn)
        self.cand_row.addStretch(1)

    def _clear_candidates(self):
        self._ai_candidates = []
        while self.cand_row.count():
            item = self.cand_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _adopt_candidate(self, index: int):
        if not (0 <= index < len(self._ai_candidates)):
            return
        arr = self._ai_candidates[index]
        self._on_stage_done(2, arr, time.time())
        self.classes = {}                     # AI 重画的图没有语义分区
        self._update_legend()
        self.ai_status.setText(f"已采纳第 {index + 1} 张候选作为第③步结果。")
        if self._pending is None:
            self.status.setText(
                f"已采纳第 {index + 1} 张 AI 候选 · 满意就点「下一步」去调风格")

    # ========================================================
    # 导出与关闭
    # ========================================================

    def _export(self):
        if self.final is None:
            QMessageBox.information(self, "导出", "先把五步走完，再导出成品。")
            return
        outdir = self.path.parent / "_sketch"
        try:
            outdir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            QMessageBox.warning(self, "导出失败", f"无法创建目录：{e}")
            return
        default = str(outdir / f"{self.path.stem}_线稿.jpg")
        filename, _ = QFileDialog.getSaveFileName(
            self, "导出线稿上色", default, "JPEG 图片 (*.jpg);;PNG 图片 (*.png)")
        if not filename:
            return
        fmt = "PNG" if filename.lower().endswith(".png") else "JPEG"
        image = numpy_to_qimage(self.final)
        if image.save(filename, fmt, 95):
            self.status.setText(f"已导出：{filename}")
        else:
            QMessageBox.warning(self, "导出失败", "写入文件失败，换个目录试试。")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._current_arr is not None:
            self._paint_preview()

    def closeEvent(self, event):
        for worker in (self._task, self._plan_worker, self._gen_worker,
                       self._sem_worker):
            try:
                if worker is not None and worker.isRunning():
                    worker.wait(5000)
            except RuntimeError:
                pass          # 线程对象已被 deleteLater 回收
        super().closeEvent(event)
