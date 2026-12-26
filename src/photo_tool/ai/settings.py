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


# ============================================================
# 生图服务商（按服务商分别存 Key / Base URL / 模型，切换不互相覆盖）
# ============================================================

def get_image_provider() -> str:
    return str(_settings().value("ai/image_provider", "") or "")


def set_image_provider(provider: str) -> None:
    _settings().setValue("ai/image_provider", provider or "")


def _image_value(provider: str, field: str) -> str:
    return str(_settings().value(f"ai/image/{provider}/{field}", "") or "")


def _set_image_value(provider: str, field: str, value: str) -> None:
    _settings().setValue(f"ai/image/{provider}/{field}", value or "")


def get_image_key(provider: str) -> str:
    return _image_value(provider, "key")


def set_image_key(provider: str, key: str) -> None:
    _set_image_value(provider, "key", key)


def get_image_base_url(provider: str) -> str:
    """返回用户填的 Base URL；空串表示用适配层里的默认值。"""
    return _image_value(provider, "base_url")


def set_image_base_url(provider: str, url: str) -> None:
    _set_image_value(provider, "base_url", url)


def get_image_model(provider: str) -> str:
    return _image_value(provider, "model")


def set_image_model(provider: str, model: str) -> None:
    _set_image_value(provider, "model", model)


def get_image_size() -> str:
    return str(_settings().value("ai/image_size", "") or "")


def set_image_size(size: str) -> None:
    _settings().setValue("ai/image_size", size or "")


def get_image_count() -> int:
    try:
        return int(_settings().value("ai/image_count", 2))
    except (TypeError, ValueError):
        return 2


def set_image_count(count: int) -> None:
    _settings().setValue("ai/image_count", int(count))
