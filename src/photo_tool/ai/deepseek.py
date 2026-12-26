"""DeepSeek 视觉模型接入：给当前照片出修图建议。

用标准库 urllib 直连 OpenAI 兼容端点（不新增第三方依赖）。
`deepseek-flash` 支持图像输入，返回 JSON 结构的调色建议，
再由 clean_params 清洗 / 限幅后映射到 AdjustParams。
"""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request

# 字段中文名（给建议对话框展示用），顺序即展示顺序
FIELD_LABELS: dict[str, str] = {
    "exposure": "曝光",
    "contrast": "对比",
    "highlights": "高光",
    "shadows": "阴影",
    "whites": "白色",
    "blacks": "黑色",
    "temp": "色温",
    "tint": "色调",
    "vibrance": "自然饱和",
    "saturation": "饱和",
    "dehaze": "除雾",
    "clarity": "清晰度",
    "sharpen": "锐化",
    "denoise_luma": "亮度降噪",
    "denoise_chroma": "色噪降噪",
    "skin_protect": "肤色保护",
    "whiten": "美白",
    "smooth_skin": "柔肤",
    "local_boost": "局部曝光",
    "subject_pop": "主体突出",
    "ai_lowlight": "低光增强",
}

# 合法取值范围（用于限幅，防模型给飞）
FIELD_RANGES: dict[str, tuple[float, float]] = {
    "temp": (-100.0, 100.0),
    "tint": (-100.0, 100.0),
    "exposure": (-3.0, 3.0),
    "contrast": (-100.0, 100.0),
    "highlights": (-100.0, 100.0),
    "shadows": (-100.0, 100.0),
    "whites": (-100.0, 100.0),
    "blacks": (-100.0, 100.0),
    "vibrance": (-100.0, 100.0),
    "saturation": (-100.0, 100.0),
    "dehaze": (-100.0, 100.0),
    "clarity": (0.0, 100.0),
    "sharpen": (0.0, 100.0),
    "denoise_luma": (0.0, 100.0),
    "denoise_chroma": (0.0, 100.0),
    "skin_protect": (0.0, 100.0),
    "whiten": (0.0, 100.0),
    "smooth_skin": (0.0, 100.0),
    "local_boost": (0.0, 100.0),
    "subject_pop": (0.0, 100.0),
    "ai_lowlight": (0.0, 100.0),
}


def _field_catalog() -> str:
    """把可调字段及其范围拼成提示词里的清单。"""
    lines = []
    for key, label in FIELD_LABELS.items():
        lo, hi = FIELD_RANGES[key]
        if key == "exposure":
            lines.append(f'- {key}（{label}）：{lo}~{hi}，单位 EV')
        elif lo >= 0:
            lines.append(f'- {key}（{label}）：{int(lo)}~{int(hi)}')
        else:
            lines.append(f'- {key}（{label}）：{int(lo)}~{int(hi)}')
    return "\n".join(lines)


SYSTEM_PROMPT = f"""你是资深摄影后期修图师，熟悉 Lightroom 风格的 RAW 调色。
请根据图片内容给出自然、克制、不过度的调色建议。

只能调整以下字段（取值范围必须严格遵守）：
{_field_catalog()}

输出要求（非常重要）：
1. 只输出一个 JSON 对象，不要任何解释、不要 markdown 代码围栏、不要多余文字。
2. JSON 结构固定为：
   {{"params": {{...}} , "film": "风格名或空字符串", "reason": "一句话调整思路"}}
3. params 里只写需要改动的字段；保持默认值（0）的字段不要出现。
4. exposure 用 EV（如 0.3、-0.5）；其余字段给整数。
5. 不要建议 rotation / curve / crop。
6. film 只能从用户给出的"可选胶片风格"列表里选一个最贴合的；没有合适的就填空字符串 ""。
7. 避免过饱和、过强对比、死黑死白；人像优先保护肤色。"""


def clean_params(raw: dict) -> dict:
    """把模型返回的参数字典清洗成合法的 {字段: float}。"""
    out: dict[str, float] = {}
    if not isinstance(raw, dict):
        return out
    for key, val in raw.items():
        if key not in FIELD_RANGES:
            continue
        try:
            fval = float(val)
        except (TypeError, ValueError):
            continue
        lo, hi = FIELD_RANGES[key]
        fval = max(lo, min(hi, fval))
        if abs(fval) < 1e-6:
            continue            # 0 不必回传
        out[key] = round(fval, 2)
    return out


def _post(url: str, payload: dict, api_key: str, timeout: float) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"请求失败 HTTP {e.code}：{detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络错误：{e.reason}") from e


def ping(api_key: str, base_url: str, timeout: float = 15.0) -> None:
    """用最小文本请求验证 Key / Base URL 是否可用，失败抛异常。"""
    body = _post(
        base_url.rstrip("/") + "/chat/completions",
        {"model": "deepseek-chat", "max_tokens": 5,
         "messages": [{"role": "user", "content": "ping"}]},
        api_key, timeout,
    )
    if "choices" not in body:
        raise RuntimeError(f"返回格式异常：{str(body)[:200]}")


def _image_chat(image_bytes: bytes, system: str, user_text: str,
                api_key: str, base_url: str, max_tokens: int,
                temperature: float, timeout: float) -> str:
    """发图 + 文本给 deepseek-flash，返回模型原始文本内容（统一入口）。"""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    body = _post(
        base_url.rstrip("/") + "/chat/completions",
        {
            "model": "deepseek-flash",
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/jpeg;base64,{b64}",
                                   "detail": "low"}},
                ]},
            ],
        },
        api_key, timeout,
    )
    try:
        return body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(f"返回格式异常：{str(body)[:200]}") from e


def suggest_edits(image_bytes: bytes, api_key: str, base_url: str,
                  available_styles: list[str], timeout: float = 40.0) -> dict:
    """给一张 JPEG 字节图，返回 {"params":..., "film":..., "reason":...}。"""
    styles_text = "、".join(available_styles) if available_styles else "（无）"
    user_text = (
        f"可选胶片风格：{styles_text}\n"
        "请分析这张照片并给出修图建议，按要求输出 JSON。"
    )
    content = _image_chat(image_bytes, SYSTEM_PROMPT, user_text,
                          api_key, base_url, 1200, 0.4, timeout)
    return _parse_suggestion(content, available_styles)


def apply_command(image_bytes: bytes, command: str, api_key: str, base_url: str,
                  available_styles: list[str], timeout: float = 40.0) -> dict:
    """按用户的自然语言修图指令调整，返回 {"params":..., "film":..., "reason":...}。

    与 suggest_edits 共用字段约束与清洗，区别是 user prompt 以用户指令为核心，
    模型应严格执行指令（如"调暖、压高光、加一点饱和"）而非自由发挥。
    """
    command = (command or "").strip()
    styles_text = "、".join(available_styles) if available_styles else "（无）"
    user_text = (
        f"用户修图指令：{command}\n"
        f"可选胶片风格：{styles_text}\n"
        "请严格按用户指令调整这张照片，只改指令涉及的字段，"
        "其余保持默认，按要求输出 JSON。"
    )
    content = _image_chat(image_bytes, SYSTEM_PROMPT, user_text,
                          api_key, base_url, 1200, 0.4, timeout)
    return _parse_suggestion(content, available_styles)


def _parse_suggestion(content: str, available_styles: list[str]) -> dict:
    data = _extract_json(content)
    if not isinstance(data, dict):
        raise RuntimeError(f"AI 返回无法解析为 JSON：{content[:200]}")
    params = clean_params(data.get("params") or {})
    film = str(data.get("film") or "").strip()
    if available_styles and film and film not in available_styles:
        film = ""                          # 模型编了个不存在的风格，忽略
    reason = str(data.get("reason") or "").strip()
    return {"params": params, "film": film, "reason": reason}


def _extract_json(text: str):
    """容错解析：先直解，失败则剥 markdown 围栏，再失败取首尾大括号片段。"""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
        nl = text.find("\n")
        if nl != -1 and "{" not in text[:nl]:
            text = text[nl + 1:]
    try:
        return json.loads(text)
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            return None
    return None


# ============================================================
# 智能标签：给一张照片打内容标签 + 一句话说明
# ============================================================

_TAG_SYSTEM = """你是照片标注助手。观察这张照片，给出简洁的内容标签和一句话说明。
只输出一个 JSON 对象，不要任何解释、不要 markdown 代码围栏。
结构固定为：
{"tags": ["人像", "夜景", ...], "caption": "一句话画面描述"}
- tags：3~8 个简短中文关键词，覆盖 场景 / 主体 / 光线 / 色调 / 构图，每个不超过 6 个字。
- caption：不超过 30 字的客观画面描述。"""


def tag_photo(image_bytes: bytes, api_key: str, base_url: str,
              timeout: float = 30.0) -> dict:
    """给一张 JPEG 字节图打标签，返回 {"tags":[str], "caption":str}。"""
    content = _image_chat(image_bytes, _TAG_SYSTEM,
                          "请给这张照片打标签并输出 JSON。",
                          api_key, base_url, 500, 0.3, timeout)
    return _parse_tags(content)


def _parse_tags(text: str) -> dict:
    data = _extract_json(text)
    tags: list[str] = []
    caption = ""
    if isinstance(data, dict):
        raw = data.get("tags") or []
        if isinstance(raw, list):
            for t in raw:
                s = str(t).strip()
                if s and s not in tags:
                    tags.append(s[:8])
        caption = str(data.get("caption") or "").strip()[:40]
    if not tags:
        raise RuntimeError(f"AI 未返回有效标签：{text[:200]}")
    return {"tags": tags, "caption": caption}


# ============================================================
# 批量选片：给一组缩略图排序，返回从好到差的索引顺序 + 理由
# ============================================================

_RANK_BATCH = 24      # 单次请求最多图片数（控制上下文与成本）
_RANK_MAX = 120       # 一次排序总上限，超出提示用户先框选

_RANK_SYSTEM = """你是资深图片编辑，负责从一组照片中挑出最佳作品并排序。
综合考虑：构图、主体瞬间 / 表情、曝光与焦点、画面叙事感。
只输出一个 JSON 对象，不要任何解释、不要 markdown 代码围栏。
结构固定为：
{"order": [3, 1, 7, ...], "reasons": {"3": "一句话理由", "1": "..."}}
- order 必须包含所有照片编号 0 到 N-1，每个恰好一次，从最好到最差排列。
- reasons 只给前几张的简短理由（一句话），键用照片编号的字符串形式。"""


def rank_photos(images: list[bytes], api_key: str, base_url: str,
                top_reasons: int = 12, timeout: float = 60.0) -> dict:
    """对一组 JPEG 字节图排序，返回 {"order":[...], "reasons":{...}}。

    order 是 0-based 索引（对应输入顺序），从最好到最差；
    reasons 是 {索引: 理由}。图片过多时内部分块排序再轮询合并。
    """
    n = len(images)
    if n == 0:
        return {"order": [], "reasons": {}}
    if n > _RANK_MAX:
        raise RuntimeError(
            f"一次最多排序 {_RANK_MAX} 张，当前 {n} 张。请先框选一部分再试。")
    if n <= _RANK_BATCH:
        return _rank_batch(images, api_key, base_url, top_reasons, timeout)

    # 分块排序，再按名次轮询合并（每块第 1 名 → 每块第 2 名 → …）
    chunks = [images[i:i + _RANK_BATCH] for i in range(0, n, _RANK_BATCH)]
    ordered_chunks: list[list[int]] = []
    reasons: dict[int, str] = {}
    for ci, ch in enumerate(chunks):
        offset = ci * _RANK_BATCH
        res = _rank_batch(ch, api_key, base_url, top_reasons, timeout)
        ordered_chunks.append([offset + k for k in res["order"]])
        for k, reason in (res.get("reasons") or {}).items():
            reasons[offset + int(k)] = reason
    merged: list[int] = []
    for pos in range(max(len(c) for c in ordered_chunks)):
        for c in ordered_chunks:
            if pos < len(c):
                merged.append(c[pos])
    merged.extend(i for i in range(n) if i not in merged)   # 兜底漏排
    return {"order": merged, "reasons": reasons}


def _rank_batch(images: list[bytes], api_key: str, base_url: str,
                top_reasons: int, timeout: float) -> dict:
    n = len(images)
    content: list = [{
        "type": "text",
        "text": f"以下 {n} 张照片按顺序编号 0 到 {n - 1}。"
                f"请排序并给前 {top_reasons} 张一句话理由。",
    }]
    for b in images:
        b64 = base64.b64encode(b).decode("ascii")
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}",
                                      "detail": "low"}})
    body = _post(
        base_url.rstrip("/") + "/chat/completions",
        {
            "model": "deepseek-flash",
            "max_tokens": 1600,
            "temperature": 0.3,
            "messages": [
                {"role": "system", "content": _RANK_SYSTEM},
                {"role": "user", "content": content},
            ],
        },
        api_key, timeout,
    )
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(f"返回格式异常：{str(body)[:200]}") from e
    return _parse_ranking(text, n)


def _parse_ranking(text: str, n: int) -> dict:
    data = _extract_json(text)
    if not isinstance(data, dict):
        raise RuntimeError(f"AI 返回无法解析为 JSON：{text[:200]}")

    order_raw = data.get("order") or []
    seen: set[int] = set()
    order: list[int] = []
    for x in order_raw:
        try:
            k = int(x)
        except (TypeError, ValueError):
            continue
        if 0 <= k < n and k not in seen:
            order.append(k)
            seen.add(k)
    order.extend(i for i in range(n) if i not in seen)   # 补漏排

    reasons: dict[int, str] = {}
    raw_reasons = data.get("reasons") or {}
    if isinstance(raw_reasons, dict):
        for k, v in raw_reasons.items():
            try:
                ki = int(k)
            except (TypeError, ValueError):
                continue
            if 0 <= ki < n and v:
                reasons[ki] = str(v).strip()
    return {"order": order, "reasons": reasons}


# ============================================================
# 线稿上色：根据对话需求给出一套调色板 + 线条/画风建议
# ============================================================

_SKETCH_LINE_STYLES = ("pencil", "ink", "woodcut")
_SKETCH_PAINT_STYLES = ("watercolor", "marker", "cel", "screen")

_SKETCH_SYSTEM = """你是插画上色师。用户会把一张照片先变成线稿，再按调色板重新上色。
请根据画面内容和用户的要求，给出这套线稿的配色方案。

输出要求（非常重要）：
1. 只输出一个 JSON 对象，不要任何解释、不要 markdown 代码围栏。
2. 结构固定为：
   {"palette": ["#RRGGBB", ...], "line_style": "pencil|ink|woodcut", "paint_style": "watercolor|marker|cel|screen", "reason": "一句话说明"}
3. palette 给 4~6 个颜色，必须严格按亮度从暗到亮排序：
   - 最前面 1~2 个用于画面最暗处（阴影、暗部、深色物体）；
   - 中间用于主体与中间调；
   - 最后 1~2 个用于亮部，会直接铺到天空、高光、白墙这类最亮的区域。
   所以用户说“天空用灰紫”，就要把灰紫放在最后那一格，而不是最前面。
4. 配色要成组、克制：同一画面色相不超过三组，避免荧光色、纯黑、纯白。
5. line_style：pencil 铅笔速写 / ink 墨线 / woodcut 木刻，按题材挑最合适的。
6. paint_style：watercolor 水彩 / marker 马克笔 / cel 赛璐璐 / screen 丝网印。
7. reason 用一句中文说明配色思路，不超过 30 字。"""


def plan_sketch(image_bytes: bytes, prompt: str, api_key: str, base_url: str,
                timeout: float = 40.0) -> dict:
    """给线稿上色出方案，返回 {"palette":[...], "line_style":..., "paint_style":..., "reason":...}。"""
    prompt = (prompt or "").strip() or "按画面气质给一套协调的配色"
    user_text = f"上色要求：{prompt}\n请按要求输出 JSON。"
    content = _image_chat(image_bytes, _SKETCH_SYSTEM, user_text,
                          api_key, base_url, 700, 0.5, timeout)
    return _parse_sketch_plan(content)


def _parse_sketch_plan(text: str) -> dict:
    data = _extract_json(text)
    if not isinstance(data, dict):
        raise RuntimeError(f"AI 返回无法解析为 JSON：{text[:200]}")

    colors: list[str] = []
    for c in data.get("palette") or []:
        s = str(c).strip().upper()
        if not s.startswith("#"):
            s = "#" + s
        if re.fullmatch(r"#[0-9A-F]{6}", s) and s not in colors:
            colors.append(s)
    if len(colors) < 2:
        raise RuntimeError(f"AI 未给出有效色板：{text[:200]}")
    colors = sorted(colors, key=_hex_luma)[:6]

    line = str(data.get("line_style") or "").strip().lower()
    if line not in _SKETCH_LINE_STYLES:
        line = "pencil"
    paint = str(data.get("paint_style") or "").strip().lower()
    if paint not in _SKETCH_PAINT_STYLES:
        paint = "watercolor"
    reason = str(data.get("reason") or "").strip()[:40]
    return {"palette": colors, "line_style": line,
            "paint_style": paint, "reason": reason}


def _hex_luma(value: str) -> float:
    s = value.lstrip("#")
    r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    return r * 0.299 + g * 0.587 + b * 0.114


# ============================================================
# 线稿语义分区：给每个色块贴上"这块是什么"的标签
# ============================================================

# 与 sketch.SEMANTIC_CLASSES 对齐；这里独立声明，避免 ai 层依赖图像算法层
_SEMANTIC_KEYS = ("sky", "vegetation", "water", "building", "road",
                  "person", "other")

_SEMANTICS_SYSTEM = """你在给照片做语义分区标注。用户会给一张缩略图，以及这张照片被压成的若干色块清单（编号、平均色、面积占比、所在位置）。
请给每个色块贴一个语义类别，只能从下面选：
- sky 天空
- vegetation 植被（树木、草地、花丛）
- water 水体（河、湖、海、水面、积水）
- building 建筑（房屋、墙面、屋檐、桥、栏杆这类人工结构）
- road 道路（路面、地砖、广场地面）
- person 人物
- other 其他或看不出

输出要求（非常重要）：
1. 只输出一个 JSON 对象，不要解释、不要 markdown 代码围栏。
2. 结构固定为：
   {"regions": [{"id": 0, "class": "sky"}, {"id": 1, "class": "vegetation"}]}
3. 清单里每个编号都必须出现一次，不能编造编号，也不能漏。
4. 拿不准就用 other，不要硬猜。"""


def plan_semantics(image_bytes: bytes, regions: list[dict], api_key: str,
                   base_url: str, timeout: float = 40.0) -> dict:
    """给每个色块贴语义标签，返回 {色块编号: 类别}。

    regions 只传必要信息（id / rgb / area / cy），让模型看得懂又省 token。
    返回的类别一定落在 _SEMANTIC_KEYS 内，编号一定来自入参。
    """
    lines = []
    for r in regions:
        cy = float(r.get("cy", 0.5))
        pos = "上部" if cy < 0.38 else ("中部" if cy < 0.68 else "下部")
        lines.append(
            f'- #{int(r["id"])}：平均色 {r.get("rgb", "")}，'
            f'面积 {float(r.get("area", 0.0)) * 100:.0f}%，位置{pos}')
    catalog = "\n".join(lines) or "（没有色块）"
    user_text = (f"这张画面的色块清单：\n{catalog}\n"
                 "请给每个色块贴语义标签，按要求输出 JSON。")
    content = _image_chat(image_bytes, _SEMANTICS_SYSTEM, user_text,
                          api_key, base_url, 800, 0.2, timeout)
    return _parse_semantics(content, {int(r["id"]) for r in regions})


def _parse_semantics(text: str, ids: set) -> dict:
    data = _extract_json(text)
    if not isinstance(data, dict):
        raise RuntimeError(f"AI 返回无法解析为 JSON：{text[:200]}")

    raw = data.get("regions")
    pairs: list[tuple] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                pairs.append((item.get("id"),
                              item.get("class") or item.get("label")))
    if not pairs:                       # 兼容 {"0": "sky", "1": "road"}
        pairs = list(data.items())

    out: dict[int, str] = {}
    for key, value in pairs:
        try:
            cid = int(key)
        except (TypeError, ValueError):
            continue
        cls = str(value or "").strip().lower()
        if cid in ids and cls in _SEMANTIC_KEYS:
            out[cid] = cls
    if not out:
        raise RuntimeError(f"AI 未给出可用的语义标签：{text[:200]}")
    return out
