"""主窗口：专业修图工作台

布局：顶部工具栏 / 左侧预设 / 中间画布（直方图 + 分屏对比）/ 右侧分组参数 / 底部胶片条
一键修图是核心入口，但每个参数都能手调；拖动时先出草稿、停手出全清（见 _schedule_preview）。
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ..adjust import DEFAULT_CURVE, AdjustParams
from ..decoder import SUPPORTED_EXT
from ..styles import StyleRegistry
from .develop import DevelopDialog
from .panel import CurveEditor, HistogramView, Section, SliderRow
from .theme import QSS
from .widgets import FilmstripView, ThumbnailGrid, ZoomImageLabel
from .workers import (AIBatchWorker, AICommandWorker, AIRankWorker,
                      AISuggestWorker, AITagWorker, AutoAdjustWorker,
                      ExportWorker, PreviewWorker, RenderJob, ScanWorker,
                      fast_decode)
from ..ai import settings as ai_settings
from .ai_dialog import (AiRankResultDialog, AICommandDialog, AiSuggestDialog,
                        AISettingsDialog)
from .sketch_dialog import SketchDialog


# (字段, 显示名, 滑杆下限, 上限, 默认, 数值缩放, 显示格式)
WB_SPECS = [
    ("temp", "色温", -100, 100, 0, 1.0, "int"),
    ("tint", "色调", -100, 100, 0, 1.0, "int"),
]
BASIC_SPECS = [
    ("exposure", "曝光", -300, 300, 0, 0.01, "ev"),
    ("contrast", "对比", -100, 100, 0, 1.0, "int"),
    ("highlights", "高光", -100, 100, 0, 1.0, "int"),
    ("shadows", "阴影", -100, 100, 0, 1.0, "int"),
    ("whites", "白色", -100, 100, 0, 1.0, "int"),
    ("blacks", "黑色", -100, 100, 0, 1.0, "int"),
]
COLOR_SPECS = [
    ("vibrance", "自然饱和", -100, 100, 0, 1.0, "int"),
    ("saturation", "饱和", -100, 100, 0, 1.0, "int"),
    ("skin_protect", "肤色保护", 0, 100, 0, 1.0, "int"),
]
DETAIL_SPECS = [
    ("dehaze", "除雾", -100, 100, 0, 1.0, "int"),
    ("clarity", "清晰度", 0, 100, 0, 1.0, "int"),
    ("sharpen", "锐化", 0, 100, 0, 1.0, "int"),
    ("denoise_luma", "亮度降噪", 0, 100, 0, 1.0, "int"),
    ("denoise_chroma", "色噪降噪", 0, 100, 0, 1.0, "int"),
]
AI_SPECS = [
    ("ai_lowlight", "低光增强", 0, 100, 0, 1.0, "int"),
    ("local_boost", "局部曝光", 0, 100, 0, 1.0, "int"),
    ("subject_pop", "主体突出", 0, 100, 0, 1.0, "int"),
]
BEAUTY_SPECS = [
    ("whiten", "美白", 0, 100, 0, 1.0, "int"),
    ("smooth_skin", "柔肤", 0, 100, 0, 1.0, "int"),
]
ROT_SPEC = ("rotation", "旋转", -1500, 1500, 0, 0.01, "deg")


class MainWindow(QMainWindow):
    def __init__(self, styles_root: Path):
        super().__init__()
        self.setWindowTitle("Z30 修图工作台")
        self.resize(1500, 900)
        self.setMinimumSize(1080, 640)
        self.setStyleSheet(QSS)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.styles_root = styles_root
        self.registry = StyleRegistry(styles_root)

        self.files: list[Path] = []
        self.items: dict[int, dict] = {}       # index → {path, score, blurry, issues, meta, flag, rating}
        self.marked: set[int] = set()          # 已标记的废片 index（兼容旧的 reject 旗标）
        self.adjusts: dict[int, AdjustParams] = {}
        self.current_index: Optional[int] = None
        self.input_dir: Optional[Path] = None

        self._syncing = False
        self._rows: dict[str, SliderRow] = {}
        self._specs: dict[str, tuple] = {}

        # 撤销 / 重做（只记录色调参数，几何与预设各自独立）
        self._history: list[tuple[int, AdjustParams]] = []
        self._redo_stack: list[tuple[int, AdjustParams]] = []

        # 渲染调度
        self._state_gen = 0
        self._final_shown = -1
        self._view_dirty = True
        self._draft_size = 1000
        self._full_size = 1700

        self.scan_worker: Optional[ScanWorker] = None
        self._scan_append = False                # 本次扫描是否为追加导入（不触发自动排序）
        self.export_worker: Optional[ExportWorker] = None
        self._ai_worker: Optional[AISuggestWorker] = None
        self._ai_request_index: Optional[int] = None
        self._ai_style_map: dict[str, str] = {}
        self._ai_rank_worker: Optional[AIRankWorker] = None
        self._ai_command_worker: Optional[AICommandWorker] = None
        self._ai_batch_worker: Optional[AIBatchWorker] = None
        self._ai_tag_worker: Optional[AITagWorker] = None
        self._tag_filter: str = ""
        self._batch_reasons: list[str] = []
        self.mode = "gallery"     # "gallery" 图库挑选 / "develop" 单张修图

        self._preview_timer = QTimer()
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(
            lambda: self._submit_render(want_draft=True, want_final=False))

        self._final_timer = QTimer()
        self._final_timer.setSingleShot(True)
        self._final_timer.timeout.connect(
            lambda: self._submit_render(want_draft=False, want_final=True))

        # 渲染进度浮层：延迟显示（避免缓存命中的快渲染闪烁）+ 看门狗（异常卡住时收起）
        self._overlay_show_timer = QTimer()
        self._overlay_show_timer.setSingleShot(True)
        self._overlay_show_timer.timeout.connect(self._show_render_overlay)
        self._overlay_watchdog = QTimer()
        self._overlay_watchdog.setSingleShot(True)
        self._overlay_watchdog.timeout.connect(self._hide_render_overlay)
        self._overlay_token = -1

        self._build_ui()
        self._install_shortcuts()

        # 常驻预览线程：避免每次改参数都新建线程 / 阻塞等待
        self.preview_service = PreviewWorker(self.registry)
        self.preview_service.draft_ready.connect(self._on_draft_ready)
        self.preview_service.preview_ready.connect(self._on_preview_ready)
        self.preview_service.stats.connect(self._on_render_stats)
        self.preview_service.render_progress.connect(self._on_render_progress)
        self.preview_service.start()

    # ============================================================
    # UI 构建
    # ============================================================

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_toolbar())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.left_panel = self._build_left_panel()
        self.right_panel = self._build_right_panel()
        body.addWidget(self.left_panel)
        body.addWidget(self._build_center(), 1)
        body.addWidget(self.right_panel)

        host = QWidget()
        host.setLayout(body)
        root.addWidget(host, 1)

        self.filmstrip_frame = self._build_filmstrip()
        root.addWidget(self.filmstrip_frame)
        root.addWidget(self._build_statusbar())

        # 按初始模式（图库）应用面板显隐
        self._apply_mode_visibility()

    # ---------------- 顶部工具栏 ----------------

    def _tool_btn(self, text: str, tip: str, slot, obj: str = "ToolBtn",
                  checkable: bool = False) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName(obj)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setToolTip(tip)
        if checkable:
            btn.setCheckable(True)
            btn.toggled.connect(slot)
        else:
            btn.clicked.connect(lambda: slot())
        return btn

    @staticmethod
    def _sep() -> QFrame:
        line = QFrame()
        line.setObjectName("ToolSep")
        line.setFixedWidth(1)
        line.setFixedHeight(22)
        return line

    # ---------------- 菜单按钮（导入 / AI 功能集合） ----------------

    @staticmethod
    def _menu_action(menu: QMenu, text: str, tip: str, slot,
                     shortcut: str = "") -> QAction:
        act = QAction(text, menu)
        act.setToolTip(tip)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(lambda: slot())
        menu.addAction(act)
        return act

    def _build_import_menu(self):
        menu = QMenu(self.open_btn)
        self._menu_action(menu, "📁 打开文件夹…   (Ctrl+O)", "选择 NEF 所在目录",
                          self._choose_folder)
        menu.addSeparator()
        self._menu_action(menu, "🖼 导入文件…   (Ctrl+I)",
                          "选择一张或多张照片导入（可重复导入，追加到列表）",
                          self._choose_files)
        self.open_btn.setMenu(menu)

    def _show_import_menu(self):
        menu = self.open_btn.menu()
        if menu is not None:
            menu.exec(self.open_btn.mapToGlobal(self.open_btn.rect().bottomLeft()))

    def _build_toolbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TopBar")

        outer = QVBoxLayout(bar)
        outer.setContentsMargins(14, 8, 14, 8)
        outer.setSpacing(6)

        # ---- 第一行（共用）：模式 / 导入 / 各模式核心能力 / 设置 ----
        row1 = QHBoxLayout()
        row1.setSpacing(7)

        title = QVBoxLayout()
        title.setSpacing(0)
        t1 = QLabel("Z30")
        t1.setObjectName("AppTitle")
        t2 = QLabel("RAW 修图工作台")
        t2.setObjectName("AppSubtitle")
        title.addWidget(t1)
        title.addWidget(t2)
        row1.addLayout(title)
        row1.addSpacing(10)

        # 模式切换（LR：图库 G / 修图 D）
        # 注意：不能用 _tool_btn(checkable=True)——它连的是 toggled，程序里
        # setChecked 也会触发并造成 _set_mode 互相递归；clicked 只响应用户点击。
        self.gallery_btn = QPushButton("图库 G")
        self.gallery_btn.setObjectName("ModeBtn")
        self.gallery_btn.setCheckable(True)
        self.gallery_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.gallery_btn.setToolTip("大网格浏览、旗标星级挑片（G）")
        self.gallery_btn.clicked.connect(lambda: self._set_mode("gallery"))
        self.mode_develop_btn = QPushButton("修图 D")
        self.mode_develop_btn.setObjectName("ModeBtn")
        self.mode_develop_btn.setCheckable(True)
        self.mode_develop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mode_develop_btn.setToolTip("单张精修：画布 + 参数面板（D）")
        self.mode_develop_btn.clicked.connect(lambda: self._set_mode("develop"))
        row1.addWidget(self.gallery_btn)
        row1.addWidget(self.mode_develop_btn)
        row1.addWidget(self._sep())

        self.open_btn = self._tool_btn(
            "导入 ▾", "打开文件夹或导入照片文件（Ctrl+O 文件夹 / Ctrl+I 文件）",
            self._show_import_menu)
        self._build_import_menu()
        row1.addWidget(self.open_btn)
        row1.addWidget(self._sep())

        # 图库模式专属：AI 选片 / AI 标签（挑片阶段的能力）
        self.rank_btn = self._tool_btn(
            "🎯 AI 选片", "AI 批量挑片排序：看懂内容，重排并给理由（DeepSeek）",
            self._ai_rank)
        self.tag_btn = self._tool_btn(
            "🏷 AI 标签", "AI 识别内容打标签，可搜索过滤（DeepSeek）",
            self._ai_tag)
        row1.addWidget(self.rank_btn)
        row1.addWidget(self.tag_btn)

        # 修图模式专属：一键修图 / AI 建议 / 指令 / 批量（修图阶段的能力）
        self.auto_btn = self._tool_btn(
            "⚡ 一键修图", "识别场景后自动给出曝光 / 白平衡 / 色彩 / 细节（A）",
            self._auto_develop, obj="PrimaryBtn")
        self.ai_btn = self._tool_btn(
            "✨ AI 建议", "让 AI 看懂画面，给出调色建议（DeepSeek）",
            self._ai_suggest)
        self.cmd_btn = self._tool_btn(
            "💬 指令修图", "用一句话描述怎么调，AI 直接出参数（DeepSeek）",
            self._ai_command)
        self.batch_btn = self._tool_btn(
            "🖨 批量修图", "对选中/全部照片逐个出 AI 建议并应用（DeepSeek）",
            self._ai_batch)
        row1.addWidget(self.auto_btn)
        row1.addWidget(self.ai_btn)
        row1.addWidget(self.cmd_btn)
        row1.addWidget(self.batch_btn)

        row1.addStretch(1)

        self.settings_btn = self._tool_btn("⚙", "AI 设置（API Key）",
                                           self._open_settings)
        self.settings_btn.setFixedWidth(32)
        row1.addWidget(self.settings_btn)
        outer.addLayout(row1)

        # ---- 第二行（图库）：排序 / 筛选 / 清理废片 ----
        self.gallery_bar = QWidget()
        gh = QHBoxLayout(self.gallery_bar)
        gh.setContentsMargins(0, 0, 0, 0)
        gh.setSpacing(7)

        sort_label = QLabel("排序")
        sort_label.setObjectName("HintText")
        gh.addWidget(sort_label)

        self.sort_combo = QComboBox()
        self.sort_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sort_combo.addItem("综合分", "overall")
        self.sort_combo.addItem("清晰度", "sharp")
        self.sort_combo.addItem("美学", "aesthetic")
        self.sort_combo.addItem("AI 推荐", "ai")
        self.sort_combo.setFixedWidth(104)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        gh.addWidget(self.sort_combo)

        self.blurry_only = QCheckBox("仅看糊片")
        self.blurry_only.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.blurry_only.stateChanged.connect(self._apply_filter)
        gh.addWidget(self.blurry_only)

        self.tag_search = QLineEdit()
        self.tag_search.setPlaceholderText("🔍 搜标签…")
        self.tag_search.setFixedWidth(160)
        self.tag_search.setClearButtonEnabled(True)
        self.tag_search.textChanged.connect(self._on_tag_search)
        gh.addWidget(self.tag_search)

        gh.addStretch(1)

        self.purge_btn = self._tool_btn("清理废片", "把标记的废片移入 _rejected 或删除",
                                       self._purge_marked)
        gh.addWidget(self.purge_btn)
        outer.addWidget(self.gallery_bar)

        # ---- 第二行（修图）：历史 / 对比 / 输出 ----
        self.develop_bar = QWidget()
        dh = QHBoxLayout(self.develop_bar)
        dh.setContentsMargins(0, 0, 0, 0)
        dh.setSpacing(7)

        self.undo_btn = self._tool_btn("↶", "撤销（Ctrl+Z）", self._undo)
        self.undo_btn.setFixedWidth(32)
        self.redo_btn = self._tool_btn("↷", "重做（Ctrl+Shift+Z）", self._redo)
        self.redo_btn.setFixedWidth(32)
        self.reset_btn = self._tool_btn("复位", "清除当前照片全部调整（Ctrl+R）",
                                        self._reset_adjust)
        dh.addWidget(self.undo_btn)
        dh.addWidget(self.redo_btn)
        dh.addWidget(self.reset_btn)

        dh.addWidget(self._sep())

        self.compare_btn = self._tool_btn("分屏对比", "左右分屏看前后差异（分隔线可拖动）",
                                         self._toggle_compare, checkable=True)
        dh.addWidget(self.compare_btn)

        self.sketch_btn = self._tool_btn(
            "✏️ 线稿上色", "把照片拆成线稿，再按对话要求重新上色（五步可调）",
            self._open_sketch, obj="HeroBtn")
        dh.addWidget(self.sketch_btn)

        self.export_btn = self._tool_btn("导出", "按当前预设与调整批量导出 JPEG（Ctrl+E）",
                                        self._start_export)
        dh.addWidget(self.export_btn)

        self.develop_btn = self._tool_btn("自动冲印", "交给 SpektraLab 冲印（胶片模拟）",
                                         self._open_develop)
        dh.addWidget(self.develop_btn)

        dh.addStretch(1)
        outer.addWidget(self.develop_bar)

        self._update_history_buttons()
        return bar

    # ---------------- 左侧：预设 ----------------

    def _build_left_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("SidePanel")
        panel.setFixedWidth(232)

        v = QVBoxLayout(panel)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(6)
        title = QLabel("预设")
        title.setObjectName("SideTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.original_btn = QPushButton("原片")
        self.original_btn.setObjectName("MiniBtn")
        self.original_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.original_btn.setToolTip("回到不套用预设")
        self.original_btn.clicked.connect(lambda: self.style_list.setCurrentRow(0))
        head.addWidget(self.original_btn)
        v.addLayout(head)

        self.style_list = QListWidget()
        self.style_list.setObjectName("StyleList")
        self.style_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.style_list.setUniformItemSizes(True)
        self.style_list.addItem(QListWidgetItem("原片（不套用）"))
        self.style_list.item(0).setData(Qt.ItemDataRole.UserRole, None)

        groups: dict[str, list] = {}
        for s in self.registry.list(kinds=("film",)):
            gname = getattr(s.film_params, "group", "胶片模拟")
            groups.setdefault(gname, []).append(s)
        for gname, styles in groups.items():
            header = QListWidgetItem(gname)
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setForeground(QColor("#756a55"))
            self.style_list.addItem(header)
            for s in styles:
                item = QListWidgetItem(f"   {s.display_name}")
                item.setData(Qt.ItemDataRole.UserRole, s.name)
                item.setToolTip(getattr(s.film_params, "note", ""))
                self.style_list.addItem(item)

        self.style_list.setCurrentRow(0)
        self.style_list.currentRowChanged.connect(self._on_style_changed)
        v.addWidget(self.style_list, 1)

        self.strength_row = SliderRow("强度", 0, 100, 100, "pct")
        self.strength_row.value_changed.connect(self._on_strength_changed)
        v.addWidget(self.strength_row)

        sync_btn = QPushButton("参数同步到全部")
        sync_btn.setObjectName("MiniBtn")
        sync_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sync_btn.setToolTip("把当前照片的调整参数复制给所有照片")
        sync_btn.clicked.connect(self._apply_adjust_all)
        v.addWidget(sync_btn)

        hint = QLabel("双击滑杆归零 · 拖动即时预览 · 停手出全清")
        hint.setObjectName("HintText")
        hint.setWordWrap(True)
        v.addWidget(hint)

        return panel

    # ---------------- 中间：画布 ----------------

    def _build_center(self) -> QWidget:
        """中间区域：图库页（大网格挑选）↔ 修图页（画布调参）堆栈切换。"""
        self.center_stack = QStackedWidget()
        self.center_stack.addWidget(self._build_gallery_page())    # index 0
        self.center_stack.addWidget(self._build_develop_page())    # index 1
        return self.center_stack

    # ---------------- 图库页：大网格 + 筛选条 ----------------

    def _build_gallery_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("CanvasArea")
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # 顶部筛选条（图库专用，LR Library 风格）
        bar = QFrame()
        bar.setObjectName("GalleryFilterBar")
        fh = QHBoxLayout(bar)
        fh.setContentsMargins(14, 6, 14, 6)
        fh.setSpacing(8)

        fl = QLabel("旗标")
        fl.setObjectName("HintText")
        fh.addWidget(fl)
        self.flag_filter = QComboBox()
        self.flag_filter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.flag_filter.addItem("全部", "all")
        self.flag_filter.addItem("仅留用 (P)", "pick")
        self.flag_filter.addItem("仅拒绝 (X)", "reject")
        self.flag_filter.addItem("未标记", "none")
        self.flag_filter.setFixedWidth(110)
        self.flag_filter.currentIndexChanged.connect(self._apply_filter)
        fh.addWidget(self.flag_filter)

        rl = QLabel("星级")
        rl.setObjectName("HintText")
        fh.addWidget(rl)
        self.rating_filter = QComboBox()
        self.rating_filter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rating_filter.addItem("全部", 0)
        self.rating_filter.addItem("★ 以上", 1)
        self.rating_filter.addItem("★★ 以上", 2)
        self.rating_filter.addItem("★★★ 以上", 3)
        self.rating_filter.addItem("★★★★ 以上", 4)
        self.rating_filter.addItem("★★★★★", 5)
        self.rating_filter.setFixedWidth(110)
        self.rating_filter.currentIndexChanged.connect(self._apply_filter)
        fh.addWidget(self.rating_filter)

        fh.addStretch(1)
        hint = QLabel("双击照片进入修图（D）· G 返回图库 · P/X/U 旗标 · 0-5 星级")
        hint.setObjectName("HintText")
        fh.addWidget(hint)
        v.addWidget(bar)

        # 空状态 + 大网格
        self.gallery_stack = QStackedWidget()
        empty = QLabel("打开文件夹，或点「导入 ▾」开始挑选\nCtrl+O 打开文件夹 · Ctrl+I 导入文件")
        empty.setObjectName("EmptyHint")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setWordWrap(True)
        self.gallery_stack.addWidget(empty)                      # index 0

        self.gallery_grid = ThumbnailGrid()
        self.gallery_grid.card_clicked.connect(self._on_card_clicked)
        self.gallery_grid.card_double_clicked.connect(self._on_gallery_double_clicked)
        self.gallery_grid.selection_changed.connect(self._on_selection_changed)
        self.gallery_stack.addWidget(self.gallery_grid)          # index 1
        v.addWidget(self.gallery_stack, 1)
        return page

    # ---------------- 修图页：画布（直方图 + 分屏对比） ----------------

    def _build_develop_page(self) -> QWidget:
        center = QWidget()
        center.setObjectName("CanvasArea")
        v = QVBoxLayout(center)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        canvas = QWidget()
        canvas.setObjectName("CanvasArea")
        grid = QGridLayout(canvas)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setSpacing(0)

        self.preview_image = ZoomImageLabel("打开文件夹，或点击下方缩略图开始")
        self.preview_image.setObjectName("PreviewImage")
        self.preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_image.setMinimumHeight(320)
        self.preview_image.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Expanding)
        self.preview_image.zoom_changed.connect(self._on_zoom_changed)
        self.preview_image.crop_selected.connect(self._on_crop_selected)
        grid.addWidget(self.preview_image, 0, 0)

        # 左上：场景 / AI 标签
        self.scene_badge = QLabel("")
        self.scene_badge.setObjectName("OverlayBadge")
        self.scene_badge.setVisible(False)
        grid.addWidget(self.scene_badge, 0, 0,
                       Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        # 右上：直方图浮层
        hist_card = QFrame()
        hist_card.setObjectName("HistCard")
        hist_card.setFixedWidth(238)
        hv = QVBoxLayout(hist_card)
        hv.setContentsMargins(8, 6, 8, 8)
        hv.setSpacing(4)
        hist_title = QLabel("直方图")
        hist_title.setObjectName("SideTitle")
        hv.addWidget(hist_title)
        self.histogram = HistogramView()
        hv.addWidget(self.histogram)
        grid.addWidget(hist_card, 0, 0,
                       Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)

        # 画布底部居中：渲染进度浮层（仅慢渲染时出现，命中缓存不闪）
        self.render_overlay = QFrame()
        self.render_overlay.setObjectName("RenderOverlay")
        self.render_overlay.setVisible(False)
        ov = QHBoxLayout(self.render_overlay)
        ov.setContentsMargins(12, 7, 12, 7)
        ov.setSpacing(10)
        self.render_stage_label = QLabel("渲染中…")
        self.render_stage_label.setObjectName("RenderStageLabel")
        ov.addWidget(self.render_stage_label)
        self.render_progress_bar = QProgressBar()
        self.render_progress_bar.setObjectName("RenderProgressBar")
        self.render_progress_bar.setRange(0, 100)
        self.render_progress_bar.setValue(0)
        self.render_progress_bar.setTextVisible(False)
        self.render_progress_bar.setFixedWidth(200)
        ov.addWidget(self.render_progress_bar)
        grid.addWidget(self.render_overlay, 0, 0,
                       Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)

        v.addWidget(canvas, 1)
        v.addWidget(self._build_zoom_bar())
        v.addWidget(self._build_info_bar())
        return center

    def _build_zoom_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("ZoomBar")
        zh = QHBoxLayout(bar)
        zh.setContentsMargins(14, 4, 14, 4)
        zh.setSpacing(8)

        self.zoom_badge = QLabel("适应窗口")
        self.zoom_badge.setObjectName("ZoomBadge")
        zh.addWidget(self.zoom_badge)

        self.render_badge = QLabel("")
        self.render_badge.setObjectName("RenderBadge")
        zh.addWidget(self.render_badge)

        zh.addStretch(1)

        hint = QLabel("滚轮缩放 · 按住 \\ 看原片 · Tab 隐藏面板 · P/X/U 旗标 · 0-5 星级")
        hint.setObjectName("HintText")
        zh.addWidget(hint)

        self.fit_btn = QPushButton("适应")
        self.fit_btn.setObjectName("MiniBtn")
        self.fit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fit_btn.clicked.connect(lambda: self.preview_image.set_fit())
        zh.addWidget(self.fit_btn)

        self.one_btn = QPushButton("1:1")
        self.one_btn.setObjectName("MiniBtn")
        self.one_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.one_btn.setToolTip("按原始像素看对焦（此时显示原片）")
        self.one_btn.clicked.connect(lambda: self.preview_image.zoom_100())
        zh.addWidget(self.one_btn)
        return bar

    def _build_info_bar(self) -> QWidget:
        info = QWidget()
        info.setObjectName("PreviewInfo")
        iv = QVBoxLayout(info)
        iv.setContentsMargins(16, 6, 16, 8)
        iv.setSpacing(2)

        self.preview_title = QLabel("")
        self.preview_title.setObjectName("PreviewTitle")
        iv.addWidget(self.preview_title)

        self.preview_meta = QLabel("")
        self.preview_meta.setObjectName("MetaText")
        self.preview_meta.setWordWrap(True)
        iv.addWidget(self.preview_meta)
        return info

    # ---------------- 右侧：参数面板 ----------------

    def _build_right_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("SidePanel")
        panel.setFixedWidth(330)

        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content.setObjectName("RightContent")
        v = QVBoxLayout(content)
        v.setContentsMargins(10, 10, 10, 12)
        v.setSpacing(8)

        v.addWidget(self._build_quick_card())
        v.addWidget(self._build_eval_card())
        v.addWidget(self._build_adjust_section("白平衡", WB_SPECS, expanded=True))
        v.addWidget(self._build_adjust_section("基本", BASIC_SPECS, expanded=True))
        v.addWidget(self._build_adjust_section("色彩", COLOR_SPECS, expanded=False))
        v.addWidget(self._build_curve_section())
        v.addWidget(self._build_adjust_section("细节", DETAIL_SPECS, expanded=False))
        v.addWidget(self._build_adjust_section("人像美化", BEAUTY_SPECS, expanded=False))
        v.addWidget(self._build_adjust_section("AI 增强", AI_SPECS, expanded=False))
        v.addWidget(self._build_geometry_section())

        self.mark_btn = QPushButton("标记为废片（空格）")
        self.mark_btn.setObjectName("MiniBtn")
        self.mark_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mark_btn.setEnabled(False)
        self.mark_btn.clicked.connect(self._toggle_mark)
        v.addWidget(self.mark_btn)

        v.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        return panel

    def _build_quick_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("QuickCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(12, 10, 12, 12)
        v.setSpacing(8)

        title = QLabel("一键修图")
        title.setObjectName("SideTitle")
        v.addWidget(title)

        self.auto_hero = QPushButton("⚡  一键修图")
        self.auto_hero.setObjectName("HeroBtn")
        self.auto_hero.setFixedHeight(40)
        self.auto_hero.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.auto_hero.setToolTip("识别场景（拍娃 / 扫街 / 风光 / 夜景…）后自动调参并配片（A）")
        self.auto_hero.clicked.connect(self._auto_develop)
        v.addWidget(self.auto_hero)

        self.scene_label = QLabel("适用：当前照片（可 Ctrl/Shift 多选批量）")
        self.scene_label.setObjectName("MetaText")
        self.scene_label.setWordWrap(True)
        v.addWidget(self.scene_label)

        hint = QLabel("先自动定调，再用下方分组微调；每个参数都可手动改。")
        hint.setObjectName("HintText")
        hint.setWordWrap(True)
        v.addWidget(hint)
        return card

    def _build_eval_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("EvalCard")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(12, 10, 12, 10)
        cv.setSpacing(4)

        title = QLabel("画面评估")
        title.setObjectName("SideTitle")
        cv.addWidget(title)

        self.aesthetic_label = QLabel("尚未评估")
        self.aesthetic_label.setObjectName("MetaText")
        self.aesthetic_label.setWordWrap(True)
        cv.addWidget(self.aesthetic_label)

        self.preview_issues = QLabel("")
        self.preview_issues.setObjectName("IssueText")
        self.preview_issues.setWordWrap(True)
        cv.addWidget(self.preview_issues)
        return card

    def _build_adjust_section(self, title: str, specs, expanded: bool) -> Section:
        sec = Section(title, expanded=expanded)
        keys: list[str] = []
        for key, label, lo, hi, default, scale, fmt in specs:
            row = SliderRow(label, lo, hi, default, fmt)
            row.value_changed.connect(lambda v, k=key: self._on_param_slider(k, v))
            row.editing_started.connect(self._push_history)
            row.editing_finished.connect(lambda: self._final_timer.start(0))
            sec.add_widget(row)
            self._rows[key] = row
            self._specs[key] = (lo, hi, default, scale, fmt)
            keys.append(key)
        sec.reset_requested.connect(lambda ks=tuple(keys): self._reset_keys(ks))
        return sec

    def _build_curve_section(self) -> Section:
        sec = Section("曲线", expanded=False)
        self.curve_editor = CurveEditor()
        self.curve_editor.editing_started.connect(self._push_history)
        self.curve_editor.curve_changed.connect(self._on_curve_changed)
        sec.add_widget(self.curve_editor)
        sec.reset_requested.connect(self._reset_curve)
        return sec

    def _build_geometry_section(self) -> Section:
        sec = Section("几何 / 裁切", expanded=False)

        self.rot_row = SliderRow("旋转", -1500, 1500, 0, "deg")
        self.rot_row.value_changed.connect(self._on_rotation_changed)
        self.rot_row.editing_started.connect(self._push_history)
        self.rot_row.editing_finished.connect(lambda: self._final_timer.start(0))
        sec.add_widget(self.rot_row)
        self._rows["rotation"] = self.rot_row
        self._specs["rotation"] = ROT_SPEC
        sec.set_reset_enabled(False)

        row = QWidget()
        rh = QHBoxLayout(row)
        rh.setContentsMargins(0, 4, 0, 2)
        rh.setSpacing(6)

        self.level_btn = QPushButton("自动水平")
        self.level_btn.setObjectName("MiniBtn")
        self.level_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.level_btn.clicked.connect(self._auto_level)
        rh.addWidget(self.level_btn)

        self.crop_btn = QPushButton("框选裁切")
        self.crop_btn.setObjectName("MiniBtn")
        self.crop_btn.setCheckable(True)
        self.crop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.crop_btn.clicked.connect(self._toggle_crop_mode)
        rh.addWidget(self.crop_btn)

        self.crop_clear_btn = QPushButton("清除裁切")
        self.crop_clear_btn.setObjectName("MiniBtn")
        self.crop_clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.crop_clear_btn.clicked.connect(self._clear_crop)
        rh.addWidget(self.crop_clear_btn)
        rh.addStretch(1)
        sec.add_widget(row)

        ratio_row = QWidget()
        rr = QHBoxLayout(ratio_row)
        rr.setContentsMargins(0, 2, 0, 2)
        rr.setSpacing(6)
        lbl = QLabel("比例")
        lbl.setObjectName("ParamName")
        lbl.setFixedWidth(56)
        rr.addWidget(lbl)

        self.crop_combo = QComboBox()
        self.crop_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.crop_combo.addItem("不裁切", "")
        for k in ("1:1", "4:3", "3:4", "16:9", "3:2", "2:3"):
            self.crop_combo.addItem(f"裁切 {k}", k)
        self.crop_combo.currentIndexChanged.connect(self._on_crop_ratio_changed)
        rr.addWidget(self.crop_combo, 1)
        sec.add_widget(ratio_row)
        return sec

    # ---------------- 底部：胶片条 ----------------

    def _build_filmstrip(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("FilmStrip")
        bar.setFixedHeight(134)

        v = QVBoxLayout(bar)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.grid = FilmstripView()
        self.grid.card_clicked.connect(self._on_card_clicked)
        self.grid.selection_changed.connect(self._on_selection_changed)
        self.grid.navigate_requested.connect(self._navigate)
        self.grid.order_changed.connect(self._on_filmstrip_order_changed)
        self.grid.remove_requested.connect(self._remove_indices)
        v.addWidget(self.grid)
        return bar

    def _on_filmstrip_order_changed(self):
        """胶片条拖拽排序后，把顺序镜像到图库网格，两个视图保持一致。"""
        if hasattr(self, "gallery_grid"):
            self.gallery_grid.reorder(list(self.grid._order))
        self._update_status_summary()

    def _build_statusbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("StatusBar")
        bar.setFixedHeight(30)

        layout = QHBoxLayout(bar)
        layout.setContentsMargins(16, 4, 16, 4)
        layout.setSpacing(14)

        self.status_text = QLabel("就绪 · 点击「打开文件夹」选择 NEF 所在目录")
        self.status_text.setObjectName("StatusText")
        layout.addWidget(self.status_text, 1)

        self.mark_status = QLabel("")
        self.mark_status.setObjectName("StatusText")
        layout.addWidget(self.mark_status)

        self.progress = QProgressBar()
        self.progress.setFixedWidth(220)
        self.progress.setVisible(False)
        layout.addWidget(self.progress)
        return bar

    def _install_shortcuts(self):
        def sc(key, slot):
            s = QShortcut(QKeySequence(key), self)
            s.setContext(Qt.ShortcutContext.WindowShortcut)
            s.activated.connect(slot)
            return s

        self._sc_left = sc(Qt.Key.Key_Left, lambda: self._navigate(-1))
        self._sc_right = sc(Qt.Key.Key_Right, lambda: self._navigate(1))
        self._sc_space = sc(Qt.Key.Key_Space, self._toggle_mark)
        self._sc_delete = sc(Qt.Key.Key_Delete, self._on_delete_key)
        self._sc_undo = sc("Ctrl+Z", self._undo)
        self._sc_redo = sc("Ctrl+Shift+Z", self._redo)
        self._sc_redo2 = sc("Ctrl+Y", self._redo)
        self._sc_reset = sc("Ctrl+R", self._reset_adjust)
        self._sc_open = sc("Ctrl+O", self._choose_folder)
        self._sc_import = sc("Ctrl+I", self._choose_files)
        self._sc_auto = sc("A", self._auto_develop)
        self._sc_export = sc("Ctrl+E", self._start_export)

        # 缩放：Ctrl+0 适应窗口 / Ctrl+1 1:1（裸按键 0-5 留给星级）
        self._sc_fit = sc("Ctrl+0", lambda: self.preview_image.set_fit())
        self._sc_one = sc("Ctrl+1", lambda: self.preview_image.zoom_100())

        # 旗标：P=Pick  /  X=Reject  /  U=清除
        self._sc_pick = sc("P", lambda: self._set_flag("pick"))
        self._sc_reject = sc("X", lambda: self._set_flag("reject"))
        self._sc_clear_flag = sc("U", lambda: self._set_flag(None))

        # 星级：0=清除 / 1-5=星级
        self._sc_star = [
            sc(Qt.Key.Key_0, lambda: self._set_rating(0)),
            sc(Qt.Key.Key_1, lambda: self._set_rating(1)),
            sc(Qt.Key.Key_2, lambda: self._set_rating(2)),
            sc(Qt.Key.Key_3, lambda: self._set_rating(3)),
            sc(Qt.Key.Key_4, lambda: self._set_rating(4)),
            sc(Qt.Key.Key_5, lambda: self._set_rating(5)),
        ]

        # Tab 隐藏/显示左右面板（全画面预览）
        self._sc_tab = sc(Qt.Key.Key_Tab, self._toggle_panels)

        # 模式切换：G=图库 / D=修图
        self._sc_gallery = sc("G", lambda: self._set_mode("gallery"))
        self._sc_develop = sc("D", lambda: self._set_mode("develop"))

    # ---------------- 键盘：按住 \ 看原片 ----------------

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Backslash and not event.isAutoRepeat():
            self.preview_image.set_compare(True)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Backslash and not event.isAutoRepeat():
            self.preview_image.set_compare(False)
            event.accept()
            return
        super().keyReleaseEvent(event)

    # ============================================================
    # 文件夹加载与扫描
    # ============================================================

    def _choose_folder(self):
        start = str(self.input_dir) if self.input_dir else str(Path.home() / "Pictures")
        folder = QFileDialog.getExistingDirectory(self, "选择照片文件夹", start)
        if folder:
            self.load_folder(Path(folder))

    def _choose_files(self):
        """导入一张或多张照片文件，追加到当前列表（支持继续导入，不清空已有）。"""
        start = str(self.input_dir) if self.input_dir else str(Path.home() / "Pictures")
        exts = " ".join(f"*{e}" for e in sorted(SUPPORTED_EXT))
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择要导入的照片", start, f"照片文件（{exts}）")
        if files:
            self.load_files([Path(f) for f in files], append=True)

    def _stop_ai_workers(self, wait_ms: int = 0):
        """切换文件夹或关窗时停止后台 AI 线程，避免继续消耗 API 额度。

        wait_ms>0 时等待线程退出（关窗用）；否则只置停止标志立即返回。
        """
        for name in ("_ai_worker", "_ai_rank_worker", "_ai_command_worker",
                     "_ai_batch_worker", "_ai_tag_worker", "auto_worker"):
            w = getattr(self, name, None)
            if w is not None and w.isRunning():
                try:
                    w.stop()
                    if wait_ms:
                        w.wait(wait_ms)
                except Exception:
                    pass

    def load_folder(self, folder: Path):
        files = sorted(
            p for p in folder.rglob("*")
            if p.suffix.lower() in SUPPORTED_EXT and p.is_file()
            and "_rejected" not in p.parts and "_enhanced" not in p.parts
            and "_sketch" not in p.parts
        )
        if not files:
            QMessageBox.information(self, "没有照片",
                                    "该目录下未找到可识别的照片文件（支持 RAW 与 JPG）。")
            return
        self.input_dir = folder
        self.load_files(files, append=False)

    def load_files(self, files: list[Path], append: bool = False):
        """加载一组照片。append=False 清空重建；append=True 追加（继续导入，不清空已有）。"""
        self._stop_ai_workers()          # 导入前停掉后台 AI，防止旧批次继续跑
        # 停掉上一次可能仍在运行的扫描，避免旧回调把缩略图/分数写到新卡片上
        if self.scan_worker is not None and self.scan_worker.isRunning():
            self.scan_worker.stop()
            self.scan_worker.wait(800)

        if append:
            # 继续导入：跳过已在列表中的文件，index 从现有最大值之后延续
            existing = {it["path"] for it in self.items.values()}
            files = [p for p in files if p not in existing]
            if not files:
                self.status_text.setText("所选照片已在列表中，无新增。")
                return
            base_index = (max(self.items.keys()) + 1) if self.items else 0
            if self.input_dir is None:
                self.input_dir = files[0].parent
        else:
            base_index = 0
            self.items.clear()
            self.marked.clear()
            self.adjusts.clear()
            self._history.clear()
            self._redo_stack.clear()
            self.current_index = None
            self._tag_filter = ""
            if hasattr(self, "tag_search"):
                self.tag_search.blockSignals(True)
                self.tag_search.clear()
                self.tag_search.blockSignals(False)
            # 重置排序与筛选，避免上一个文件夹的状态残留到新列表
            for combo in (getattr(self, "flag_filter", None),
                          getattr(self, "rating_filter", None),
                          getattr(self, "sort_combo", None)):
                if combo is not None:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(0)
                    combo.blockSignals(False)
            if hasattr(self, "blurry_only"):
                self.blurry_only.blockSignals(True)
                self.blurry_only.setChecked(False)
                self.blurry_only.blockSignals(False)
            self.grid.clear()
            self.gallery_grid.clear()
            self.files = []

        self._state_gen += 1
        self._scan_gen = self._state_gen   # 扫描世代号：回调据此丢弃旧扫描的过期结果
        self._scan_append = append
        self._view_dirty = True

        if not append:
            self._clear_preview()
            self.preview_image.setText("正在扫描…")
            self.mark_status.setText("")
            self.mark_btn.setEnabled(False)

        self.open_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, len(files))
        self.progress.setValue(0)
        prev = len(self.items)
        if append:
            self.status_text.setText(
                f"正在追加扫描 {len(files)} 张（列表已有 {prev} 张）…")
        else:
            self.status_text.setText(f"正在扫描 {len(files)} 张 RAW…")

        for i, f in enumerate(files):
            idx = base_index + i
            self.items[idx] = {"path": f, "score": None, "blurry": False,
                               "issues": [], "meta": {},
                               "flag": None, "rating": 0}
            for g in self._all_grids():
                g.add_card(idx, f.name)
        self._update_gallery_empty()

        self.files = [it["path"] for it in self.items.values()]
        self._update_history_buttons()

        self.scan_worker = ScanWorker(files, start_index=base_index)
        self.scan_worker.thumbnail_ready.connect(self._on_thumb_ready)
        self.scan_worker.progress.connect(self._on_scan_progress)
        self.scan_worker.finished_all.connect(self._on_scan_finished)
        self.scan_worker.start()

    def _on_thumb_ready(self, index, path, qimage, score, blurry, issues, meta):
        if self._state_gen != getattr(self, "_scan_gen", -1):
            return   # 已切换文件夹，丢弃过期扫描结果
        for g in self._all_grids():
            card = g._cards.get(index)
            if card is None:
                continue
            card.set_thumbnail(qimage)
            card.set_score(score, blurry, meta.get("aesthetic"), meta.get("overall"))
        self.items[index].update(score=score, blurry=blurry, issues=issues, meta=meta)

    def _on_scan_progress(self, done, total):
        if self._state_gen != getattr(self, "_scan_gen", -1):
            return
        self.progress.setValue(done)
        blurry = sum(1 for it in self.items.values() if it.get("blurry"))
        self.status_text.setText(f"正在扫描 {done}/{total} · 已发现 {blurry} 张疑似糊焦")

    def _on_scan_finished(self, done):
        if self._state_gen != getattr(self, "_scan_gen", -1):
            return   # 旧扫描提前结束，不能隐藏新扫描的进度条
        self.progress.setVisible(False)
        self.open_btn.setEnabled(True)
        self.export_btn.setEnabled(True)
        self.develop_btn.setEnabled(True)
        if not self._scan_append:
            self._sort_by_score()           # 全新扫描按分排序；追加导入保持原顺序
        self._update_status_summary()

    # ---------------- 排序 / 过滤 ----------------

    def _sort_value(self, it: dict) -> float:
        mode = self.sort_combo.currentData()
        meta = it.get("meta") or {}
        if mode == "sharp":
            return it.get("score") or 0.0
        if mode == "aesthetic":
            return meta.get("aesthetic") or 0.0
        if mode == "ai":
            # 排名 1 最好；取负使 reverse=True 时排名靠前的排前面，没排名的垫底
            return -(it.get("ai_rank") or 9999)
        return meta.get("overall") or 0.0

    def _sort_by_score(self):
        valid = [(i, it) for i, it in self.items.items() if it.get("score") is not None]
        if not valid:
            return
        valid.sort(key=lambda x: self._sort_value(x[1]), reverse=True)
        order = [i for i, _ in valid]
        for g in self._all_grids():
            g.reorder(order)

    def _on_sort_changed(self, _):
        if (self.sort_combo.currentData() == "ai"
                and not any(it.get("ai_rank") for it in self.items.values())):
            QMessageBox.information(
                self, "AI 推荐",
                "还没有 AI 排序结果。点工具栏「🎯 AI 选片」让 AI 帮你挑片排序。")
            return
        self._sort_by_score()

    def _apply_filter(self):
        only_blurry = self.blurry_only.isChecked()
        tag_q = (self._tag_filter or "").strip().lower()
        flag_sel = (self.flag_filter.currentData()
                    if hasattr(self, "flag_filter") else "all")
        min_rating = (self.rating_filter.currentData()
                      if hasattr(self, "rating_filter") else 0)
        for i, it in self.items.items():
            show = (not only_blurry) or it.get("blurry", False)
            if show and tag_q:
                tags = it.get("tags") or []
                hay = (" ".join(tags) + " " + str(it.get("path", ""))).lower()
                show = tag_q in hay
            if show and flag_sel == "pick":
                show = it.get("flag") == "pick"
            elif show and flag_sel == "reject":
                show = it.get("flag") == "reject"
            elif show and flag_sel == "none":
                show = not it.get("flag")
            if show and min_rating:
                show = (it.get("rating") or 0) >= min_rating
            for g in self._all_grids():
                card = g._cards.get(i)
                if card is not None:
                    card.setVisible(show)

    # ============================================================
    # 选择 / 预览调度
    # ============================================================

    def _on_selection_changed(self, _indices):
        sel = self._active_grid().selected_indices()
        if sel:
            all_marked = all(i in self.marked for i in sel)
            self.mark_btn.setText("取消标记（空格）" if all_marked
                                  else f"标记 {len(sel)} 张为废片（空格）")
        self.mark_btn.setEnabled(bool(sel))

    def _on_card_clicked(self, index: int):
        self.current_index = index
        self._view_dirty = True
        self._sync_adjust_panel()
        self._update_preview_meta(self.items.get(index) or {})
        self._schedule_preview(delay_draft=0, delay_final=280)

    def _on_style_changed(self, _row):
        if self._syncing or self.current_index is None:
            return
        self._schedule_preview(delay_draft=0)

    def _on_strength_changed(self, value: int):
        if self.current_index is None:
            return
        self._schedule_preview()

    def _current_style(self) -> Optional[str]:
        item = self.style_list.currentItem() if hasattr(self, "style_list") else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _style_display(self) -> str:
        item = self.style_list.currentItem() if hasattr(self, "style_list") else None
        return item.text().strip() if item is not None else "原片"

    def _find_style_row(self, name: str) -> int:
        for i in range(self.style_list.count()):
            if self.style_list.item(i).data(Qt.ItemDataRole.UserRole) == name:
                return i
        return -1

    # ---------------- 渲染调度 ----------------

    def _schedule_preview(self, delay_draft: int = 70, delay_final: int = 430):
        """参数变了：立即排一次草稿，停手后出全清"""
        if self.current_index is None:
            return
        self._state_gen += 1
        self._preview_timer.start(delay_draft)
        self._final_timer.start(delay_final)

    def _submit_render(self, want_draft: bool, want_final: bool,
                       ignore_crop: bool = False):
        if self.current_index is None:
            return
        it = self.items.get(self.current_index)
        if not it:
            return

        self._begin_render_feedback(self._state_gen)

        adjust = self._current_adjust()
        if ignore_crop:
            adjust = adjust.copy()
            adjust.crop = None
            adjust.crop_ratio = ""

        self.preview_service.submit(RenderJob(
            token=self._state_gen,
            path=it["path"],
            style=self._current_style(),
            strength=self.strength_row.value() / 100.0,
            adjust=adjust,
            draft_size=self._draft_size,
            full_size=self._full_size,
            want_draft=want_draft,
            want_final=want_final,
        ))

    def _on_render_stats(self, path: str, elapsed_ms: int, cached: bool):
        self.render_badge.setText(
            f"渲染 {elapsed_ms} ms" + ("（缓存）" if cached else ""))

    # ---- 渲染进度浮层 ----

    def _begin_render_feedback(self, token: int):
        """提交渲染时复位进度；延迟 100ms 显示，命中缓存的快渲染不会闪"""
        self._overlay_token = token
        self.render_stage_label.setText("渲染中…")
        self.render_progress_bar.setValue(0)
        if not self.render_overlay.isVisible():
            self._overlay_show_timer.start(100)

    def _show_render_overlay(self):
        if self._overlay_token != self._state_gen:
            return
        self.render_overlay.setVisible(True)
        self._overlay_watchdog.start(2000)

    def _on_render_progress(self, token: int, pct: int, text: str):
        if token != self._state_gen:
            return                       # 过期任务（被新参数覆盖），忽略
        self._overlay_token = token
        if text:
            self.render_stage_label.setText(text)
        self.render_progress_bar.setValue(pct)
        if self.render_overlay.isVisible():
            self._overlay_watchdog.start(2000)   # 有进展就喂狗
        elif not self._overlay_show_timer.isActive():
            self._overlay_show_timer.start(100)
        if pct >= 100:
            self._hide_render_overlay()          # 全清完成，立即收起

    def _hide_render_overlay(self):
        self._overlay_show_timer.stop()
        self._overlay_watchdog.stop()
        if self.render_overlay.isVisible():
            self.render_overlay.setVisible(False)

    def _on_draft_ready(self, token, path, styled, original, is_styled, hist):
        if token != self._state_gen or self._final_shown == token:
            return
        self._show_image(path, styled, original, hist)

    def _on_preview_ready(self, token, path, styled, original, is_styled, hist):
        if token != self._state_gen:
            return
        self._final_shown = token
        self._preview_timer.stop()
        self._hide_render_overlay()
        self._show_image(path, styled, original, hist)

    def _show_image(self, path, styled, original, hist):
        if self.current_index is None:
            return
        it = self.items.get(self.current_index)
        if not it or str(it["path"]) != path:
            return
        if styled.isNull():
            self.preview_image.clear_images()
            self.preview_image.setText("预览加载失败")
            return

        keep_view = not self._view_dirty
        self.preview_image.set_images(styled, original, keep_view=keep_view)
        self._view_dirty = False
        if hist:
            self.histogram.set_data(hist)

    def _clear_preview(self):
        self._hide_render_overlay()
        self.preview_image.clear_images()
        self.preview_image.setText("打开文件夹，或点击下方缩略图开始")
        self.preview_title.setText("")
        self.preview_meta.setText("")
        self.preview_issues.setText("")
        self.aesthetic_label.setText("尚未评估")
        self.zoom_badge.setText("适应窗口")
        self.render_badge.setText("")
        self.scene_badge.setVisible(False)
        self.histogram.clear()

    def _update_preview_meta(self, it: dict):
        if not it:
            return
        path: Path = it["path"]
        meta = it.get("meta") or {}
        self.preview_title.setText(path.name)

        parts: list[str] = []
        if meta.get("width"):
            parts.append(f"{meta['width']}×{meta['height']}")
        if meta.get("iso"):
            parts.append(f"ISO {meta['iso']}")
        if meta.get("shutter"):
            parts.append(f"{meta['shutter']:.4f}s")
        if meta.get("f_number"):
            parts.append(f"f/{meta['f_number']}")
        if it.get("score") is not None:
            parts.append(f"清晰 {it['score']:.0f}")
        if meta.get("aesthetic") is not None:
            parts.append(f"美学 {meta['aesthetic']:.0f}")
        if meta.get("overall") is not None:
            parts.append(f"综合 {meta['overall']:.0f}")
        self.preview_meta.setText(" · ".join(parts))
        self.preview_issues.setText("；".join(it.get("issues") or []))

        aes_parts = meta.get("aesthetic_parts") or {}
        aes_lines = []
        if aes_parts:
            aes_lines.append(" · ".join(f"{k} {v:.0f}" for k, v in aes_parts.items()))
        notes = meta.get("aesthetic_notes") or []
        if notes:
            aes_lines.append("；".join(notes))
        self.aesthetic_label.setText("\n".join(aes_lines) if aes_lines
                                     else "尚无美学评估")

        # 画布左上角场景 / AI 标签
        badges: list[str] = []
        scene = meta.get("scene") or ""
        if scene:
            badges.append(scene)
        adj = self.adjusts.get(self.current_index) if self.current_index is not None else None
        if adj is not None:
            if adj.ai_lowlight:
                badges.append(f"AI 低光 {adj.ai_lowlight:.0f}")
            if adj.local_boost:
                badges.append(f"局部曝光 {adj.local_boost:.0f}")
            if adj.subject_pop:
                badges.append(f"主体突出 {adj.subject_pop:.0f}")
        self.scene_badge.setText("  ·  ".join(badges))
        self.scene_badge.setVisible(bool(badges))

    # ============================================================
    # 参数：滑块 / 曲线 / 复位 / 撤销
    # ============================================================

    def _current_adjust(self) -> AdjustParams:
        idx = self.current_index
        if idx is None:
            return AdjustParams()
        return self.adjusts.setdefault(idx, AdjustParams())

    def _on_param_slider(self, key: str, value: int):
        if self._syncing or self.current_index is None:
            return
        scale = self._specs[key][3]
        setattr(self._current_adjust(), key, value * scale)
        self._schedule_preview()

    def _on_rotation_changed(self, value: int):
        if self._syncing or self.current_index is None:
            return
        self._current_adjust().rotation = value / 100.0
        self._schedule_preview()

    def _on_curve_changed(self, curve):
        if self._syncing or self.current_index is None:
            return
        p = self._current_adjust()
        same = all(abs(a - b) <= 0.004 for a, b in zip(curve, DEFAULT_CURVE))
        p.curve = None if same else [float(v) for v in curve]
        self._schedule_preview()

    def _sync_adjust_panel(self):
        """切换照片 / 撤销后把参数回填到控件"""
        idx = self.current_index
        p = self.adjusts.get(idx) if idx is not None else None
        self._syncing = True
        for key, row in self._rows.items():
            scale = self._specs[key][3]
            val = getattr(p, key, 0.0) if p is not None else 0.0
            row.set_value(int(round(val / scale)) if scale else 0)
        self.curve_editor.set_curve(p.curve if (p and p.has_curve()) else DEFAULT_CURVE)

        ratio = getattr(p, "crop_ratio", "") if p is not None else ""
        pos = self.crop_combo.findData(ratio)
        self.crop_combo.setCurrentIndex(pos if pos >= 0 else 0)

        self.crop_btn.setChecked(False)
        self.crop_btn.setText("框选裁切")
        self._syncing = False
        self._update_history_buttons()

    def _reset_keys(self, keys):
        if self.current_index is None:
            return
        self._push_history()
        p = self._current_adjust()
        for key in keys:
            setattr(p, key, 0.0)
        self._sync_adjust_panel()
        self._schedule_preview(delay_draft=0)

    def _reset_curve(self):
        if self.current_index is None:
            return
        self._push_history()
        self._current_adjust().curve = None
        self._sync_adjust_panel()
        self._schedule_preview(delay_draft=0)

    def _reset_adjust(self):
        if self.current_index is None:
            return
        self._push_history()
        self.adjusts[self.current_index] = AdjustParams()
        self._sync_adjust_panel()
        self._schedule_preview(delay_draft=0)
        self.status_text.setText("已复位当前照片的全部调整")

    def _apply_adjust_all(self):
        if self.current_index is None:
            return
        self._push_history()
        src = self._current_adjust().copy()
        for i in self.items:
            self.adjusts[i] = src.copy()
        self.status_text.setText(f"已把当前调整参数应用到全部 {len(self.items)} 张")

    # ---- 撤销 / 重做 ----

    def _snapshot(self):
        idx = self.current_index
        if idx is None:
            return None
        p = self.adjusts.get(idx)
        return (idx, p.copy() if p is not None else AdjustParams())

    def _push_history(self):
        snap = self._snapshot()
        if snap is None:
            return
        if self._history and self._history[-1][0] == snap[0] \
                and self._history[-1][1] == snap[1]:
            return
        self._history.append(snap)
        if len(self._history) > 80:
            self._history.pop(0)
        self._redo_stack.clear()
        self._update_history_buttons()

    def _undo(self):
        if not self._history:
            return
        idx, params = self._history.pop()
        cur = self.adjusts.get(idx)
        self._redo_stack.append((idx, cur.copy() if cur is not None else AdjustParams()))
        self.adjusts[idx] = params
        if idx == self.current_index:
            self._sync_adjust_panel()
            self._schedule_preview(delay_draft=0)
        self._update_history_buttons()

    def _redo(self):
        if not self._redo_stack:
            return
        idx, params = self._redo_stack.pop()
        cur = self.adjusts.get(idx)
        self._history.append((idx, cur.copy() if cur is not None else AdjustParams()))
        self.adjusts[idx] = params
        if idx == self.current_index:
            self._sync_adjust_panel()
            self._schedule_preview(delay_draft=0)
        self._update_history_buttons()

    def _update_history_buttons(self):
        if not hasattr(self, "undo_btn"):
            return
        self.undo_btn.setEnabled(bool(self._history))
        self.redo_btn.setEnabled(bool(self._redo_stack))

    # ============================================================
    # 一键修图
    # ============================================================

    def _auto_develop(self):
        sel = self._active_grid().selected_indices()
        if not sel and self.current_index is not None:
            sel = [self.current_index]
        if not sel:
            QMessageBox.information(self, "一键修图",
                                    "请先在胶片条上点选照片（可 Ctrl/Shift 多选）。")
            return
        if len(sel) > 20:
            ans = QMessageBox.question(
                self, "一键修图",
                f"将对 {len(sel)} 张照片并行分析（多进程，界面不会卡住），是否继续？")
            if ans != QMessageBox.StandardButton.Yes:
                return

        tasks = []
        for i in sel:
            it = self.items.get(i)
            if not it:
                continue
            tasks.append((i, str(it["path"]), (it.get("meta") or {}).get("iso")))
        if not tasks:
            return

        self._push_history()
        self._auto_state = {"labels": [], "film": "", "total": len(tasks)}
        self.status_text.setText(f"一键修图：正在并行分析 {len(tasks)} 张…")
        self.progress.setVisible(True)
        self.progress.setRange(0, len(tasks))
        self.progress.setValue(0)

        self.auto_worker = AutoAdjustWorker(tasks)
        self.auto_worker.one_ready.connect(self._on_auto_one)
        self.auto_worker.progress.connect(lambda d, t: self.progress.setValue(d))
        self.auto_worker.finished_all.connect(self._on_auto_done)
        self.auto_worker.start()

    def _on_auto_one(self, index: int, res: dict):
        # 子进程把参数放在 params 里，外层还有场景 / 配片等元信息
        self.adjusts[index] = AdjustParams.from_dict(res.get("params") or {})
        it = self.items.get(index)
        if it:
            it.setdefault("meta", {})["scene"] = res.get("summary", "")
        state = getattr(self, "_auto_state", None)
        if state is not None:
            state["labels"].append(res.get("label", ""))
            if not state["film"]:
                state["film"] = res.get("film", "")

    def _on_auto_done(self, done: int):
        self.progress.setVisible(False)
        state = getattr(self, "_auto_state", {})
        film = state.get("film", "")
        if film:
            row = self._find_style_row(film)
            if row >= 0 and self.style_list.currentRow() != row:
                self._syncing = True
                self.style_list.setCurrentRow(row)
                self._syncing = False

        self._sync_adjust_panel()
        if self.current_index is not None:
            self._update_preview_meta(self.items.get(self.current_index) or {})
        self._schedule_preview(delay_draft=0)
        labels = state.get("labels") or []
        kinds = "/".join(sorted(set(labels))) if labels else "—"
        self.status_text.setText(
            f"一键修图：{done} 张 · 识别为 {kinds} · 配片 {film or '—'}")

    # ============================================================
    # AI 修图建议（DeepSeek 视觉模型）
    # ============================================================

    def _open_settings(self):
        AISettingsDialog(self).exec()

    def _open_sketch(self):
        """打开线稿工作台：当前照片 → 线稿 → 对话上色 → 风格化（分五步确认）。"""
        if self.current_index is None or self.current_index not in self.items:
            QMessageBox.information(self, "线稿上色",
                                    "先在胶片条或图库里选一张照片，再打开线稿工作台。")
            return
        path = self.items[self.current_index]["path"]
        SketchDialog(path, self).exec()

    def _film_style_map(self) -> tuple[list[str], dict[str, str]]:
        """返回 (可选风格显示名列表, 显示名→内部名映射)，供 AI 推荐并套用。"""
        styles = self.registry.list(kinds=("film",))
        names = [s.display_name for s in styles]
        mapping = {s.display_name: s.name for s in styles}
        return names, mapping

    def _ai_suggest(self):
        if self.current_index is None:
            QMessageBox.information(self, "AI 建议",
                                    "请先打开文件夹并点选一张照片。")
            return
        it = self.items.get(self.current_index)
        if not it:
            return

        api_key = ai_settings.get_api_key()
        if not api_key:
            ans = QMessageBox.question(
                self, "AI 建议",
                "还没有配置 DeepSeek API Key，是否现在去设置？")
            if ans == QMessageBox.StandardButton.Yes:
                self._open_settings()
            return
        if self._ai_worker is not None and self._ai_worker.isRunning():
            return

        self._ai_request_index = self.current_index
        available, self._ai_style_map = self._film_style_map()
        self.ai_btn.setEnabled(False)
        self.ai_btn.setText("✨ 分析中…")
        self.status_text.setText("AI 正在分析当前照片…")

        self._ai_worker = AISuggestWorker(
            it["path"], api_key, ai_settings.get_base_url(), available)
        self._ai_worker.finished.connect(self._on_ai_suggest_done)
        self._ai_worker.failed.connect(self._on_ai_failed)
        self._ai_worker.start()

    def _on_ai_suggest_done(self, result: dict):
        self.ai_btn.setEnabled(True)
        self.ai_btn.setText("✨ AI 建议")
        self.status_text.setText("")

        # 分析期间用户切了照片：不应用到错位的图上
        if self._ai_request_index != self.current_index:
            QMessageBox.information(self, "AI 建议",
                                    "分析完成，但你已切换到其他照片，未应用。")
            return

        params = result.get("params") or {}
        film = result.get("film") or ""
        if not params and not film:
            QMessageBox.information(
                self, "AI 建议",
                result.get("reason") or "AI 认为当前照片无需调整。")
            return

        dlg = AiSuggestDialog(result, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        self._push_history()
        idx = self.current_index
        self.adjusts[idx] = AdjustParams.from_dict(params)
        if film:
            name = self._ai_style_map.get(film)
            if name:
                row = self._find_style_row(name)
                if row >= 0 and self.style_list.currentRow() != row:
                    self._syncing = True
                    self.style_list.setCurrentRow(row)
                    self._syncing = False
        self._sync_adjust_panel()
        self._schedule_preview(delay_draft=0)
        self.status_text.setText("已应用 AI 建议（可撤销）")

    def _on_ai_failed(self, msg: str):
        self.ai_btn.setEnabled(True)
        self.ai_btn.setText("✨ AI 建议")
        self.status_text.setText("")
        QMessageBox.warning(self, "AI 建议失败", msg or "未知错误")

    # ---------------- AI 选片（批量排序） ----------------

    def _ai_rank(self):
        if not self.items:
            QMessageBox.information(self, "AI 选片", "请先打开文件夹。")
            return
        selected = self._active_grid().selected_indices()
        candidates = selected if len(selected) >= 2 else sorted(self.items.keys())
        if len(candidates) < 2:
            QMessageBox.information(self, "AI 选片", "至少需要 2 张照片才能排序。")
            return
        if len(candidates) > 120:
            QMessageBox.warning(self, "AI 选片", "一次最多排序 120 张，请先框选一部分。")
            return
        api_key = ai_settings.get_api_key()
        if not api_key:
            ans = QMessageBox.question(
                self, "AI 选片", "还没有配置 DeepSeek API Key，是否现在去设置？")
            if ans == QMessageBox.StandardButton.Yes:
                self._open_settings()
            return
        if self._ai_rank_worker is not None and self._ai_rank_worker.isRunning():
            return

        self.rank_btn.setEnabled(False)
        self.rank_btn.setText("🎯 分析中…")
        self.status_text.setText(f"AI 正在为 {len(candidates)} 张照片排序…")

        pairs = [(i, self.items[i]["path"]) for i in candidates]
        self._ai_rank_worker = AIRankWorker(
            pairs, api_key, ai_settings.get_base_url())
        self._ai_rank_worker.finished.connect(self._on_ai_rank_done)
        self._ai_rank_worker.failed.connect(self._on_ai_rank_failed)
        self._ai_rank_worker.start()

    def _on_ai_rank_done(self, ordered: list, reasons: dict):
        self.rank_btn.setEnabled(True)
        self.rank_btn.setText("🎯 AI 选片")
        self.status_text.setText("")

        for rank, idx in enumerate(ordered, start=1):
            if idx in self.items:
                self.items[idx]["ai_rank"] = rank
                self.items[idx]["ai_reason"] = reasons.get(idx, "")

        rank_map = {idx: self.items[idx]["ai_rank"]
                    for idx in ordered if idx in self.items}
        for g in self._all_grids():
            g.apply_ai_ranks(rank_map, reasons)
            g.reorder(ordered)

        self.sort_combo.blockSignals(True)
        ai_row = self.sort_combo.findData("ai")
        if ai_row >= 0:
            self.sort_combo.setCurrentIndex(ai_row)
        self.sort_combo.blockSignals(False)

        picks = []
        for idx in ordered[:15]:
            it = self.items.get(idx)
            if not it:
                continue
            picks.append((it.get("ai_rank", 0),
                          Path(it["path"]).name,
                          it.get("ai_reason", "")))
        AiRankResultDialog(picks, self).exec()
        self._update_status_summary()

    def _on_ai_rank_failed(self, msg: str):
        self.rank_btn.setEnabled(True)
        self.rank_btn.setText("🎯 AI 选片")
        self.status_text.setText("")
        QMessageBox.warning(self, "AI 选片失败", msg or "未知错误")

    # ---------------- AI 指令修图（单张 / 批量） ----------------

    def _on_tag_search(self, text: str):
        self._tag_filter = text
        self._apply_filter()

    def _ai_command(self):
        if not self.items:
            QMessageBox.information(self, "AI 指令修图", "请先打开文件夹。")
            return
        sel = self._active_grid().selected_indices()
        hint = f"当前已选中 {len(sel)} 张，可勾选批量执行。" if len(sel) >= 2 else ""
        dlg = AICommandDialog(hint, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        res = dlg.result()
        command = res["command"]
        if res["batch"]:
            self._start_batch(command)
            return
        if self.current_index is None:
            QMessageBox.information(self, "AI 指令修图", "请先点选一张照片。")
            return
        api_key = ai_settings.get_api_key()
        if not api_key:
            ans = QMessageBox.question(
                self, "AI 指令修图",
                "还没有配置 DeepSeek API Key，是否现在去设置？")
            if ans == QMessageBox.StandardButton.Yes:
                self._open_settings()
            return
        if self._ai_command_worker is not None and self._ai_command_worker.isRunning():
            return

        self._ai_request_index = self.current_index
        available, self._ai_style_map = self._film_style_map()
        self.cmd_btn.setEnabled(False)
        self.cmd_btn.setText("💬 执行中…")
        self.status_text.setText(f'AI 正在执行指令："{command}"')

        it = self.items[self.current_index]
        self._ai_command_worker = AICommandWorker(
            it["path"], command, api_key, ai_settings.get_base_url(), available)
        self._ai_command_worker.finished.connect(self._on_command_done)
        self._ai_command_worker.failed.connect(self._on_command_failed)
        self._ai_command_worker.start()

    def _on_command_done(self, result: dict):
        self.cmd_btn.setEnabled(True)
        self.cmd_btn.setText("💬 指令修图")
        self.status_text.setText("")
        if self._ai_request_index != self.current_index:
            QMessageBox.information(self, "AI 指令修图",
                                    "执行完成，但你已切换到其他照片，未应用。")
            return
        params = result.get("params") or {}
        film = result.get("film") or ""
        if not params and not film:
            QMessageBox.information(self, "AI 指令修图",
                                    result.get("reason") or "AI 未给出可应用的调整。")
            return
        self._push_history()
        self._apply_ai_result(self.current_index, params, film)
        reason = result.get("reason") or ""
        self.status_text.setText(
            "已应用指令（可撤销）" + (f"：{reason}" if reason else ""))

    def _on_command_failed(self, msg: str):
        self.cmd_btn.setEnabled(True)
        self.cmd_btn.setText("💬 指令修图")
        self.status_text.setText("")
        QMessageBox.warning(self, "AI 指令修图失败", msg or "未知错误")

    def _apply_ai_result(self, idx: int, params: dict, film: str):
        """把 AI 给出的参数 + 风格应用到指定照片（不 push 历史，由调用方决定）。"""
        self.adjusts[idx] = AdjustParams.from_dict(params)
        if film:
            name = self._ai_style_map.get(film)
            if name:
                row = self._find_style_row(name)
                if row >= 0:
                    self._syncing = True
                    self.style_list.setCurrentRow(row)
                    self._syncing = False
        if idx == self.current_index:
            self._sync_adjust_panel()
            self._schedule_preview(delay_draft=0)

    # ---------------- AI 批量修图 ----------------

    def _ai_batch(self):
        self._start_batch("")   # 空指令 = 每张自动出 AI 建议

    def _start_batch(self, command: str):
        if not self.items:
            QMessageBox.information(self, "AI 批量修图", "请先打开文件夹。")
            return
        sel = self._active_grid().selected_indices()
        candidates = sel if sel else sorted(self.items.keys())
        if len(candidates) < 2:
            QMessageBox.information(self, "AI 批量修图", "至少需要 2 张照片。")
            return
        if len(candidates) > 60:
            ans = QMessageBox.question(
                self, "AI 批量修图",
                f"将对 {len(candidates)} 张逐张调用 AI（较慢且消耗额度），确认继续？")
            if ans != QMessageBox.StandardButton.Yes:
                return
        api_key = ai_settings.get_api_key()
        if not api_key:
            ans = QMessageBox.question(
                self, "AI 批量修图",
                "还没有配置 DeepSeek API Key，是否现在去设置？")
            if ans == QMessageBox.StandardButton.Yes:
                self._open_settings()
            return
        if self._ai_batch_worker is not None and self._ai_batch_worker.isRunning():
            return

        available, self._ai_style_map = self._film_style_map()
        self._push_history()      # 整批可一次撤销（当前照片）
        self._batch_reasons: list[str] = []
        self.batch_btn.setEnabled(False)
        self.cmd_btn.setEnabled(False)
        self.batch_btn.setText("🖨 批量中…")
        self.status_text.setText(f"AI 批量修图：0 / {len(candidates)}")

        pairs = [(i, self.items[i]["path"]) for i in candidates]
        self._ai_batch_worker = AIBatchWorker(
            pairs, command, api_key, ai_settings.get_base_url(), available)
        self._ai_batch_worker.one_done.connect(self._on_batch_one)
        self._ai_batch_worker.progress.connect(self._on_batch_progress)
        self._ai_batch_worker.all_done.connect(self._on_batch_done)
        self._ai_batch_worker.start()

    def _on_batch_one(self, idx: int, result: dict):
        if idx not in self.items:
            return
        params = result.get("params") or {}
        film = result.get("film") or ""
        self._apply_ai_result(idx, params, film)
        reason = result.get("reason") or ""
        if reason:
            name = str(self.items[idx].get("path", "")).split("\\")[-1].split("/")[-1]
            self._batch_reasons.append(f"{name}：{reason}")

    def _on_batch_progress(self, done: int, total: int):
        self.status_text.setText(f"AI 批量修图：{done} / {total}")

    def _on_batch_done(self, applied: int, failed: int):
        self.batch_btn.setEnabled(True)
        self.cmd_btn.setEnabled(True)
        self.batch_btn.setText("🖨 批量修图")
        self._schedule_preview(delay_draft=0)
        msg = f"批量修图完成：成功 {applied} 张"
        if failed:
            msg += f"，失败 {failed} 张"
        if self._batch_reasons:
            preview = "\n".join(self._batch_reasons[:8])
            if len(self._batch_reasons) > 8:
                preview += f"\n…（共 {len(self._batch_reasons)} 条）"
            QMessageBox.information(self, "AI 批量修图", msg + "\n\n" + preview)
        else:
            self.status_text.setText(msg)
        self._update_status_summary()

    # ---------------- AI 智能标签 ----------------

    def _ai_tag(self):
        if not self.items:
            QMessageBox.information(self, "AI 标签", "请先打开文件夹。")
            return
        sel = self._active_grid().selected_indices()
        candidates = sel if sel else sorted(self.items.keys())
        if len(candidates) > 100:
            ans = QMessageBox.question(
                self, "AI 标签",
                f"将对 {len(candidates)} 张逐张打标签（较慢），确认继续？")
            if ans != QMessageBox.StandardButton.Yes:
                return
        api_key = ai_settings.get_api_key()
        if not api_key:
            ans = QMessageBox.question(
                self, "AI 标签",
                "还没有配置 DeepSeek API Key，是否现在去设置？")
            if ans == QMessageBox.StandardButton.Yes:
                self._open_settings()
            return
        if self._ai_tag_worker is not None and self._ai_tag_worker.isRunning():
            return

        self.tag_btn.setEnabled(False)
        self.tag_btn.setText("🏷 打标中…")
        self.status_text.setText(f"AI 打标签：0 / {len(candidates)}")

        pairs = [(i, self.items[i]["path"]) for i in candidates]
        self._ai_tag_worker = AITagWorker(
            pairs, api_key, ai_settings.get_base_url())
        self._ai_tag_worker.one_done.connect(self._on_tag_one)
        self._ai_tag_worker.progress.connect(self._on_tag_progress)
        self._ai_tag_worker.all_done.connect(self._on_tag_done)
        self._ai_tag_worker.start()

    def _on_tag_one(self, idx: int, tags: list, caption: str):
        it = self.items.get(idx)
        if it is None:
            return
        it["tags"] = list(tags)
        it["caption"] = caption
        for g in self._all_grids():
            g.apply_tags({idx: list(tags)}, {idx: caption})

    def _on_tag_progress(self, done: int, total: int):
        self.status_text.setText(f"AI 打标签：{done} / {total}")

    def _on_tag_done(self, applied: int, failed: int):
        self.tag_btn.setEnabled(True)
        self.tag_btn.setText("🏷 AI 标签")
        self._apply_filter()     # 让新标签立即可被搜索
        msg = f"打标完成：成功 {applied} 张"
        if failed:
            msg += f"，失败 {failed} 张"
        self.status_text.setText(msg + "。可在右上搜索框按标签过滤。")

    # ============================================================
    # 几何：旋转 / 裁切
    # ============================================================

    def _auto_level(self):
        if self.current_index is None:
            return
        it = self.items.get(self.current_index)
        if not it:
            return
        from ..adjust import estimate_tilt
        rgb = fast_decode(it["path"], 900)
        angle = estimate_tilt(rgb) if rgb is not None else 0.0
        self._push_history()
        self._current_adjust().rotation = angle
        self._sync_adjust_panel()
        self._schedule_preview(delay_draft=0)
        self.status_text.setText(f"自动水平：{angle:+.2f}°")

    def _on_crop_ratio_changed(self, _):
        if self._syncing or self.current_index is None:
            return
        p = self._current_adjust()
        p.crop = None
        p.crop_ratio = self.crop_combo.currentData() or ""
        self._schedule_preview(delay_draft=0)

    def _toggle_crop_mode(self, checked: bool):
        if self.current_index is None:
            self.crop_btn.setChecked(False)
            return
        if checked and self.compare_btn.isChecked():
            self.compare_btn.setChecked(False)
        self.preview_image.set_crop_mode(checked)
        self.crop_btn.setText("取消框选" if checked else "框选裁切")
        self._submit_render(want_draft=False, want_final=True, ignore_crop=checked)

    def _on_crop_selected(self, x: float, y: float, w: float, h: float):
        if self.current_index is None:
            return
        self._push_history()
        p = self._current_adjust()
        p.crop = [x, y, w, h]
        p.crop_ratio = ""
        self.crop_btn.setChecked(False)
        self.preview_image.set_crop_mode(False)
        self.crop_btn.setText("框选裁切")
        self._sync_adjust_panel()
        self._schedule_preview(delay_draft=0)

    def _clear_crop(self):
        if self.current_index is None:
            return
        self._push_history()
        p = self._current_adjust()
        p.crop = None
        p.crop_ratio = ""
        self._sync_adjust_panel()
        self._schedule_preview(delay_draft=0)

    # ============================================================
    # 视图：缩放 / 对比
    # ============================================================

    def _toggle_compare(self, on: bool):
        if on and self.crop_btn.isChecked():
            self.crop_btn.setChecked(False)
            self.preview_image.set_crop_mode(False)
        self.preview_image.set_split_compare(on)

    def _on_zoom_changed(self, scale: float, is_original: bool):
        if scale <= 0.0:
            self.zoom_badge.setText("适应窗口")
        else:
            self.zoom_badge.setText(f"缩放 {scale * 100:.0f}%"
                                    + ("（原片像素）" if is_original else ""))

    def _navigate(self, delta: int):
        g = self._active_grid()
        order = g.visible_order()
        if not order:
            return
        cur = self.current_index
        if cur in order:
            pos = order.index(cur) + delta
        else:
            pos = 0 if delta > 0 else len(order) - 1
        pos = max(0, min(len(order) - 1, pos))
        idx = order[pos]
        g.select_single(idx)
        self.current_index = idx
        self._view_dirty = True
        self._sync_adjust_panel()
        self._update_preview_meta(self.items.get(idx) or {})
        self._schedule_preview(delay_draft=0, delay_final=280)
        g.ensure_visible(idx)

    # ============================================================
    # 模式切换（图库 ↔ 修图，LR Library/Develop 逻辑）
    # ============================================================

    def _all_grids(self):
        """两个缩略图视图：修图模式底部胶片条 + 图库模式大网格。"""
        return (self.grid, self.gallery_grid)

    def _active_grid(self):
        return self.gallery_grid if self.mode == "gallery" else self.grid

    def _apply_mode_visibility(self):
        is_gallery = self.mode == "gallery"
        self.center_stack.setCurrentIndex(0 if is_gallery else 1)
        self.left_panel.setVisible(not is_gallery)
        self.right_panel.setVisible(not is_gallery)
        self.filmstrip_frame.setVisible(not is_gallery)
        self.gallery_btn.setChecked(is_gallery)
        self.mode_develop_btn.setChecked(not is_gallery)
        # 工具栏按模式重排（阶段三）：能力归位到所属模式
        self.gallery_bar.setVisible(is_gallery)
        self.develop_bar.setVisible(not is_gallery)
        for b in (self.rank_btn, self.tag_btn):
            b.setVisible(is_gallery)
        for b in (self.auto_btn, self.ai_btn, self.cmd_btn, self.batch_btn):
            b.setVisible(not is_gallery)

    def _set_mode(self, mode: str):
        mode = "gallery" if mode == "gallery" else "develop"
        if mode == self.mode:
            return
        src = self._active_grid()
        self.mode = mode
        self._apply_mode_visibility()
        # 选中状态同步到目标视图（多选 + 锚点一并带过去）
        dst = self._active_grid()
        if dst is not src:
            sel = src.selected_indices()
            if sel:
                dst.set_selection(sel, anchor=src.current_index())
            elif (self.current_index is not None
                  and self.current_index in dst._cards):
                dst.select_single(self.current_index)

    def _on_gallery_double_clicked(self, index: int):
        """图库双击 → 带着这张照片进入修图模式。"""
        self.current_index = index
        self._view_dirty = True
        self._sync_adjust_panel()
        self._update_preview_meta(self.items.get(index) or {})
        self._schedule_preview(delay_draft=0, delay_final=280)
        self._set_mode("develop")

    def _update_gallery_empty(self):
        """无照片时图库显示空状态提示。"""
        if hasattr(self, "gallery_stack"):
            self.gallery_stack.setCurrentIndex(1 if self.items else 0)

    # ============================================================
    # 旗标 / 星级（Lightroom 风格：P=Pick / X=Reject / U=清除 / 0-5=星级）
    # ============================================================

    def _selected_or_current(self) -> list[int]:
        sel = self._active_grid().selected_indices()
        if sel:
            return sel
        if self.current_index is not None:
            return [self.current_index]
        return []

    def _set_flag(self, flag):
        """批量设置选中照片的旗标（pick / reject / None）。"""
        sel = self._selected_or_current()
        if not sel:
            return
        for i in sel:
            it = self.items.get(i)
            if it is None:
                continue
            it["flag"] = flag
            # 同步维护 self.marked（reject ≈ 旧的"废片"）
            if flag == "reject":
                self.marked.add(i)
            else:
                self.marked.discard(i)
            for g in self._all_grids():
                card = g._cards.get(i)
                if card is None:
                    continue
                card.set_flag(flag)
                # reject 时保留既有 marked 徽章（兼容旧 UI）
                card.set_marked(flag == "reject")
        self._update_mark_status()

    def _set_rating(self, rating: int):
        """批量设置选中照片的星级（0=清除 / 1–5）。"""
        sel = self._selected_or_current()
        if not sel:
            return
        r = max(0, min(5, int(rating)))
        for i in sel:
            it = self.items.get(i)
            if it is None:
                continue
            it["rating"] = r
            for g in self._all_grids():
                card = g._cards.get(i)
                if card is not None:
                    card.set_rating(r)

    # ============================================================
    # Tab：隐藏 / 显示左右面板（全画面预览）
    # ============================================================

    def _toggle_panels(self):
        if self.mode != "develop":
            return   # 图库模式没有参数面板
        now_hidden = not self.left_panel.isVisible()
        self.left_panel.setVisible(now_hidden)
        self.right_panel.setVisible(now_hidden)

    # ============================================================
    # 废片标记 / 清理（兼容旧的空格键；同时触发 reject 旗标）
    # ============================================================

    def _toggle_mark(self):
        sel = self._active_grid().selected_indices()
        if not sel:
            sel = [self.current_index] if self.current_index is not None else []
        if not sel:
            return
        # toggle：全部 reject → 清除 ；否则 → 全部 reject
        any_clear = any(self.items.get(i, {}).get("flag") != "reject" for i in sel)
        self._set_flag("reject" if any_clear else None)
        self._on_selection_changed(None)

    def _update_mark_status(self):
        n = len(self.marked)
        self.mark_status.setText(f"已标记废片 {n} 张" if n else "")
        self.purge_btn.setText(f"清理废片（{n}）" if n else "清理废片")

    def _purge_marked(self):
        if not self.marked:
            QMessageBox.information(self, "清理废片",
                                    "当前没有标记废片。\n选中照片后按空格键即可标记。")
            return
        if self.export_worker is not None and self.export_worker.isRunning():
            QMessageBox.information(self, "请稍候", "正在导出，导出完成后再清理。")
            return

        n = len(self.marked)
        box = QMessageBox(self)
        box.setWindowTitle("清理废片")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"已标记 {n} 张废片，如何处理？")
        box.setInformativeText("移入 _rejected 可从文件系统找回；永久删除不可恢复。")
        move_btn = box.addButton("移入 _rejected", QMessageBox.ButtonRole.AcceptRole)
        del_btn = box.addButton("永久删除", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        clicked = box.clickedButton()
        if clicked not in (move_btn, del_btn):
            return
        do_move = clicked is move_btn

        rejected_dir = (self.input_dir or Path(".")) / "_rejected"
        errors: list[str] = []
        removed: list[int] = []
        for i in sorted(self.marked):
            it = self.items.get(i)
            if not it:
                continue
            p: Path = it["path"]
            try:
                if do_move:
                    rejected_dir.mkdir(parents=True, exist_ok=True)
                    dest = rejected_dir / p.name
                    k = 1
                    while dest.exists():
                        dest = rejected_dir / f"{p.stem}_{k}{p.suffix}"
                        k += 1
                    shutil.move(str(p), str(dest))
                else:
                    p.unlink()
                removed.append(i)
            except Exception as e:
                errors.append(f"{p.name}: {e}")

        for i in removed:
            self.items.pop(i, None)
            self.marked.discard(i)
            self.adjusts.pop(i, None)
        for g in self._all_grids():
            g.remove_cards(removed)
        self._update_gallery_empty()
        self.files = [it["path"] for it in self.items.values()]

        if self.current_index in removed:
            self.current_index = None
            self._clear_preview()

        self._update_mark_status()
        self._update_status_summary()
        if self.export_btn.isEnabled() and not self.items:
            self.export_btn.setEnabled(False)

        if errors:
            QMessageBox.warning(self, "部分文件处理失败",
                                "以下文件未能处理：\n" + "\n".join(errors[:10]))

    def _on_delete_key(self):
        """Delete 键：有选中则从列表移除选中；否则清理已标记废片。"""
        sel = self._active_grid().selected_indices()
        if sel:
            self._remove_indices(sel)
        else:
            self._purge_marked()

    def _remove_indices(self, indices):
        """从列表移除选中照片（不删除磁盘文件），供 Delete 键与右键菜单调用。"""
        indices = [i for i in indices if i in self.items]
        if not indices:
            return
        for i in indices:
            self.items.pop(i, None)
            self.marked.discard(i)
            self.adjusts.pop(i, None)
        for g in self._all_grids():
            g.remove_cards(indices)
        self._update_gallery_empty()
        self.files = [it["path"] for it in self.items.values()]

        if self.current_index not in self.items:
            remaining = self._active_grid().visible_order()
            if remaining:
                self.current_index = remaining[0]
                self._active_grid().select_single(self.current_index)
                self._view_dirty = True
                self._sync_adjust_panel()
                self._update_preview_meta(self.items.get(self.current_index) or {})
                self._schedule_preview(delay_draft=0, delay_final=280)
            else:
                self.current_index = None
                self._clear_preview()

        self._update_mark_status()
        self._update_status_summary()
        if not self.items:
            if self.export_btn.isEnabled():
                self.export_btn.setEnabled(False)
            if self.develop_btn.isEnabled():
                self.develop_btn.setEnabled(False)

    def _update_status_summary(self):
        total = len(self.items)
        blurry = sum(1 for it in self.items.values() if it.get("blurry"))
        self.status_text.setText(
            f"共 {total} 张 · 疑似糊焦 {blurry} 张 · 已标记 {len(self.marked)} 张"
            f" · A 一键修图 · ←/→ 切换 · 空格标记 · \\ 看原片"
        )

    # ============================================================
    # 自动冲印 / 批量导出
    # ============================================================

    def _open_develop(self):
        if self.scan_worker is not None and self.scan_worker.isRunning():
            QMessageBox.information(self, "正在扫描", "照片还在扫描中，扫描完成后即可冲印。")
            return
        indices = self._active_grid().selected_indices()
        if not indices:
            indices = [i for i in self._active_grid()._order if i in self.items]
        paths = [self.items[i]["path"] for i in indices
                 if i in self.items and i not in self.marked]
        if not paths:
            QMessageBox.information(self, "没有可冲印的照片",
                                    "请先扫描照片，或取消废片标记。")
            return

        dialog = DevelopDialog(self, paths, self.registry)
        dialog.exec()

    def _start_export(self):
        if self.export_worker is not None and self.export_worker.isRunning():
            return
        if self.scan_worker is not None and self.scan_worker.isRunning():
            QMessageBox.information(self, "正在扫描", "照片还在扫描中，扫描完成后即可导出。")
            return
        if not self.items or self.input_dir is None:
            QMessageBox.information(self, "没有照片", "请先打开并扫描照片文件夹。")
            return

        ordered = [i for i in self._active_grid()._order
                   if i in self.items and i not in self.marked]
        targets = [self.items[i]["path"] for i in ordered]
        if not targets:
            QMessageBox.information(self, "无可导出照片", "所有照片都被标记为废片了。")
            return

        style = self._current_style()
        style_name = self._style_display() if style else "原片"
        answer = QMessageBox.question(
            self, "批量导出",
            f"将按「{style_name}」导出 {len(targets)} 张 JPEG 到：\n"
            f"{self.input_dir / '_enhanced'}\n"
            f"（含各自的参数调整）\n\n是否继续？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        out_dir = self.input_dir / "_enhanced"
        strength = self.strength_row.value() / 100.0
        adjust_map = [self.adjusts.get(i) or AdjustParams() for i in ordered]
        self.export_worker = ExportWorker(
            targets, self.registry, style, strength, out_dir,
            adjust_map=adjust_map,
        )
        self.export_worker.progress.connect(self._on_export_progress)
        self.export_worker.finished_all.connect(self._on_export_finished)

        self.export_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, len(targets))
        self.progress.setValue(0)
        self.status_text.setText(f"正在导出 0/{len(targets)}…")
        self.export_worker.start()

    def _on_export_progress(self, done: int, total: int, name: str):
        self.progress.setValue(done)
        self.status_text.setText(f"正在导出 {done}/{total} · {name}")

    def _on_export_finished(self, done: int, failed: int, out_dir: str):
        self.progress.setVisible(False)
        self.export_btn.setEnabled(bool(self.items))
        msg = f"导出完成 · 成功 {done} 张"
        if failed:
            msg += f" · 失败 {failed} 张"
        msg += f" · 输出目录 {out_dir}"
        self.status_text.setText(msg)
        self._update_mark_status()
        QMessageBox.information(self, "导出完成", msg)

    def closeEvent(self, event):
        self._preview_timer.stop()
        self._final_timer.stop()
        self._overlay_show_timer.stop()
        self._overlay_watchdog.stop()
        if self.scan_worker is not None and self.scan_worker.isRunning():
            self.scan_worker.stop()
            self.scan_worker.wait(1000)
        self.preview_service.stop()
        self.preview_service.wait(1500)
        if self.export_worker is not None and self.export_worker.isRunning():
            self.export_worker.stop()
            self.export_worker.wait(1500)
        self._stop_ai_workers(1500)
        super().closeEvent(event)
