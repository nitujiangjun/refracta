"""AI 功能相关对话框：API Key 设置 + 修图建议确认。"""
from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
    QVBoxLayout,
)

from ..ai import settings as ai_settings
from ..ai.deepseek import FIELD_LABELS
from .theme import QSS


class _PingWorker(QThread):
    """后台验证 Key / Base URL，避免阻塞界面。"""
    done = pyqtSignal(bool, str)

    def __init__(self, api_key: str, base_url: str, parent=None):
        super().__init__(parent)
        self._key = api_key
        self._url = base_url

    def run(self):
        try:
            from ..ai.deepseek import ping
            ping(self._key, self._url)
            self.done.emit(True, "连接成功，Key 可用")
        except Exception as e:
            self.done.emit(False, str(e))


class AISettingsDialog(QDialog):
    """DeepSeek API Key 设置（Password 回显，本机 QSettings 持久化）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 设置")
        self.setMinimumWidth(420)
        self.setStyleSheet(QSS)

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        tip = QLabel("填入 DeepSeek API Key，即可使用「AI 建议」功能。\n"
                     "Key 只保存在本机，不会上传或写入代码。")
        tip.setObjectName("HintText")
        tip.setWordWrap(True)
        v.addWidget(tip)

        v.addWidget(QLabel("API Key"))
        self.key_edit = QLineEdit(ai_settings.get_api_key())
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("sk-...")
        v.addWidget(self.key_edit)

        row = QHBoxLayout()
        self.show_cb = QCheckBox("显示 Key")
        self.show_cb.toggled.connect(self._toggle_visible)
        row.addWidget(self.show_cb)
        row.addStretch(1)
        self.test_btn = QPushButton("测试连接")
        self.test_btn.clicked.connect(self._test)
        row.addWidget(self.test_btn)
        v.addLayout(row)

        v.addWidget(QLabel("Base URL（一般无需修改）"))
        self.url_edit = QLineEdit(ai_settings.get_base_url())
        v.addWidget(self.url_edit)

        v.addSpacing(6)
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("ToolBtn")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.setObjectName("PrimaryBtn")
        ok.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        v.addLayout(btns)

        self._worker: _PingWorker | None = None

    def _toggle_visible(self, checked: bool):
        self.key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if checked
            else QLineEdit.EchoMode.Password)

    def _test(self):
        key = self.key_edit.text().strip()
        url = self.url_edit.text().strip() or ai_settings.DEFAULT_BASE_URL
        if not key:
            QMessageBox.warning(self, "测试连接", "请先填写 API Key。")
            return
        self.test_btn.setEnabled(False)
        self.test_btn.setText("测试中…")
        self._worker = _PingWorker(key, url, self)
        self._worker.done.connect(self._on_ping_done)
        self._worker.start()

    def _on_ping_done(self, ok: bool, msg: str):
        self.test_btn.setEnabled(True)
        self.test_btn.setText("测试连接")
        if ok:
            QMessageBox.information(self, "测试连接", msg)
        else:
            QMessageBox.warning(self, "测试连接失败", msg)

    def _save(self):
        ai_settings.set_api_key(self.key_edit.text().strip())
        ai_settings.set_base_url(self.url_edit.text().strip())
        self.accept()


class AiSuggestDialog(QDialog):
    """展示 AI 修图建议，用户确认后应用。"""

    def __init__(self, result: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 修图建议")
        self.setMinimumWidth(380)
        self.setStyleSheet(QSS)
        self._result = result

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        reason = result.get("reason") or ""
        if reason:
            lab = QLabel(f"💡 {reason}")
            lab.setWordWrap(True)
            lab.setStyleSheet("font-size:13px; font-weight:600;")
            v.addWidget(lab)

        params = result.get("params") or {}
        v.addWidget(QLabel("建议调整："))
        self.list_widget = QListWidget()
        if params:
            for key, val in params.items():
                label = FIELD_LABELS.get(key, key)
                QListWidgetItem(f"{label}：{val}", self.list_widget)
        else:
            QListWidgetItem("（参数保持不变）", self.list_widget)
        v.addWidget(self.list_widget)

        film = result.get("film") or ""
        if film:
            film_lab = QLabel(f"🎞 推荐套用胶片风格：{film}")
            film_lab.setObjectName("ParamValue")
            v.addWidget(film_lab)

        v.addSpacing(6)
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("ToolBtn")
        cancel.clicked.connect(self.reject)
        apply_btn = QPushButton("应用建议")
        apply_btn.setObjectName("PrimaryBtn")
        apply_btn.clicked.connect(self.accept)
        btns.addWidget(cancel)
        btns.addWidget(apply_btn)
        v.addLayout(btns)

    def result(self) -> dict:
        return self._result


class AiRankResultDialog(QDialog):
    """展示 AI 选片结果：排名 + 文件名 + 理由。"""

    def __init__(self, picks: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 选片结果")
        self.setMinimumWidth(480)
        self.setStyleSheet(QSS)

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        tip = QLabel("已按 AI 推荐顺序重排，缩略图左上角有排名角标"
                     "（鼠标悬停查看理由）。")
        tip.setObjectName("HintText")
        tip.setWordWrap(True)
        v.addWidget(tip)

        self.list_widget = QListWidget()
        for rank, name, reason in picks:
            text = f"#{rank}  {name}"
            if reason:
                text += f"   —— {reason}"
            QListWidgetItem(text, self.list_widget)
        v.addWidget(self.list_widget)

        v.addSpacing(4)
        btns = QHBoxLayout()
        btns.addStretch(1)
        close_btn = QPushButton("好的")
        close_btn.setObjectName("PrimaryBtn")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        v.addLayout(btns)


class AICommandDialog(QDialog):
    """输入自然语言修图指令；可选择对选中/全部照片批量执行。"""

    def __init__(self, count_hint: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 指令修图")
        self.setMinimumWidth(470)
        self.setStyleSheet(QSS)

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        tip = QLabel("用一句话描述想怎么调，例如："
                     "“调暖一点，压高光，加一点饱和”。" + count_hint)
        tip.setObjectName("HintText")
        tip.setWordWrap(True)
        v.addWidget(tip)

        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText(
            "调暖一点，压高光，加一点饱和\n转黑白\n提亮暗部，降低对比")
        self.edit.setFixedHeight(96)
        v.addWidget(self.edit)

        self.batch_check = QCheckBox("对选中 / 全部照片批量执行此指令")
        v.addWidget(self.batch_check)

        v.addSpacing(4)
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        go = QPushButton("执行")
        go.setObjectName("PrimaryBtn")
        go.clicked.connect(self._on_go)
        btns.addWidget(cancel)
        btns.addWidget(go)
        v.addLayout(btns)

    def _on_go(self):
        if not self.edit.toPlainText().strip():
            QMessageBox.information(self, "AI 指令修图", "请先输入修图指令。")
            return
        self.accept()

    def result(self) -> dict:
        return {"command": self.edit.toPlainText().strip(),
                "batch": self.batch_check.isChecked()}
