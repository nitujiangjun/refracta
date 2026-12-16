"""专业修图面板控件：折叠分组、参数滑块、直方图、曲线编辑器

设计取向：
- 参数行统一为「名称 + 滑杆 + 数值」；双击归零，按下滑块才记撤销历史，
  拖动过程只走低频草稿预览，松手才出全清渲染（见 main_window 的调度）
- 分组可折叠，减少右侧面板的滚动疲劳
- 直方图 / 曲线全部自绘，不引入额外图形依赖
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QStyle,
    QStyleOptionSlider, QVBoxLayout, QWidget,
)

from ..adjust import DEFAULT_CURVE
from .theme import ACCENT, ACCENT_2, BORDER


# ============================================================
# 折叠分组
# ============================================================

class Section(QWidget):
    """可折叠的参数分组：标题可点击展开/收起，右侧一键归零"""

    reset_requested = pyqtSignal()
    toggled = pyqtSignal(bool)

    def __init__(self, title: str, expanded: bool = True, parent=None,
                 resettable: bool = True):
        super().__init__(parent)
        self._title = title
        self._expanded = expanded

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head_row = QWidget()
        head_row.setObjectName("SectionHead")
        h = QHBoxLayout(head_row)
        h.setContentsMargins(8, 0, 6, 0)
        h.setSpacing(4)

        self.head_btn = QPushButton()
        self.head_btn.setObjectName("SectionHeader")
        self.head_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.head_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.head_btn.clicked.connect(self._on_head_clicked)
        h.addWidget(self.head_btn, 1)

        self.reset_btn = QPushButton("↺")
        self.reset_btn.setObjectName("SectionReset")
        self.reset_btn.setFixedSize(20, 20)
        self.reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reset_btn.setToolTip(f"重置「{title}」")
        self.reset_btn.clicked.connect(self.reset_requested)
        self.reset_btn.setVisible(resettable)
        h.addWidget(self.reset_btn)

        outer.addWidget(head_row)

        self.body = QWidget()
        self.body.setObjectName("SectionBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(10, 2, 8, 10)
        self.body_layout.setSpacing(0)
        outer.addWidget(self.body)

        self.set_expanded(expanded)

    def add_widget(self, w: QWidget):
        self.body_layout.addWidget(w)

    def _on_head_clicked(self):
        self.set_expanded(not self._expanded)
        self.toggled.emit(self._expanded)

    def set_expanded(self, on: bool):
        self._expanded = bool(on)
        self.body.setVisible(self._expanded)
        self.head_btn.setText(f"{'▾' if self._expanded else '▸'}  {self._title}")
        self.head_btn.setProperty("collapsed", "false" if self._expanded else "true")
        self.head_btn.style().unpolish(self.head_btn)
        self.head_btn.style().polish(self.head_btn)

    def is_expanded(self) -> bool:
        return self._expanded

    def set_reset_enabled(self, on: bool):
        self.reset_btn.setVisible(on)


# ============================================================
# 滑块行
# ============================================================

class ProSlider(QSlider):
    """自绘滑杆：底轨 + 由默认值向当前值填充 + 中心刻线，双击归零

    鼠标映射沿用 QSlider 自身逻辑（QStyle 的 groove / 手柄尺寸），
    所以绘制的位置和点击落点保持一致。
    """

    def __init__(self, lo: int = -100, hi: int = 100, default: int = 0,
                 parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(lo, hi)
        self._default = default
        self.setFixedHeight(18)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_default(self, value: int):
        self._default = value
        self.update()

    # ---- 几何换算 ----

    def _groove(self) -> QRectF:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        r = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt,
            QStyle.SubControl.SC_SliderGroove, self)
        return QRectF(r)

    def _handle_width(self) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        w = self.style().pixelMetric(
            QStyle.PixelMetric.PM_SliderLength, opt, self)
        return max(8, int(w))

    def _x_of(self, value: int) -> float:
        groove = self._groove()
        span = max(1, int(groove.width()) - self._handle_width())
        x = QStyle.sliderPositionFromValue(
            self.minimum(), self.maximum(), int(value), span)
        return groove.left() + self._handle_width() / 2.0 + x

    # ---- 绘制 ----

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        groove = self._groove()
        cy = groove.center().y()
        left = groove.left() + 1.0
        right = groove.right() - 1.0

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#322c22"))
        p.drawRoundedRect(QRectF(left, cy - 2.0, max(1.0, right - left), 4.0), 2, 2)

        hx = self._x_of(self.value())
        ax = self._x_of(self._default)
        a, b = (hx, ax) if hx < ax else (ax, hx)
        if abs(b - a) > 0.6:
            grad = QLinearGradient(a, 0.0, b, 0.0)
            grad.setColorAt(0.0, QColor(ACCENT_2))
            grad.setColorAt(1.0, QColor(ACCENT))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(a, cy - 2.0, b - a, 4.0), 2, 2)

        # 默认值刻线（双极滑块就是中点）
        p.setPen(QPen(QColor(168, 154, 130, 110), 1))
        p.drawLine(QPointF(ax, cy - 4.5), QPointF(ax, cy + 4.5))

        # 手柄
        p.setPen(QPen(QColor("#0f0d0a"), 2))
        p.setBrush(QColor("#ece3d3") if self.isEnabled() else QColor("#756a55"))
        p.drawEllipse(QPointF(hx, cy), 5.6, 5.6)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self._default)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class SliderRow(QWidget):
    """参数行：名称 / 滑杆 / 数值（数值高亮表示已改动）"""

    value_changed = pyqtSignal(int)
    editing_started = pyqtSignal()
    editing_finished = pyqtSignal()

    def __init__(self, label: str, lo: int, hi: int, default: int = 0,
                 fmt: str = "int", parent=None):
        super().__init__(parent)
        self._fmt = fmt
        self._default = default
        self._bipolar = lo < 0
        self._sync = False

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 1, 0, 1)
        lay.setSpacing(8)

        self.name_label = QLabel(label)
        self.name_label.setObjectName("ParamName")
        self.name_label.setFixedWidth(56)
        lay.addWidget(self.name_label)

        self.slider = ProSlider(lo, hi, default)
        self.slider.setMinimumWidth(48)
        lay.addWidget(self.slider, 1)

        self.value_label = QLabel(self._text(default))
        self.value_label.setObjectName("ParamValue")
        self.value_label.setProperty("changed", "false")
        self.value_label.setFixedWidth(48)
        self.value_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.value_label)

        self.slider.valueChanged.connect(self._on_value_changed)
        self.slider.sliderPressed.connect(self.editing_started)
        self.slider.sliderReleased.connect(self.editing_finished)

    # ---- 显示 ----

    def _text(self, value: int) -> str:
        if self._fmt == "ev":
            return f"{value / 100.0:+.2f}"
        if self._fmt == "deg":
            return f"{value / 100.0:+.2f}°"
        if self._fmt == "pct":
            return f"{value}%"
        if self._bipolar:
            return "0" if value == 0 else f"{value:+d}"
        return str(value)

    def _paint_state(self, value: int):
        changed = value != self._default
        self.value_label.setProperty("changed", "true" if changed else "false")
        self.value_label.style().unpolish(self.value_label)
        self.value_label.style().polish(self.value_label)

    # ---- 交互 ----

    def _on_value_changed(self, value: int):
        if self._sync:
            return
        self.value_label.setText(self._text(value))
        self._paint_state(value)
        self.value_changed.emit(value)

    def set_value(self, value: int):
        """外部回填（不触发 value_changed）"""
        self._sync = True
        self.slider.setValue(int(value))
        self.value_label.setText(self._text(int(value)))
        self._paint_state(int(value))
        self._sync = False

    def value(self) -> int:
        return self.slider.value()

    def set_enabled(self, on: bool):
        self.slider.setEnabled(on)
        self.setEnabled(on)


# ============================================================
# 直方图
# ============================================================

class HistogramView(QWidget):
    """RGB + 亮度直方图（数据由预览线程算好，这里只负责画）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._data: Optional[dict] = None
        self.setMinimumHeight(92)
        self.setMaximumHeight(112)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_data(self, data: Optional[dict]):
        self._data = data
        self.update()

    def clear(self):
        self._data = None
        self.update()

    def _channel_path(self, arr, inner: QRectF, closed: bool = True) -> QPainterPath:
        path = QPainterPath()
        if arr is None or len(arr) == 0:
            return path
        n = len(arr)
        path.moveTo(inner.left(), inner.bottom())
        for i, v in enumerate(arr):
            x = inner.left() + inner.width() * i / max(1, n - 1)
            y = inner.bottom() - inner.height() * min(1.0, float(v))
            path.lineTo(x, y)
        if closed:
            path.lineTo(inner.right(), inner.bottom())
            path.closeSubpath()
        return path

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        box = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(BORDER), 1))
        p.setBrush(QColor("#0f0d0a"))
        p.drawRoundedRect(box, 6, 6)

        inner = box.adjusted(7, 7, -7, -7)
        data = self._data

        if not data:
            p.setPen(QColor("#5c4f3c"))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, "暂无直方图")
            return

        p.setPen(QPen(QColor(255, 255, 255, 16), 1))
        for i in range(1, 4):
            y = inner.top() + inner.height() * i / 4.0
            p.drawLine(QPointF(inner.left(), y), QPointF(inner.right(), y))

        # RGB 叠加用加法混合，接近专业软件观感
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        p.setPen(Qt.PenStyle.NoPen)
        for key, color in (("r", QColor(210, 70, 70, 130)),
                           ("g", QColor(70, 200, 110, 130)),
                           ("b", QColor(80, 130, 235, 130))):
            arr = data.get(key)
            if arr is None:
                continue
            p.setBrush(color)
            p.drawPath(self._channel_path(arr, inner))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        lum = data.get("l")
        if lum is not None:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(235, 240, 250, 150), 1.1))
            p.drawPath(self._channel_path(lum, inner, closed=False))

        # 死黑 / 死白占比标记
        clip_lo = float(data.get("clip_lo") or 0.0)
        clip_hi = float(data.get("clip_hi") or 0.0)
        if clip_lo > 0.003:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(90, 140, 255, 190))
            p.drawRect(QRectF(inner.left(), inner.top(), 2.5, inner.height() * min(1.0, clip_lo * 12)))
        if clip_hi > 0.003:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 90, 90, 190))
            p.drawRect(QRectF(inner.right() - 2.5, inner.top(), 2.5, inner.height() * min(1.0, clip_hi * 12)))


# ============================================================
# 曲线编辑器（7 点，纵向拖动）
# ============================================================

class CurveEditor(QWidget):
    """色调曲线：拖动 7 个采样点改变影调映射，双击复位"""

    curve_changed = pyqtSignal(list)
    editing_started = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(146)
        self.setMaximumHeight(172)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setToolTip("拖动控制点调整曲线，双击复位")
        self._points = list(DEFAULT_CURVE)
        self._drag = -1
        self._sync = False

    # ---- 数据 ----

    def curve(self) -> list[float]:
        return list(self._points)

    def set_curve(self, curve):
        pts = list(curve) if curve and len(curve) == len(DEFAULT_CURVE) \
            else list(DEFAULT_CURVE)
        self._sync = True
        self._points = [max(0.0, min(1.0, float(v))) for v in pts]
        self._sync = False
        self.update()

    def reset(self):
        self.set_curve(DEFAULT_CURVE)
        self.curve_changed.emit(self.curve())

    def _plot(self) -> QRectF:
        return QRectF(self.rect()).adjusted(9, 9, -9, -9)

    # ---- 绘制 ----

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        box = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(BORDER), 1))
        p.setBrush(QColor("#0f0d0a"))
        p.drawRoundedRect(box, 6, 6)

        plot = self._plot()

        p.setPen(QPen(QColor(255, 255, 255, 16), 1))
        for i in range(1, 4):
            x = plot.left() + plot.width() * i / 4.0
            y = plot.top() + plot.height() * i / 4.0
            p.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

        p.setPen(QPen(QColor(255, 255, 255, 26), 1, Qt.PenStyle.DashLine))
        p.drawLine(plot.bottomLeft(), plot.topRight())

        n = len(self._points)
        path = QPainterPath()
        for i, v in enumerate(self._points):
            x = plot.left() + plot.width() * i / max(1, n - 1)
            y = plot.bottom() - plot.height() * v
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(ACCENT), 1.8))
        p.drawPath(path)

        for i, v in enumerate(self._points):
            x = plot.left() + plot.width() * i / max(1, n - 1)
            y = plot.bottom() - plot.height() * v
            p.setPen(QPen(QColor("#0f0d0a"), 1.5))
            p.setBrush(QColor("#ffffff") if i == self._drag else QColor(ACCENT))
            p.drawEllipse(QPointF(x, y), 3.4, 3.4)

    # ---- 交互 ----

    def _nearest(self, pos) -> int:
        plot = self._plot()
        n = len(self._points)
        best, best_d = -1, 1e9
        for i in range(n):
            x = plot.left() + plot.width() * i / max(1, n - 1)
            d = abs(pos.x() - x)
            if d < best_d:
                best, best_d = i, d
        return best if best_d <= max(16.0, plot.width() / (n - 1) / 2.0) else -1

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        idx = self._nearest(event.position())
        if idx < 0:
            return
        self._drag = idx
        self.editing_started.emit()
        self._apply_point(event.position())
        event.accept()

    def mouseMoveEvent(self, event):
        if self._drag < 0:
            return
        self._apply_point(event.position())
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._drag >= 0:
            self._drag = -1
            self.update()
            event.accept()

    def mouseDoubleClickEvent(self, event):
        self.reset()
        event.accept()

    def _apply_point(self, pos):
        plot = self._plot()
        if plot.height() <= 1:
            return
        v = (plot.bottom() - pos.y()) / plot.height()
        self._points[self._drag] = max(0.0, min(1.0, v))
        self.update()
        self.curve_changed.emit(self.curve())
