"""AI 相关配置的本地持久化（QSettings）。

所有读写都收口到本模块，避免业务代码里散落 settings.value 调用，
也避免 QSettings 作用域 / 组织名应用名不一致导致"写了读不到"。
"""
from __future__ import annotations

from PyQt6.QtCore import QSettings

_ORG = "Z30"
_APP = "PhotoTool"

DEFAULT_BASE_URL = "https://api.deepseek.com"


def _settings() -> QSettings:
    """每次构造一个新实例，保证读到的是磁盘最新值（无缓存歧义）。"""
    return QSettings(_ORG, _APP)


def get_api_key() -> str:
    return str(_settings().value("ai/deepseek_api_key", "") or "")


def set_api_key(key: str) -> None:
    _settings().setValue("ai/deepseek_api_key", key or "")


def get_base_url() -> str:
    return str(_settings().value("ai/deepseek_base_url", DEFAULT_BASE_URL)
               or DEFAULT_BASE_URL)


def set_base_url(url: str) -> None:
    _settings().setValue("ai/deepseek_base_url", url or DEFAULT_BASE_URL)
