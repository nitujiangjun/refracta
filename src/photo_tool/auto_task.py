"""一键修图任务（子进程执行）：解码 + 场景识别 + 参数推算

放独立模块，避免 Windows spawn 时重新执行 GUI 入口。
"""
from __future__ import annotations


def auto_one(task: tuple) -> dict | None:
    """分析一张照片并给出调整参数

    Args:
        task: (index, path_str, iso)
    """
    index, path_str, iso = task
    try:
        from .fastio import decode_preview
        from .smart_auto import recommend_film, smart_adjust

        rgb = decode_preview(path_str, max_size=900)
        if rgb is None:
            return None
        params, scene = smart_adjust(rgb, iso=iso)
        return {
            "index": index,
            "params": params.to_dict(),
            "summary": scene.summary(),
            "label": scene.label,
            "film": recommend_film(scene),
        }
    except Exception:
        return None
