"""SpektraLab 内置 CLI 封装

本机安装的 SpektraLab for Windows 自带 agent CLI（agents/agent.mjs），
可用能力：
    status / schema / stocks / recipes
    info FILE / get FILE / edit FILE --patch JSON / reset FILE
    process FILE / latitude FILE / place FILE --highlight X --shadow Y
    preview FILE -o OUT.jpg / export FILE --recipe NAME --to DIR

调用前需在 SpektraLab → 设置 → Agents 打开「命令行与代理访问」。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional


class SpektraLabError(RuntimeError):
    """SpektraLab 调用失败（含 Agents 未开启、格式不支持等）"""


def _candidates() -> list[Path]:
    paths: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        paths.append(Path(local) / "SpektraLab" / "spektralab-cli.cmd")
    paths.append(Path.home() / ".local" / "bin" / "spektralab.cmd")
    return paths


def find_cli() -> Optional[Path]:
    for p in _candidates():
        if p.exists():
            return p
    which = shutil.which("spektralab")
    return Path(which) if which else None


def is_installed() -> bool:
    return find_cli() is not None


def _run(args: list[str], timeout: int = 300) -> dict:
    cli = find_cli()
    if cli is None:
        raise SpektraLabError("未找到 SpektraLab CLI，请先安装 SpektraLab for Windows")

    try:
        proc = subprocess.run(
            ["cmd", "/c", str(cli), *[str(a) for a in args]],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise SpektraLabError(f"SpektraLab 处理超时（{args[0]}）")

    out = (proc.stdout or "").strip()
    line = out.splitlines()[-1] if out else ""

    if not line:
        detail = (proc.stderr or "").strip()
        raise SpektraLabError(detail or "SpektraLab 没有返回结果")

    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        raise SpektraLabError(f"SpektraLab 返回无法解析：{line[:200]}")

    if not data.get("ok"):
        msg = data.get("error") or (proc.stderr or "").strip() or "未知错误"
        if "Settings > Agents" in msg:
            msg = "请在 SpektraLab → 设置 → Agents 中开启「命令行与代理访问」"
        raise SpektraLabError(msg)
    return data


# ---------------- 基础查询 ----------------

def status() -> dict:
    return _run(["status"], timeout=30)


def agents_enabled() -> bool:
    try:
        return bool(status().get("enabled"))
    except SpektraLabError:
        return False


def stocks() -> list[dict]:
    return _run(["stocks"], timeout=60).get("stocks", [])


def recipes() -> list[dict]:
    data = _run(["recipes"], timeout=60)
    for key in ("recipes", "items"):
        if isinstance(data.get(key), list):
            return data[key]
    return []


def schema() -> dict:
    return _run(["schema"], timeout=60)


# ---------------- 单张照片 ----------------

def info(path: Path) -> dict:
    return _run(["info", str(path)])


def get_edit(path: Path) -> dict:
    return _run(["get", str(path)])


def edit(path: Path, patch: dict) -> dict:
    """严格 JSON merge patch：只写合法字段，原图不被覆盖"""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                     encoding="utf-8") as f:
        json.dump(patch, f, ensure_ascii=False)
        tmp = f.name
    try:
        return _run(["edit", str(path), "--patch", "@" + tmp], timeout=300)
    finally:
        try:
            Path(tmp).unlink()
        except OSError:
            pass


def reset(path: Path) -> dict:
    return _run(["reset", str(path)], timeout=300)


def process(path: Path) -> dict:
    """显影 + 测光 + 解算滤色片，清空 Y/M 偏移"""
    return _run(["process", str(path)], timeout=600)


def latitude(path: Path) -> dict:
    return _run(["latitude", str(path)], timeout=600)


def place(path: Path, highlight: float, shadow: float) -> dict:
    """场景宽容度放置：高光/阴影各 0~6 档"""
    return _run(["place", str(path),
                 "--highlight", f"{highlight:.3f}",
                 "--shadow", f"{shadow:.3f}"], timeout=600)


def preview(path: Path, out: Path, long_edge: int = 1600) -> Path:
    out = Path(out)
    if out.exists():
        out.unlink()
    _run(["preview", str(path), "-o", str(out),
          "--long-edge", str(int(long_edge))], timeout=600)
    return out


def export(path: Path, recipe: Optional[str] = None,
           folder: Optional[Path] = None) -> dict:
    args = ["export", str(path)]
    if recipe:
        args += ["--recipe", recipe]
    if folder:
        args += ["--to", str(folder)]
    return _run(args, timeout=900)
