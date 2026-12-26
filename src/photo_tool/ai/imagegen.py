"""生图 API 适配层：把「一句话 → 若干张图」抽成统一接口，不绑定任何一家。

设计取舍：
- 只用标准库 urllib，不引入新的第三方依赖；
- 服务商差异（同步 / 异步轮询、b64 回包 / URL 回包、图生图的传图方式）
  全部收口在 Profile 与几个内部函数里，界面只认 provider 名字；
- 任何一家返回格式异常都抛 RuntimeError，界面统一走「失败降级回本地铺色」。
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Profile:
    """一家生图服务的最小画像。"""
    key: str
    name: str
    base_url: str
    model: str
    mode: str = "sync"          # sync：一次请求直接拿图；async：先建任务再轮询
    image_input: str = "none"   # none：只能文生图；data_url / multipart：可传参考图
    native_n: bool = False      # 一次请求能否出多张（否则按张循环请求）
    sizes: tuple[str, ...] = ("1024x1024",)


# 顺序即设置面板下拉顺序；模型名都可在设置里改，这里只给一个能跑通的默认值
_PROFILES: dict[str, Profile] = {
    "ark": Profile(
        key="ark", name="火山方舟（豆包 Seedream）",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        model="doubao-seedream-4-0-250828",
        image_input="data_url",
        sizes=("1024x1024", "1152x864", "864x1152", "2048x2048"),
    ),
    "dashscope": Profile(
        key="dashscope", name="阿里云百炼（通义万相）",
        base_url="https://dashscope.aliyuncs.com/api/v1",
        model="wanx2.1-t2i-turbo",
        mode="async", native_n=True,
        sizes=("1024*1024", "1280*720", "720*1280"),
    ),
    "zhipu": Profile(
        key="zhipu", name="智谱（CogView）",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        model="cogview-3-flash",
        sizes=("1024x1024", "1344x768", "768x1344"),
    ),
    "openai": Profile(
        key="openai", name="OpenAI（gpt-image）",
        base_url="https://api.openai.com/v1",
        model="gpt-image-1",
        image_input="multipart", native_n=True,
        sizes=("1024x1024", "1536x1024", "1024x1536"),
    ),
}

DEFAULT_PROVIDER = "ark"
DEFAULT_COUNT = 2
MAX_COUNT = 4


def profiles() -> list[Profile]:
    return list(_PROFILES.values())


def profile_for(provider: str) -> Profile:
    return _PROFILES.get(provider or "", _PROFILES[DEFAULT_PROVIDER])


def model_names() -> dict[str, str]:
    return {p.key: p.name for p in _PROFILES.values()}


# ============================================================
# HTTP 小工具（全部 urllib，错误信息带回服务商原文）
# ============================================================

def _request(url: str, payload: Optional[dict], api_key: str,
             timeout: float, headers: Optional[dict] = None,
             raw: Optional[bytes] = None,
             method: str = "POST") -> dict:
    hdrs = {"Authorization": f"Bearer {api_key}"}
    if raw is not None:
        hdrs["Content-Type"] = (headers or {}).pop("Content-Type", "application/json")
        data = raw
    else:
        hdrs["Content-Type"] = "application/json"
        data = None if payload is None else json.dumps(
            payload, ensure_ascii=False).encode("utf-8")
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"请求失败 HTTP {e.code}：{detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误：{e.reason}") from e
    except json.JSONDecodeError as e:
        raise RuntimeError(f"返回不是 JSON：{e}") from e


def _download(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Z30-PhotoTool/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.URLError as e:
        raise RuntimeError(f"下载生成结果失败：{e.reason}") from e


def _multipart(fields: dict[str, str],
               files: list[tuple[str, str, str, bytes]]) -> tuple[bytes, str]:
    """手搓 multipart/form-data（urllib 没有现成封装）。"""
    boundary = "----Z30PhotoTool" + uuid.uuid4().hex
    buf = bytearray()
    for key, value in fields.items():
        buf += (f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{value}\r\n").encode("utf-8")
    for name, filename, mime, data in files:
        buf += (f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}";'
                f' filename="{filename}"\r\n'
                f"Content-Type: {mime}\r\n\r\n").encode("utf-8")
        buf += data
        buf += b"\r\n"
    buf += f"--{boundary}--\r\n".encode("utf-8")
    return bytes(buf), f"multipart/form-data; boundary={boundary}"


# ============================================================
# 各家差异：请求体 + 回包解析
# ============================================================

def _norm_size(provider: str, size: str, profile: Profile) -> str:
    size = (size or profile.sizes[0]).strip()
    return size.replace("x", "*") if provider == "dashscope" else size.replace("*", "x")


def _payload_sync(profile: Profile, model: str, prompt: str, size: str,
                  n: int, seed: Optional[int],
                  image_bytes: Optional[bytes]) -> dict:
    body: dict = {"model": model, "prompt": prompt}
    if size:
        body["size"] = _norm_size(profile.key, size, profile)
    if n > 1 and profile.native_n:
        body["n"] = n
    if seed is not None and profile.key != "openai":
        body["seed"] = int(seed)
    if image_bytes and profile.image_input == "data_url":
        b64 = base64.b64encode(image_bytes).decode("ascii")
        body["image"] = f"data:image/jpeg;base64,{b64}"
    return body


def _collect(body: dict, timeout: float) -> list[bytes]:
    """从 images/generations 的回包里取出图片字节（b64 或 URL 都认）。"""
    items = body.get("data") or []
    out: list[bytes] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        b64 = item.get("b64_json")
        if b64:
            out.append(base64.b64decode(b64))
            continue
        url = item.get("url")
        if url:
            out.append(_download(url, timeout))
    if not out:
        raise RuntimeError(f"没有取到图片：{str(body)[:300]}")
    return out


def _generate_sync(profile: Profile, api_key: str, base: str, model: str,
                   prompt: str, size: str, n: int, seed: Optional[int],
                   image_bytes: Optional[bytes], timeout: float) -> list[bytes]:
    if profile.image_input == "multipart" and image_bytes:
        fields = {"model": model, "prompt": prompt, "n": str(max(1, n))}
        size_norm = _norm_size(profile.key, size, profile)
        if size_norm:
            fields["size"] = size_norm
        raw, ctype = _multipart(
            fields, [("image", "reference.jpg", "image/jpeg", image_bytes)])
        body = _request(base + "/images/edits", None, api_key, timeout,
                        headers={"Content-Type": ctype}, raw=raw)
        return _collect(body, timeout)

    body = _request(base + "/images/generations",
                    _payload_sync(profile, model, prompt, size, n, seed,
                                  image_bytes),
                    api_key, timeout)
    return _collect(body, timeout)


def _generate_async(profile: Profile, api_key: str, base: str, model: str,
                    prompt: str, size: str, n: int, seed: Optional[int],
                    timeout: float) -> list[bytes]:
    """通义万相：先建异步任务，再按 task_id 轮询。"""
    size_norm = _norm_size(profile.key, size, profile)
    params: dict = {"size": size_norm, "n": max(1, n), "prompt_extend": True}
    if seed is not None:
        params["seed"] = int(seed)
    created = _request(
        base + "/services/aigc/text2image/image-synthesis",
        {"model": model, "input": {"prompt": prompt}, "parameters": params},
        api_key, timeout, headers={"X-DashScope-Async": "enable"})
    task_id = (created.get("output") or {}).get("task_id")
    if not task_id:
        raise RuntimeError(f"没拿到 task_id：{str(created)[:300]}")

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(2.0)
        info = _request(base + f"/tasks/{task_id}", None, api_key,
                        min(30.0, timeout), method="GET")
        out = info.get("output") or {}
        status = str(out.get("task_status") or "").upper()
        if status == "SUCCEEDED":
            urls = [r.get("url") for r in (out.get("results") or [])
                    if isinstance(r, dict) and r.get("url")]
            if not urls:
                raise RuntimeError(f"任务成功但没有图片：{str(info)[:300]}")
            return [_download(u, timeout) for u in urls]
        if status in ("FAILED", "CANCELED", "UNKNOWN"):
            raise RuntimeError(
                f"生成失败（{status}）：{out.get('message') or str(info)[:200]}")
    raise RuntimeError("生成超时，服务商一直没有返回结果")


# ============================================================
# 对外入口
# ============================================================

def generate(provider: str, api_key: str, base_url: str = "", model: str = "",
             prompt: str = "", image_bytes: Optional[bytes] = None,
             size: str = "", seed: Optional[int] = None, n: int = 1,
             timeout: float = 240.0) -> list[bytes]:
    """生成图片，返回图片字节列表（JPEG / PNG 原样）。

    不支持的组合会自动降级：服务商不吃参考图就只发文字；没有原生 n 就按张循环。
    单张失败不影响已成功的候选，全部失败才抛错。
    """
    profile = profile_for(provider)
    base = (base_url or profile.base_url).strip().rstrip("/")
    model = (model or profile.model).strip()
    prompt = (prompt or "").strip()
    if not api_key:
        raise RuntimeError("缺少 API Key，先在设置里填好生图服务商的 Key。")
    if not prompt:
        raise RuntimeError("提示词为空，先写一句想要什么画面。")
    n = max(1, min(MAX_COUNT, int(n or 1)))
    if profile.image_input == "none":
        image_bytes = None

    def once(k: int) -> list[bytes]:
        if profile.mode == "async":
            return _generate_async(profile, api_key, base, model, prompt,
                                   size, k, seed, timeout)
        return _generate_sync(profile, api_key, base, model, prompt, size, k,
                              seed, image_bytes, timeout)

    if profile.native_n:
        return once(n)

    out: list[bytes] = []
    last_error: Optional[Exception] = None
    for i in range(n):                      # 无原生 n：一张一张要
        try:
            out.extend(once(1))
        except Exception as e:
            last_error = e
    if not out and last_error is not None:
        raise last_error
    return out
