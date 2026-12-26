"""专业修图风主题：中性暗色 + 单一强调色（QSS 样式表）"""

# 配色（暗房相纸风：低饱和暖炭灰背景 + 琥珀金/砖红强调，复古但不干扰判色）
BG_ROOT = "#12110f"        # 根背景（暖炭黑）
BG_PANEL = "#1b1814"       # 面板（暖深褐灰）
BG_CARD = "#26211b"        # 卡片 / 输入控件
BG_HOVER = "#352e24"       # 悬停
BG_SUNKEN = "#0f0d0a"      # 凹陷区域（列表 / 画布底）
BORDER = "#3b3327"         # 边框（暖棕灰）
BORDER_SOFT = "#2b251b"    # 弱边框
ACCENT = "#d99a4a"         # 主强调（琥珀金）
ACCENT_2 = "#c4622f"       # 次强调（暗房砖红，仅用于渐变填充）
DANGER = "#f2555a"         # 危险 / 废片
WARN = "#efb03c"           # 警告
OK = "#54c98b"             # 正常
TEXT_MAIN = "#ece3d3"      # 主文字（暖白）
TEXT_SUB = "#a89a82"       # 次文字（暖灰）
TEXT_DIM = "#756a55"       # 弱文字（暖灰）

QSS = f"""
QWidget {{
    background-color: {BG_ROOT};
    color: {TEXT_MAIN};
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}}
QLabel {{ background: transparent; }}

/* ============ 顶部工具栏 ============ */
QFrame#TopBar {{
    background-color: {BG_PANEL};
    border-bottom: 1px solid {BORDER};
}}
QLabel#AppTitle {{
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 1px;
    color: {TEXT_MAIN};
}}
QLabel#AppSubtitle {{
    font-size: 10px;
    color: {TEXT_DIM};
    letter-spacing: 0.5px;
}}
QFrame#ToolSep {{
    background-color: {BORDER};
    max-width: 1px;
    min-width: 1px;
}}

/* ============ 按钮 ============ */
QPushButton {{
    background-color: {BG_CARD};
    color: {TEXT_MAIN};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {BG_HOVER};
    border-color: #4a4033;
}}
QPushButton:pressed {{
    background-color: #1a1712;
}}
QPushButton:disabled {{
    color: #5a5040;
    border-color: {BORDER_SOFT};
    background-color: #1a1712;
}}

QPushButton#PrimaryBtn {{
    background-color: {ACCENT};
    border: 1px solid {ACCENT};
    color: #1c1408;
    font-weight: 700;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: #e8b35c;
    border-color: #e8b35c;
}}
QPushButton#PrimaryBtn:pressed {{
    background-color: #c0823a;
}}

QPushButton#HeroBtn {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #c9893e, stop:1 #b5532f);
    border: 1px solid #d99a4a;
    border-radius: 8px;
    color: #1c1408;
    font-size: 14px;
    font-weight: 700;
    padding: 10px 16px;
}}
QPushButton#HeroBtn:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #e3a752, stop:1 #c86436);
}}
QPushButton#HeroBtn:disabled {{
    background: #1e1a14;
    color: #5a5040;
    border-color: {BORDER};
}}

QPushButton#ToolBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 11px;
    color: {TEXT_SUB};
}}
QPushButton#ToolBtn:hover {{
    background-color: {BG_HOVER};
    color: {TEXT_MAIN};
    border-color: {BORDER};
}}
QPushButton#ToolBtn:checked {{
    background-color: rgba(217, 154, 74, 0.18);
    border: 1px solid rgba(217, 154, 74, 0.55);
    color: {ACCENT};
}}
QPushButton#ToolBtn:disabled {{
    color: #524a3c;
    background: transparent;
}}

QPushButton#MiniBtn {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 5px;
    padding: 4px 10px;
    font-size: 12px;
    color: {TEXT_SUB};
}}
QPushButton#MiniBtn:hover {{
    border-color: {ACCENT};
    color: {ACCENT};
}}
QPushButton#MiniBtn:checked {{
    background-color: rgba(217, 154, 74, 0.20);
    border-color: {ACCENT};
    color: {ACCENT};
}}

/* ============ 模式切换（图库 / 修图） ============ */
QPushButton#ModeBtn {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 7px 16px;
    font-weight: 700;
    color: {TEXT_SUB};
}}
QPushButton#ModeBtn:hover {{
    background-color: {BG_HOVER};
    border-color: #4a4033;
    color: {TEXT_MAIN};
}}
QPushButton#ModeBtn:checked {{
    background-color: {ACCENT};
    border: 1px solid {ACCENT};
    color: #1c1408;
}}

/* ============ 图库筛选条 ============ */
QFrame#GalleryFilterBar {{
    background-color: {BG_PANEL};
    border-bottom: 1px solid {BORDER};
}}

/* ============ 线稿工作台 ============ */
QFrame#StepRail {{
    background-color: {BG_PANEL};
    border-right: 1px solid {BORDER};
}}
QListWidget#StepList {{
    background: transparent;
    border: none;
    outline: none;
}}
QListWidget#StepList::item {{
    color: {TEXT_SUB};
    padding: 9px 10px;
    border: 1px solid transparent;
    border-radius: 6px;
}}
QListWidget#StepList::item:hover {{
    background-color: {BG_HOVER};
    color: {TEXT_MAIN};
}}
QListWidget#StepList::item:selected {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    color: {ACCENT};
    font-weight: 600;
}}
QLabel#SketchPreview {{
    background-color: {BG_SUNKEN};
    border: 1px solid {BORDER};
    border-radius: 8px;
    color: {TEXT_DIM};
}}
QPlainTextEdit {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px;
    color: {TEXT_MAIN};
    selection-background-color: {ACCENT};
    selection-color: #1c1408;
}}

/* ============ 折叠分组 ============ */
QWidget#SectionHead {{
    background: transparent;
    border-bottom: 1px solid {BORDER_SOFT};
}}
QPushButton#SectionHeader {{
    background: transparent;
    border: none;
    text-align: left;
    padding: 7px 2px;
    color: {ACCENT};
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.6px;
}}
QPushButton#SectionHeader:hover {{
    color: #e8b35c;
}}
QPushButton#SectionHeader[collapsed="true"] {{
    color: {TEXT_SUB};
}}
QPushButton#SectionReset {{
    background: transparent;
    border: none;
    border-radius: 4px;
    color: {TEXT_DIM};
    font-size: 13px;
    padding: 0;
}}
QPushButton#SectionReset:hover {{
    background-color: {BG_HOVER};
    color: {ACCENT};
}}
QWidget#SectionBody {{
    background: transparent;
}}

/* ============ 参数行 ============ */
QLabel#ParamName {{
    color: {TEXT_SUB};
    font-size: 12px;
}}
QLabel#ParamValue {{
    color: {TEXT_SUB};
    font-size: 12px;
    font-family: "Consolas", "Microsoft YaHei UI", monospace;
}}
QLabel#ParamValue[changed="true"] {{
    color: {ACCENT};
    font-weight: 600;
}}

/* ============ 预览 / 画布 ============ */
QWidget#CanvasArea {{
    background-color: #0b0a08;
}}
QLabel#PreviewImage {{
    background-color: #0b0a08;
    border: none;
}}
QFrame#HistCard {{
    background-color: rgba(24, 20, 15, 0.86);
    border: 1px solid {BORDER};
    border-radius: 8px;
}}
QLabel#OverlayBadge {{
    color: {TEXT_MAIN};
    background-color: rgba(22, 18, 14, 0.82);
    border: 1px solid {BORDER};
    border-radius: 5px;
    padding: 3px 9px;
    font-size: 11px;
}}
QLabel#ZoomBadge {{
    color: {ACCENT};
    font-size: 11px;
}}
QLabel#RenderBadge {{
    color: {TEXT_DIM};
    font-size: 11px;
}}

/* ============ 渲染进度浮层 ============ */
QFrame#RenderOverlay {{
    background-color: rgba(22, 18, 14, 0.92);
    border: 1px solid {BORDER};
    border-radius: 8px;
}}
QLabel#RenderStageLabel {{
    color: {TEXT_MAIN};
    font-size: 11px;
    background: transparent;
}}
QProgressBar#RenderProgressBar {{
    background-color: {BG_CARD};
    border: none;
    border-radius: 3px;
    height: 6px;
    min-height: 6px;
    max-height: 6px;
}}
QProgressBar#RenderProgressBar::chunk {{
    background-color: {ACCENT};
    border-radius: 3px;
}}
QLabel#HintText {{
    color: {TEXT_DIM};
    font-size: 11px;
}}
QWidget#ZoomBar {{
    background-color: {BG_PANEL};
    border-top: 1px solid {BORDER};
}}
QWidget#PreviewInfo {{
    background-color: {BG_PANEL};
    border-top: 1px solid {BORDER};
}}
QLabel#PreviewTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {TEXT_MAIN};
}}
QLabel#MetaText {{
    color: {TEXT_SUB};
    font-size: 11px;
}}
QLabel#IssueText {{
    color: {WARN};
    font-size: 11px;
}}

/* ============ 两侧面板 ============ */
QFrame#SidePanel {{
    background-color: {BG_PANEL};
    border-left: 1px solid {BORDER};
    border-right: 1px solid {BORDER};
}}
QWidget#RightContent {{
    background-color: {BG_PANEL};
}}
QLabel#SideTitle {{
    color: {TEXT_SUB};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
}}

/* ============ 预设列表 ============ */
QListWidget#StyleList {{
    background-color: {BG_SUNKEN};
    border: 1px solid {BORDER};
    border-radius: 6px;
    outline: none;
    padding: 3px;
}}
QListWidget#StyleList::item {{
    padding: 6px 8px;
    border-radius: 4px;
    color: {TEXT_SUB};
}}
QListWidget#StyleList::item:hover {{
    background-color: {BG_HOVER};
    color: {TEXT_MAIN};
}}
QListWidget#StyleList::item:selected {{
    background-color: rgba(217, 154, 74, 0.18);
    color: {ACCENT};
}}

/* ============ 卡片 ============ */
QFrame#EvalCard, QFrame#QuickCard {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 8px;
}}

/* ============ 下拉框 ============ */
QComboBox {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px 10px;
    min-width: 110px;
    color: {TEXT_MAIN};
}}
QComboBox:hover {{
    border-color: {ACCENT};
}}
QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 6px;
    selection-background-color: #3d2f1e;
    selection-color: {ACCENT};
    padding: 3px;
    outline: none;
}}

QLineEdit {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px 10px;
    color: {TEXT_MAIN};
}}

/* ============ 复选框 ============ */
QCheckBox {{
    color: {TEXT_SUB};
    spacing: 6px;
    background: transparent;
}}
QCheckBox::indicator {{
    width: 13px;
    height: 13px;
    border-radius: 3px;
    border: 1px solid {BORDER};
    background-color: {BG_CARD};
}}
QCheckBox::indicator:hover {{
    border-color: {ACCENT};
}}
QCheckBox::indicator:checked {{
    background-color: {ACCENT};
    border-color: {ACCENT};
}}

/* ============ 滚动条 ============ */
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 9px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #4a4033;
    border-radius: 4px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{
    background: #5c4f3c;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 9px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: #4a4033;
    border-radius: 4px;
    min-width: 30px;
}}
QScrollBar::handle:horizontal:hover {{
    background: #5c4f3c;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
}}

/* ============ 胶片条 ============ */
QFrame#FilmStrip {{
    background-color: {BG_PANEL};
    border-top: 1px solid {BORDER};
}}
QFrame#ThumbCard {{
    background-color: {BG_CARD};
    border: 1px solid {BORDER};
    border-radius: 6px;
}}
QFrame#ThumbCard:hover {{
    background-color: {BG_HOVER};
    border-color: #4a4033;
}}
QFrame#ThumbCard[selected="true"] {{
    border: 1px solid {ACCENT};
    background-color: #2c2318;
}}
QFrame#ThumbCard[blurry="true"] {{
    border: 1px solid rgba(242, 85, 90, 0.45);
}}
/* reject 旗标：整体降饱和 */
QFrame#ThumbCard[flag="reject"] {{
    filter: grayscale(0.35);
    opacity: 0.75;
}}
/* pick 旗标：边框高亮 */
QFrame#ThumbCard[flag="pick"] {{
    border: 1px solid {ACCENT};
    border-left-width: 0;  /* 左上三角已占视觉重心，避免左侧重叠 */
}}
QFrame#ThumbCard[marked="true"] {{
    border: 1px solid {DANGER};
    background-color: #241a1c;
}}
QFrame#ThumbCard[marked="true"] QLabel#ThumbName {{
    color: #ff8a8d;
}}
QLabel#ThumbImage {{
    background: transparent;
}}
QLabel#ThumbName {{
    font-size: 10px;
    color: {TEXT_DIM};
    background: transparent;
}}
QLabel#ScoreBadge {{
    font-size: 10px;
    font-weight: 700;
    padding: 1px 5px;
    border-radius: 7px;
    background: rgba(217, 154, 74, 0.20);
    color: {ACCENT};
}}
QLabel#ScoreBadge[level="blurry"] {{
    background: rgba(242, 85, 90, 0.20);
    color: {DANGER};
}}
QLabel#ScoreBadge[level="warn"] {{
    background: rgba(239, 176, 60, 0.20);
    color: {WARN};
}}
QLabel#MarkBadge {{
    font-size: 9px;
    font-weight: 700;
    padding: 1px 5px;
    border-radius: 6px;
    background: rgba(242, 85, 90, 0.22);
    color: {DANGER};
}}
QLabel#AIRankBadge {{
    font-size: 10px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 7px;
    background: {ACCENT};
    color: #1c1408;
}}
QLabel#TagChip {{
    font-size: 10px;
    padding: 2px 7px;
    border-radius: 8px;
    background: rgba(28, 20, 8, 170);
    color: #f5e6c8;
}}

/* ============ 状态栏 ============ */
QFrame#StatusBar {{
    background-color: {BG_PANEL};
    border-top: 1px solid {BORDER};
}}
QLabel#StatusText {{
    color: {TEXT_DIM};
    font-size: 11px;
}}
QProgressBar {{
    background-color: {BG_CARD};
    border: none;
    border-radius: 3px;
    height: 5px;
    text-align: center;
}}
QProgressBar::chunk {{
    background-color: {ACCENT};
    border-radius: 3px;
}}

/* ============ 兼容旧控件名 ============ */
QLabel#EmptyHint {{
    color: {TEXT_DIM};
    font-size: 13px;
}}
"""
