"""缩略图卡片、多选网格与可缩放预览控件"""
from __future__ import annotations

from typing import Literal, Optional

from PyQt6.QtCore import QEvent, QMimeData, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QDrag, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PyQt6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

FlagType = Literal["pick", "reject", None]

CARD_W = 186
CARD_H = 210
IMG_W = 170
IMG_H = 128


class ThumbnailCard(QFrame):
    """单张缩略图卡片

    视觉元素（叠加/嵌入）：
      * 照片区左上角：AI 排名、旗标小三角
      * 照片区左下角：AI 标签 chip
      * 照片区底部：星级圆点条（5 点）
      * 卡片底部行：文件名 · 废片角标 · 分数
    """

    clicked = pyqtSignal(int)   # index
    double_clicked = pyqtSignal(int)

    def __init__(self, index: int, name: str, parent=None,
                 width: int = CARD_W, height: int = CARD_H,
                 img_w: int = IMG_W, img_h: int = IMG_H):
        super().__init__(parent)
        self.index = index
        self._img_w = img_w
        self._img_h = img_h
        self.setObjectName("ThumbCard")
        self.setFixedSize(width, height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 6)
        layout.setSpacing(4)

        # 图片区
        self.img_label = QLabel()
        self.img_label.setObjectName("ThumbImage")
        self.img_label.setFixedSize(img_w, img_h)
        self.img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_label.setStyleSheet("background: transparent;")
        layout.addWidget(self.img_label, 0, Qt.AlignmentFlag.AlignHCenter)

        # AI 排名角标：覆盖在照片左上角
        self.rank_label = QLabel(self.img_label)
        self.rank_label.setObjectName("AIRankBadge")
        self.rank_label.move(8, 8)
        self.rank_label.setVisible(False)

        # AI 标签 chip：覆盖在照片左下角
        self.tag_label = QLabel(self.img_label)
        self.tag_label.setObjectName("TagChip")
        self.tag_label.move(8, self._img_h - 26)
        self.tag_label.setVisible(False)

        # 底部：文件名 + 废片角标 + 分数 + 星级
        bottom = QHBoxLayout()
        bottom.setContentsMargins(2, 0, 2, 0)
        bottom.setSpacing(4)

        self.name_label = QLabel(name)
        self.name_label.setObjectName("ThumbName")
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.name_label, 1)

        self.mark_label = QLabel("废")
        self.mark_label.setObjectName("MarkBadge")
        self.mark_label.setVisible(False)
        bottom.addWidget(self.mark_label, 0, Qt.AlignmentFlag.AlignRight)

        self.score_label = QLabel("--")
        self.score_label.setObjectName("ScoreBadge")
        bottom.addWidget(self.score_label, 0, Qt.AlignmentFlag.AlignRight)

        layout.addLayout(bottom)

        # 星级条：独立一行（图片下方、文件名上方）
        self.star_bar = _StarBar(self._img_w)
        layout.addWidget(self.star_bar, 0, Qt.AlignmentFlag.AlignHCenter)

        self._selected = False
        self._marked = False
        self._flag: FlagType = None
        self._rating: int = 0

    # ------------------------------------------------------------
    # 旗标：左上角小三角（pick=琥珀金 / reject=暗房砖红）
    # ------------------------------------------------------------

    def set_flag(self, flag: FlagType):
        self._flag = flag
        self.setProperty("flag", flag or "none")
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()   # 触发 paintEvent 重绘三角

    def flag(self) -> FlagType:
        return self._flag

    # ------------------------------------------------------------
    # 星级：0–5，底部星条显示
    # ------------------------------------------------------------

    def set_rating(self, rating: int):
        self._rating = max(0, min(5, int(rating)))
        self.star_bar.set_rating(self._rating)
        self.setProperty("rating", str(self._rating))
        self.style().unpolish(self)
        self.style().polish(self)

    def rating(self) -> int:
        return self._rating

    # ------------------------------------------------------------
    # paintEvent：左上角画旗标小三角
    # ------------------------------------------------------------

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._flag is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 三角尺寸随卡片类型缩放（胶片条窄，网格宽）
        size = 10 if self._img_w <= 130 else 14
        # 三角起点：卡片内容区域左上（layout margin 8 + 图片 margin 4）
        px, py = 2, 2
        if self._flag == "pick":
            color = QColor("#d99a4a")       # ACCENT 琥珀金
        else:  # reject
            color = QColor("#f2555a")       # DANGER 暗房砖红
        p.fillPath(
            QPainterPath(
                QPointF(px, py),
                QPointF(px + size, py),
                QPointF(px, py + size),
            ),
            color,
        )

    # ------------------------------------------------------------
    # 选中 / 标记：保留既有接口
    # ------------------------------------------------------------

    def set_selected(self, selected: bool):
        self._selected = selected
        self.setProperty("selected", "true" if selected else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def set_marked(self, marked: bool):
        """兼容旧的"废片"标记；reject 旗标已经表达同样含义。"""
        self._marked = marked
        self.mark_label.setVisible(marked)
        self.setProperty("marked", "true" if marked else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    # ------------------------------------------------------------
    # 既有：AI 排名 / 标签 / 分数
    # ------------------------------------------------------------

    def set_thumbnail(self, qimage):
        pix = QPixmap.fromImage(qimage)
        if not pix.isNull():
            # 拍立得相纸：白底 + 照片居中，底部白边略宽，像冲印出来的照片
            bw_lr = 4
            bw_top = 4
            bw_bot = 7
            inner_w = self._img_w - 2 * bw_lr
            inner_h = self._img_h - bw_top - bw_bot
            scaled = pix.scaled(
                inner_w, inner_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            card = QPixmap(self._img_w, self._img_h)
            card.fill(QColor(247, 247, 244))     # 相纸白
            p = QPainter(card)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            px = bw_lr + (inner_w - scaled.width()) // 2
            py = bw_top + (inner_h - scaled.height()) // 2
            p.drawPixmap(px, py, scaled)
            p.end()
            self.img_label.setPixmap(card)

    def set_score(self, score: float, is_blurry: bool,
                  aesthetic: float | None = None,
                  overall: float | None = None):
        """卡片底部显示「清晰·美学」双分数，tooltip 给综合分"""
        if aesthetic is not None:
            self.score_label.setText(f"{score:.0f}·{aesthetic:.0f}")
            tip = f"清晰 {score:.0f} · 美学 {aesthetic:.0f}"
            if overall is not None:
                tip += f"\n综合 {overall:.0f}（清晰 60% + 美学 40%）"
            self.score_label.setToolTip(tip)
        else:
            self.score_label.setText(f"{score:.0f}")

        judge = overall if overall is not None else score
        if is_blurry:
            level = "blurry"
        elif judge < 70:
            level = "warn"
        else:
            level = "ok"
        self.score_label.setProperty("level", level)
        self.score_label.style().unpolish(self.score_label)
        self.score_label.style().polish(self.score_label)

        self.setProperty("blurry", "true" if is_blurry else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def set_ai_rank(self, rank: int | None, reason: str = ""):
        """在照片左上角显示 AI 排名（从 1 开始），reason 作为悬浮提示"""
        if not rank or rank <= 0:
            self.rank_label.setVisible(False)
            self.rank_label.setToolTip("")
            return
        self.rank_label.setText(f"AI #{rank}")
        self.rank_label.adjustSize()
        self.rank_label.move(8, 8)
        self.rank_label.setVisible(True)
        self.rank_label.raise_()
        self.rank_label.setToolTip(reason or "")

    def clear_ai_rank(self):
        self.rank_label.setVisible(False)
        self.rank_label.setToolTip("")

    def set_tags(self, tags: list[str], caption: str = ""):
        """在照片左下角显示前两个标签，悬浮提示给完整标签 + 说明"""
        tags = tags or []
        if not tags:
            self.clear_tags()
            return
        shown = "  ".join("#" + t for t in tags[:2])
        self.tag_label.setText(shown)
        self.tag_label.adjustSize()
        self.tag_label.move(8, self._img_h - self.tag_label.height() - 6)
        self.tag_label.setVisible(True)
        self.tag_label.raise_()
        tip = "标签：" + "、".join(tags)
        if caption:
            tip += "\n说明：" + caption
        self.tag_label.setToolTip(tip)

    def clear_tags(self):
        self.tag_label.setVisible(False)
        self.tag_label.setToolTip("")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.index)
        super().mouseDoubleClickEvent(event)


class _StarBar(QWidget):
    """5 个小圆点组成的星级条（0–5 点亮）。"""

    def __init__(self, width: int, parent=None):
        super().__init__(parent)
        self._rating = 0
        self._w = width
        # 圆点直径：卡片宽 170 时 5px；胶片条宽 122 时 4px
        self._dot = 5 if width >= 160 else 4
        self._gap = self._dot + 2
        self.setFixedSize(width, self._dot + 4)

    def set_rating(self, rating: int):
        self._rating = max(0, min(5, int(rating)))
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 居中排 5 个点
        total = 5 * self._dot + 4 * 2
        x0 = (self._w - total) / 2
        y = self._dot / 2 + 1
        for i in range(5):
            x = x0 + i * (self._dot + 2)
            if i < self._rating:
                p.setBrush(QColor("#d99a4a"))   # ACCENT 琥珀金
                p.setPen(Qt.PenStyle.NoPen)
            else:
                p.setBrush(QColor("#3b3327"))   # BORDER 未点亮
                p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(int(x), int(y), self._dot, self._dot)


class ThumbnailGrid(QScrollArea):
    """自适应列数的缩略图网格，支持 Ctrl / Shift 多选"""

    card_clicked = pyqtSignal(int)
    card_double_clicked = pyqtSignal(int)  # 双击卡片（图库模式：进入修图）
    selection_changed = pyqtSignal(list)
    navigate_requested = pyqtSignal(int)   # 滚轮翻片：+1 下一张 / -1 上一张

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._container = QWidget()
        self._container.setStyleSheet("background: transparent;")
        self._grid = QGridLayout(self._container)
        self._grid.setContentsMargins(16, 16, 16, 16)
        self._grid.setSpacing(12)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.setWidget(self._container)

        self._cards: dict[int, ThumbnailCard] = {}
        self._order: list[int] = []       # 视觉顺序
        self._selected: set[int] = set()
        self._anchor: Optional[int] = None
        self._cols = 0
        # 图库模式滚轮应当滚动网格；置 True 则滚轮翻片（与胶片条一致）
        self.wheel_navigates = False

    # ---------------- 卡片管理 ----------------

    def clear(self):
        for card in self._cards.values():
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        self._order.clear()
        self._selected.clear()
        self._anchor = None
        self._cols = 0

    def add_card(self, index: int, name: str) -> ThumbnailCard:
        card = ThumbnailCard(index, name)
        card.clicked.connect(self._on_card_clicked)
        card.double_clicked.connect(self.card_double_clicked.emit)
        self._cards[index] = card
        self._order.append(index)
        self._relayout()
        return card

    def remove_cards(self, indices):
        for i in list(indices):
            card = self._cards.pop(i, None)
            if card is not None:
                card.setParent(None)
                card.deleteLater()
            if i in self._order:
                self._order.remove(i)
            self._selected.discard(i)
        if self._anchor not in self._cards:
            self._anchor = None
        self._relayout()

    def _calc_cols(self) -> int:
        avail = self.viewport().width() - 32
        return max(1, (avail + 12) // (CARD_W + 12))

    def _relayout(self):
        cols = self._calc_cols()
        self._cols = cols
        while self._grid.count():
            self._grid.takeAt(0)
        for pos, cid in enumerate(self._order):
            card = self._cards.get(cid)
            if card is None:
                continue
            row, col = divmod(pos, cols)
            self._grid.addWidget(card, row, col)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._calc_cols() != self._cols:
            self._relayout()

    def reorder(self, ordered_ids: list[int]):
        """按给定顺序重排；未提到的卡片保留在尾部，不会从视图中丢失"""
        if not ordered_ids:
            return
        known = [i for i in ordered_ids if i in self._cards]
        rest = [i for i in self._order if i not in set(known)]
        self._order = known + rest
        self._relayout()

    def apply_ai_ranks(self, rank_map: dict[int, int],
                       reason_map: dict | None = None):
        """rank_map: {item_index: 排名(从1开始)}；reason_map: {item_index: 理由}"""
        reason_map = reason_map or {}
        for idx, rank in rank_map.items():
            card = self._cards.get(idx)
            if card is not None:
                card.set_ai_rank(rank, reason_map.get(idx, ""))

    def clear_ai_ranks(self):
        for card in self._cards.values():
            card.clear_ai_rank()

    def apply_tags(self, tag_map: dict, caption_map: dict | None = None):
        """tag_map: {item_index: [标签]}；caption_map: {item_index: 说明}"""
        caption_map = caption_map or {}
        for idx, tags in tag_map.items():
            card = self._cards.get(idx)
            if card is not None:
                card.set_tags(tags, caption_map.get(idx, ""))

    def clear_tags(self):
        for card in self._cards.values():
            card.clear_tags()

    # ---------------- 选择逻辑 ----------------

    def visible_order(self) -> list[int]:
        return [i for i in self._order
                if i in self._cards and not self._cards[i].isHidden()]

    def selected_indices(self) -> list[int]:
        return sorted(self._selected)

    def current_index(self) -> Optional[int]:
        if self._anchor is not None:
            return self._anchor
        if self._selected:
            return sorted(self._selected)[0]
        return None

    def _emit_selection(self):
        self.selection_changed.emit(self.selected_indices())

    def set_selection(self, indices, anchor: Optional[int] = None):
        self._selected = {i for i in indices if i in self._cards}
        self._anchor = anchor if anchor in self._cards else (
            sorted(self._selected)[0] if self._selected else None)
        for i, card in self._cards.items():
            card.set_selected(i in self._selected)
        self._emit_selection()

    def select_single(self, index: int):
        self.set_selection([index], anchor=index)

    def _on_card_clicked(self, index: int):
        mods = QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.ShiftModifier and self._anchor is not None:
            order = self.visible_order()
            if self._anchor in order and index in order:
                a, b = order.index(self._anchor), order.index(index)
                if a > b:
                    a, b = b, a
                self.set_selection(order[a:b + 1], anchor=self._anchor)
            else:
                self.select_single(index)
        elif mods & Qt.KeyboardModifier.ControlModifier:
            selected = set(self._selected)
            if index in selected:
                selected.discard(index)
            else:
                selected.add(index)
            self.set_selection(selected, anchor=index)
        else:
            self.select_single(index)

        self.card_clicked.emit(index)

    def set_selected(self, index: int):
        self.select_single(index)

    def wheelEvent(self, event):
        """wheel_navigates=True 时滚轮翻片；False 交给滚动条浏览（图库模式）。"""
        if not self.wheel_navigates:
            return super().wheelEvent(event)
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            return super().wheelEvent(event)
        dy = event.angleDelta().y()
        if dy == 0:
            return super().wheelEvent(event)
        self.navigate_requested.emit(1 if dy < 0 else -1)
        event.accept()


class _FilmStripContainer(QWidget):
    """胶片条内容容器：上下边缘绘制齿孔，随内容一起滚动（像真实胶卷）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drop_line_x: Optional[int] = None   # 拖拽插入指示线的 x 坐标（container 坐标系）

    def set_drop_line(self, x: Optional[int]):
        if self._drop_line_x != x:
            self._drop_line_x = x
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#1b1814"))   # 与 FilmStrip 背景一致（theme.BG_PANEL）
        w, h = self.width(), self.height()
        if w < 30 or h < 20:
            return
        hole_w, hole_h, gap = 11, 5, 13
        for y in (3, h - hole_h - 3):
            x = gap
            p.setPen(Qt.PenStyle.NoPen)
            while x + hole_w < w - gap:
                p.setBrush(QColor("#0c0a08"))          # 孔的深色凹陷
                p.drawRoundedRect(QRectF(x, y, hole_w, hole_h), 2, 2)
                p.setBrush(QColor("#3a3328"))          # 孔壁微高光
                p.drawRoundedRect(QRectF(x + 1, y + 1,
                                          hole_w - 2, hole_h - 2), 1, 1)
                x += hole_w + gap

        # 拖拽排序的插入指示线
        lx = self._drop_line_x
        if lx is not None:
            p.setPen(QPen(QColor("#d99a4a"), 2))
            p.drawLine(lx, 10, lx, h - 10)


class FilmstripView(QScrollArea):
    """横向胶片条（Lightroom 风格）：底部缩略图，支持 Ctrl / Shift 多选

    接口与 ThumbnailGrid 保持一致，主窗口逻辑可无差别复用。
    """

    card_clicked = pyqtSignal(int)
    selection_changed = pyqtSignal(list)
    navigate_requested = pyqtSignal(int)   # 滚轮翻片：+1 下一张 / -1 上一张
    order_changed = pyqtSignal()           # 拖拽 / 左右移后顺序变化
    remove_requested = pyqtSignal(list)    # 请求从列表移除选中的 index（不删磁盘文件）

    CARD_W = 138
    CARD_H = 108
    IMG_W = 122
    IMG_H = 64
    _MIME_INDEX = "application/x-photo-index"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

        self._container = _FilmStripContainer()
        self._row = QHBoxLayout(self._container)
        self._row.setContentsMargins(10, 8, 10, 8)
        self._row.setSpacing(8)
        self._row.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._row.addStretch(1)
        self.setWidget(self._container)

        self._cards: dict[int, ThumbnailCard] = {}
        self._order: list[int] = []
        self._selected: set[int] = set()
        self._anchor: Optional[int] = None

        # 拖拽排序状态
        self._press_index: Optional[int] = None
        self._press_pos: Optional[QPointF] = None
        self._drag_index: Optional[int] = None

    # ---------------- 卡片管理 ----------------

    def clear(self):
        for card in self._cards.values():
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        self._order.clear()
        self._selected.clear()
        self._anchor = None
        self._relayout()

    def add_card(self, index: int, name: str) -> ThumbnailCard:
        card = ThumbnailCard(index, name, width=self.CARD_W, height=self.CARD_H,
                             img_w=self.IMG_W, img_h=self.IMG_H)
        card.clicked.connect(self._on_card_clicked)
        card.installEventFilter(self)
        self._cards[index] = card
        self._order.append(index)
        # 直接插到末尾 stretch 之前，避免每张都全量重排
        self._row.insertWidget(max(0, self._row.count() - 1), card)
        return card

    def remove_cards(self, indices):
        for i in list(indices):
            card = self._cards.pop(i, None)
            if card is not None:
                card.setParent(None)
                card.deleteLater()
            if i in self._order:
                self._order.remove(i)
            self._selected.discard(i)
        if self._anchor not in self._cards:
            self._anchor = None
        self._relayout()

    def _relayout(self):
        while self._row.count():
            item = self._row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(self._container)
        for cid in self._order:
            card = self._cards.get(cid)
            if card is not None:
                self._row.addWidget(card)
        self._row.addStretch(1)

    def reorder(self, ordered_ids: list[int]):
        """按给定顺序重排；未提到的卡片保留在尾部，不会从胶片条丢失"""
        if not ordered_ids:
            return
        known = [i for i in ordered_ids if i in self._cards]
        rest = [i for i in self._order if i not in set(known)]
        self._order = known + rest
        self._relayout()

    def apply_ai_ranks(self, rank_map: dict[int, int],
                       reason_map: dict | None = None):
        reason_map = reason_map or {}
        for idx, rank in rank_map.items():
            card = self._cards.get(idx)
            if card is not None:
                card.set_ai_rank(rank, reason_map.get(idx, ""))

    def clear_ai_ranks(self):
        for card in self._cards.values():
            card.clear_ai_rank()

    def apply_tags(self, tag_map: dict, caption_map: dict | None = None):
        """tag_map: {item_index: [标签]}；caption_map: {item_index: 说明}"""
        caption_map = caption_map or {}
        for idx, tags in tag_map.items():
            card = self._cards.get(idx)
            if card is not None:
                card.set_tags(tags, caption_map.get(idx, ""))

    def clear_tags(self):
        for card in self._cards.values():
            card.clear_tags()

    # ---------------- 选择逻辑 ----------------

    def visible_order(self) -> list[int]:
        return [i for i in self._order
                if i in self._cards and not self._cards[i].isHidden()]

    def selected_indices(self) -> list[int]:
        return sorted(self._selected)

    def current_index(self) -> Optional[int]:
        if self._anchor is not None:
            return self._anchor
        if self._selected:
            return sorted(self._selected)[0]
        return None

    def set_selection(self, indices, anchor: Optional[int] = None):
        self._selected = {i for i in indices if i in self._cards}
        self._anchor = anchor if anchor in self._cards else (
            sorted(self._selected)[0] if self._selected else None)
        for i, card in self._cards.items():
            card.set_selected(i in self._selected)
        self.selection_changed.emit(self.selected_indices())

    def select_single(self, index: int):
        self.set_selection([index], anchor=index)

    def set_selected(self, index: int):
        self.select_single(index)

    def _on_card_clicked(self, index: int):
        mods = QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.ShiftModifier and self._anchor is not None:
            order = self.visible_order()
            if self._anchor in order and index in order:
                a, b = order.index(self._anchor), order.index(index)
                if a > b:
                    a, b = b, a
                self.set_selection(order[a:b + 1], anchor=self._anchor)
            else:
                self.select_single(index)
        elif mods & Qt.KeyboardModifier.ControlModifier:
            selected = set(self._selected)
            if index in selected:
                selected.discard(index)
            else:
                selected.add(index)
            self.set_selection(selected, anchor=index)
        else:
            self.select_single(index)
        self.card_clicked.emit(index)

    def ensure_visible(self, index: int):
        card = self._cards.get(index)
        if card is not None:
            self.ensureWidgetVisible(card, 40, 0)

    def wheelEvent(self, event):
        """普通滚轮翻到上一张/下一张；Shift+滚轮交给滚动条横向浏览。"""
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            return super().wheelEvent(event)
        dy = event.angleDelta().y()
        if dy == 0:
            return super().wheelEvent(event)
        self.navigate_requested.emit(1 if dy < 0 else -1)
        event.accept()

    # ---------------- 拖拽排序 ----------------

    def eventFilter(self, obj, event):
        if isinstance(obj, ThumbnailCard):
            t = event.type()
            if t == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._press_index = obj.index
                self._press_pos = event.globalPosition()
                self._drag_index = None
            elif (t == QEvent.Type.MouseMove
                  and self._press_index is not None
                  and self._drag_index is None
                  and event.buttons() & Qt.MouseButton.LeftButton):
                dist = (event.globalPosition() - self._press_pos).manhattanLength()
                if dist >= max(8, QApplication.startDragDistance()):
                    self._start_drag(obj)
                    return True
            elif t == QEvent.Type.MouseButtonRelease:
                self._press_index = None
                self._press_pos = None
                self._drag_index = None
        return super().eventFilter(obj, event)

    def _start_drag(self, card: ThumbnailCard):
        self._drag_index = card.index
        drag = QDrag(card)
        mime = QMimeData()
        mime.setData(self._MIME_INDEX, str(card.index).encode())
        drag.setMimeData(mime)
        pm = card.grab()
        if not pm.isNull():
            drag.setPixmap(pm.scaledToWidth(110, Qt.TransformationMode.SmoothTransformation))
            drag.setHotSpot(pm.rect().center())
        drag.exec(Qt.DropAction.MoveAction)

    def _container_pos(self, viewport_pos) -> QPointF:
        return QPointF(self._container.mapFromParent(viewport_pos))

    def _drop_target_pos(self, cx: float) -> int:
        """鼠标 x（container 坐标）对应在 _order 中应插入的位置 0..len。"""
        for pos, idx in enumerate(self._order):
            card = self._cards.get(idx)
            if card is None or card.isHidden():
                continue
            if card.x() + card.width() / 2 > cx:
                return pos
        return len(self._order)

    def _line_x_for_target(self, target: int) -> Optional[int]:
        n = len(self._order)
        if n == 0:
            return None
        if target <= 0:
            card = self._cards.get(self._order[0])
            return (card.x() - 2) if card is not None else None
        if target >= n:
            card = self._cards.get(self._order[-1])
            return (card.x() + card.width() + 2) if card is not None else None
        card = self._cards.get(self._order[target])
        return (card.x() - 2) if card is not None else None

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(self._MIME_INDEX):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if not event.mimeData().hasFormat(self._MIME_INDEX):
            event.ignore()
            return
        cpos = self._container_pos(event.position().toPoint())
        target = self._drop_target_pos(cpos.x())
        self._container.set_drop_line(self._line_x_for_target(target))
        event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._container.set_drop_line(None)
        event.accept()

    def dropEvent(self, event):
        self._container.set_drop_line(None)
        mime = event.mimeData()
        if not mime.hasFormat(self._MIME_INDEX):
            event.ignore()
            return
        try:
            idx = int(bytes(mime.data(self._MIME_INDEX)).decode())
        except ValueError:
            event.ignore()
            return
        cpos = self._container_pos(event.position().toPoint())
        target = self._drop_target_pos(cpos.x())
        self._move_to(idx, target)
        self._drag_index = None
        self._press_index = None
        event.acceptProposedAction()

    def _move_to(self, idx: int, target_pos: int):
        if idx not in self._order:
            return
        old_pos = self._order.index(idx)
        self._order.remove(idx)
        if target_pos > old_pos:
            target_pos -= 1
        target_pos = max(0, min(target_pos, len(self._order)))
        self._order.insert(target_pos, idx)
        self._relayout()
        self.select_single(idx)
        self.ensure_visible(idx)
        self.order_changed.emit()

    def move_card(self, idx: int, direction: int):
        """右键菜单：左移(-1) / 右移(+1)一格。"""
        if idx not in self._order:
            return
        pos = self._order.index(idx)
        new_pos = pos + direction
        if 0 <= new_pos < len(self._order):
            self._order[pos], self._order[new_pos] = self._order[new_pos], self._order[pos]
            self._relayout()
            self.ensure_visible(idx)
            self.order_changed.emit()

    # ---------------- 右键菜单 ----------------

    def _index_at(self, viewport_pos) -> Optional[int]:
        cpos = self._container.mapFromParent(viewport_pos)
        for idx, card in self._cards.items():
            if not card.isHidden() and card.geometry().contains(cpos):
                return idx
        return None

    def _show_context_menu(self, pos):
        idx = self._index_at(pos)
        if idx is not None and idx not in self._selected:
            self.select_single(idx)
        sel = self.selected_indices()

        menu = QMenu(self)
        act_left = menu.addAction("← 左移")
        act_right = menu.addAction("→ 右移")
        act_left.setEnabled(idx is not None)
        act_right.setEnabled(idx is not None)
        menu.addSeparator()
        label = f"✕ 从列表移除（{len(sel)} 张）" if sel else "✕ 从列表移除"
        act_remove = menu.addAction(label)
        act_remove.setEnabled(bool(sel))

        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen == act_left and idx is not None:
            self.move_card(idx, -1)
        elif chosen == act_right and idx is not None:
            self.move_card(idx, 1)
        elif chosen == act_remove and sel:
            self.remove_requested.emit(sel)


# ============================================================
# 可缩放预览控件：适应窗口 / 滚轮缩放 / 1:1 / 按住看原片
# ============================================================

ZOOM_STEPS = [0.15, 0.25, 0.33, 0.5, 0.67, 0.8, 1.0, 1.5, 2.0]


class ZoomImageLabel(QLabel):
    """预览图：支持缩放、拖动平移、原片对比、分屏对比、框选裁切"""

    zoom_changed = pyqtSignal(float, bool)   # scale（0=适应窗口）, 是否原片
    picked = pyqtSignal(int, int, int)       # R, G, B
    crop_selected = pyqtSignal(float, float, float, float)   # x, y, w, h（归一化）

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setMouseTracking(True)
        self._styled: Optional[QPixmap] = None
        self._original: Optional[QPixmap] = None
        self._zoom = 0.0
        self._offset = QPointF(0.0, 0.0)
        self._drag_pos: Optional[QPointF] = None
        self._compare = False
        self._pick_mode = False
        self._crop_mode = False
        self._crop_start: Optional[QPointF] = None
        self._crop_end: Optional[QPointF] = None
        self._img_rect = QRectF()
        # 分屏对比：左侧原片 / 右侧修图后，分隔线可拖动
        self._split = False
        self._split_x = 0.5
        self._split_drag = False

    # ---- 裁切模式 ----

    def set_crop_mode(self, on: bool):
        self._crop_mode = on
        self._crop_start = None
        self._crop_end = None
        self.setCursor(Qt.CursorShape.CrossCursor if on else Qt.CursorShape.ArrowCursor)
        self.update()

    def is_crop_mode(self) -> bool:
        return self._crop_mode

    # ---- 数据 ----

    def set_images(self, styled, original, keep_view: bool = False):
        self._styled = self._as_pixmap(styled)
        orig_pix = self._as_pixmap(original)
        self._original = orig_pix if orig_pix is not None else self._styled
        if not keep_view:
            self._zoom = 0.0
            self._offset = QPointF(0.0, 0.0)
            self._compare = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setText("")
        self.update()
        if not keep_view:
            self.zoom_changed.emit(0.0, False)

    @staticmethod
    def _as_pixmap(img) -> Optional[QPixmap]:
        """QImage / QPixmap 统一转成 QPixmap（drawPixmap 只接受 QPixmap）"""
        if img is None:
            return None
        if isinstance(img, QPixmap):
            return img if not img.isNull() else None
        pix = QPixmap.fromImage(img)
        return pix if not pix.isNull() else None

    def clear_images(self):
        self._styled = None
        self._original = None
        self._zoom = 0.0
        self._offset = QPointF(0.0, 0.0)
        self._compare = False
        self.update()

    def has_image(self) -> bool:
        return self._styled is not None and not self._styled.isNull()

    # ---- 状态控制 ----

    def set_compare(self, on: bool):
        if self._compare == on:
            return
        self._compare = on
        self.update()
        self.zoom_changed.emit(self._zoom, self.is_original())

    def set_split_compare(self, on: bool):
        """分屏前后对比开关"""
        if self._split == on:
            return
        self._split = on
        self._split_x = 0.5
        self._split_drag = False
        self.update()

    def is_split_compare(self) -> bool:
        return self._split

    def set_fit(self):
        self._zoom = 0.0
        self._offset = QPointF(0.0, 0.0)
        self.update()
        self.zoom_changed.emit(0.0, self.is_original())

    def zoom_100(self):
        self._zoom = 1.0
        self._offset = QPointF(0.0, 0.0)
        self.update()
        self.zoom_changed.emit(1.0, self.is_original())

    def is_original(self) -> bool:
        return self._compare or self._zoom > 0.0

    # ---- 绘制 ----

    def _active_pixmap(self) -> Optional[QPixmap]:
        if self._styled is None:
            return None
        if self._compare or self._zoom > 0.0:
            return self._original or self._styled
        return self._styled

    def _scaled_size(self, pix: QPixmap, area: QSize) -> QSize:
        if self._zoom > 0.0:
            return QSize(max(1, round(pix.width() * self._zoom)),
                         max(1, round(pix.height() * self._zoom)))
        return pix.size().scaled(area, Qt.AspectRatioMode.KeepAspectRatio)

    def _clamp_offset(self, scaled: QSize, area: QSize):
        max_x = max(0.0, (scaled.width() - area.width()) / 2.0)
        max_y = max(0.0, (scaled.height() - area.height()) / 2.0)
        self._offset.setX(max(-max_x, min(max_x, self._offset.x())))
        self._offset.setY(max(-max_y, min(max_y, self._offset.y())))

    def paintEvent(self, event):
        super().paintEvent(event)
        styled = self._styled
        if styled is None or styled.isNull():
            return

        # 尺寸一律以修图后版本为准（两路尺寸一致）
        pix = styled
        rect = self.contentsRect().adjusted(8, 8, -8, -8)
        area = rect.size()
        if area.width() <= 0 or area.height() <= 0:
            return

        size = self._scaled_size(pix, area)
        self._clamp_offset(size, area)

        x = rect.center().x() - size.width() // 2 + int(self._offset.x())
        y = rect.center().y() - size.height() // 2 + int(self._offset.y())
        self._img_rect = QRectF(x, y, size.width(), size.height())

        painter = QPainter(self)
        if self._zoom > 1.0:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        else:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # 画布暗角（暗房放大机 / 相纸感）：照片不透明会盖住中心，故不影响照片本身色彩
        vg = QRectF(self.rect())          # 用 QRectF：center() 返回 QPointF
        if vg.width() > 20 and vg.height() > 20:
            rg = QRadialGradient(vg.center(),
                                 max(vg.width(), vg.height()) * 0.6)
            rg.setColorAt(0.0, QColor(0, 0, 0, 0))
            rg.setColorAt(0.65, QColor(0, 0, 0, 0))
            rg.setColorAt(1.0, QColor(0, 0, 0, 165))
            painter.fillRect(vg, rg)

        # 相纸白边 + 柔影：分屏 / 裁切模式下不显示，避免干扰精细查看
        show_frame = (not self._split) and (not self._crop_mode)
        if show_frame:
            bw = 6
            paper = QRectF(x - bw, y - bw,
                           size.width() + 2 * bw, size.height() + 2 * bw)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 55))
            painter.drawRoundedRect(paper.adjusted(6, 8, 6, 8), 2, 2)
            painter.setBrush(QColor(0, 0, 0, 90))
            painter.drawRoundedRect(paper.adjusted(3, 5, 3, 5), 2, 2)
            painter.setBrush(QColor(247, 247, 244))   # 相纸白
            painter.drawRoundedRect(paper, 2, 2)

        if self._split and self._original is not None:
            # 左：原片，右：修图后
            split_x = x + int(size.width() * self._split_x)
            painter.drawPixmap(x, y, size.width(), size.height(), pix)
            painter.save()
            painter.setClipRect(0, y, max(0, split_x), size.height())
            painter.drawPixmap(x, y, size.width(), size.height(), self._original)
            painter.restore()

            painter.setPen(QPen(QColor(255, 255, 255, 200), 1))
            painter.drawLine(split_x, y, split_x, y + size.height())
            painter.setPen(QPen(QColor(255, 255, 255, 60), 1))
            painter.drawLine(split_x - 1, y, split_x - 1, y + size.height())

            painter.setPen(QColor(255, 255, 255, 225))
            painter.drawText(x + 10, y + 18, "原片")
            tw = painter.fontMetrics().horizontalAdvance("修图后")
            painter.drawText(x + size.width() - tw - 10, y + 18, "修图后")
        else:
            painter.drawPixmap(x, y, size.width(), size.height(),
                               self._active_pixmap() or pix)

        if self._crop_mode and self._crop_start is not None and self._crop_end is not None:
            sel = QRectF(self._crop_start, self._crop_end).normalized()
            sel = sel.intersected(self._img_rect)
            if sel.width() >= 4 and sel.height() >= 4:
                shade = QColor(0, 0, 0, 150)
                painter.fillRect(QRectF(self._img_rect.left(), self._img_rect.top(),
                                        self._img_rect.width(),
                                        sel.top() - self._img_rect.top()), shade)
                painter.fillRect(QRectF(self._img_rect.left(), sel.bottom(),
                                        self._img_rect.width(),
                                        self._img_rect.bottom() - sel.bottom()), shade)
                painter.fillRect(QRectF(self._img_rect.left(), sel.top(),
                                        sel.left() - self._img_rect.left(),
                                        sel.height()), shade)
                painter.fillRect(QRectF(sel.right(), sel.top(),
                                        self._img_rect.right() - sel.right(),
                                        sel.height()), shade)

                painter.setPen(QPen(QColor("#d99a4a"), 2))   # 裁切框：琥珀金（theme.ACCENT）
                painter.drawRect(sel)
                painter.setPen(QPen(QColor(255, 255, 255, 90), 1,
                                    Qt.PenStyle.DashLine))
                for k in (1, 2):
                    gx = sel.left() + sel.width() * k / 3
                    gy = sel.top() + sel.height() * k / 3
                    painter.drawLine(QPointF(gx, sel.top()), QPointF(gx, sel.bottom()))
                    painter.drawLine(QPointF(sel.left(), gy), QPointF(sel.right(), gy))

    # ---- 交互 ----

    def wheelEvent(self, event):
        if not self.has_image():
            return super().wheelEvent(event)
        dy = event.angleDelta().y()
        if dy == 0:
            return super().wheelEvent(event)

        rect = self.contentsRect().adjusted(8, 8, -8, -8)
        area = rect.size()
        pix = self._styled
        if pix is None or area.width() <= 0 or area.height() <= 0:
            return super().wheelEvent(event)

        # “适应窗口”的实际显示比例。档位必须基于它来算，
        # 否则第一次滚轮会套用绝对档位（如 0.15）把画面突然缩小。
        fit_size = pix.size().scaled(area, Qt.AspectRatioMode.KeepAspectRatio)
        fit_scale = fit_size.width() / max(1, pix.width())
        cur = self._zoom if self._zoom > 0.0 else fit_scale

        if dy > 0:
            nxt = [s for s in ZOOM_STEPS if s > cur + 1e-6]
            if not nxt:
                event.accept()
                return
            target = nxt[0]
        else:
            # 缩小时最低回退到“适应窗口”，不会比它更小
            prev = [s for s in ZOOM_STEPS
                    if fit_scale - 1e-6 <= s < cur - 1e-6]
            if prev:
                target = prev[-1]
            elif cur > fit_scale + 1e-6:
                target = 0.0
            else:
                event.accept()
                return

        # 以鼠标位置为锚点缩放：鼠标下的画面点保持不动，避免跳动
        old_size = self._scaled_size(pix, area)
        ox = rect.center().x() - old_size.width() // 2 + int(self._offset.x())
        oy = rect.center().y() - old_size.height() // 2 + int(self._offset.y())
        ux = min(1.0, max(0.0, (event.position().x() - ox)
                           / max(1, old_size.width())))
        uy = min(1.0, max(0.0, (event.position().y() - oy)
                           / max(1, old_size.height())))

        self._zoom = target
        if target == 0.0:
            self._offset = QPointF(0.0, 0.0)      # 回适应窗口：居中
        else:
            new_size = self._scaled_size(pix, area)
            nx = event.position().x() - ux * new_size.width()
            ny = event.position().y() - uy * new_size.height()
            self._offset = QPointF(
                nx - (rect.center().x() - new_size.width() / 2.0),
                ny - (rect.center().y() - new_size.height() / 2.0))
            self._clamp_offset(new_size, area)
        self.update()
        self.zoom_changed.emit(self._zoom, self.is_original())
        event.accept()

    def set_pick_mode(self, on: bool):
        self._pick_mode = on
        if on:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def is_pick_mode(self) -> bool:
        return self._pick_mode

    def sample_original(self, pos) -> Optional[tuple[int, int, int]]:
        """把控件坐标换算成原图像素并取色"""
        pix = self._active_pixmap()
        src = self._original or pix
        if pix is None or src is None:
            return None

        rect = self.contentsRect().adjusted(8, 8, -8, -8)
        area = rect.size()
        if area.width() <= 0 or area.height() <= 0:
            return None

        size = self._scaled_size(pix, area)
        x = rect.center().x() - size.width() // 2 + int(self._offset.x())
        y = rect.center().y() - size.height() // 2 + int(self._offset.y())

        fx = (pos.x() - x) / max(1, size.width())
        fy = (pos.y() - y) / max(1, size.height())
        if not (0.0 <= fx < 1.0 and 0.0 <= fy < 1.0):
            return None

        ix = min(src.width() - 1, int(fx * src.width()))
        iy = min(src.height() - 1, int(fy * src.height()))
        color = src.copy(ix, iy, 1, 1).toImage().pixelColor(0, 0)
        return color.red(), color.green(), color.blue()

    def mousePressEvent(self, event):
        if self._split and self.has_image() and event.button() == Qt.MouseButton.LeftButton:
            self._split_drag = True
            self._update_split(event.position())
            return
        if self._crop_mode and event.button() == Qt.MouseButton.LeftButton:
            self._crop_start = QPointF(event.position())
            self._crop_end = QPointF(event.position())
            self.update()
            return
        if self._pick_mode and event.button() == Qt.MouseButton.LeftButton:
            rgb = self.sample_original(event.position())
            if rgb is not None:
                self.picked.emit(*rgb)
            return
        if self._zoom > 0.0 and self.has_image() and event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = QPointF(event.position())
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def _update_split(self, pos):
        rect = self._img_rect
        if rect.width() > 1:
            self._split_x = max(0.02, min(0.98, (pos.x() - rect.left()) / rect.width()))
        self.update()

    def mouseMoveEvent(self, event):
        if self._split_drag:
            self._update_split(event.position())
            return
        if self._crop_mode and self._crop_start is not None:
            self._crop_end = QPointF(event.position())
            self.update()
            return
        if self._drag_pos is not None:
            delta = event.position() - self._drag_pos
            self._drag_pos = QPointF(event.position())
            self._offset += delta
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._split_drag:
            self._split_drag = False
            return
        if self._crop_mode and self._crop_start is not None:
            self._crop_end = QPointF(event.position())
            self._commit_crop()
            return
        if self._drag_pos is not None:
            self._drag_pos = None
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._zoom > 0.0
                           else Qt.CursorShape.ArrowCursor)
        super().mouseReleaseEvent(event)

    def _commit_crop(self):
        """把控件上的选框换算成归一化裁切框"""
        rect = self._img_rect
        if rect.width() < 8 or rect.height() < 8:
            return
        sel = QRectF(self._crop_start, self._crop_end).normalized().intersected(rect)
        if sel.width() < 8 or sel.height() < 8:
            return
        x = (sel.left() - rect.left()) / rect.width()
        y = (sel.top() - rect.top()) / rect.height()
        w = sel.width() / rect.width()
        h = sel.height() / rect.height()
        self.crop_selected.emit(max(0.0, x), max(0.0, y),
                                min(1.0, w), min(1.0, h))
