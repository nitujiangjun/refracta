"""扫描任务（在子进程中执行）：解码 + 质量/美学评估 + 缩略图

放在独立模块里，确保 Windows 下 spawn 启动的子进程不会重新执行 GUI 入口。
返回值全部是可 pickle 的基本类型，QImage 由主进程根据 bytes 重建。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from .decoder import RawPhoto
from .fastio import decode_preview
from .quality import assess


def scan_one(task: tuple) -> dict:
    """处理一张照片

    Args:
        task: (index, path_str, thumb_size)
    """
    index, path_str, thumb_size = task
    result = {
        "index": index,
        "path": path_str,
        "score": 0.0,
        "blurry": True,
        "issues": [],
        "meta": {},
        "thumb": b"",
        "thumb_w": 0,
        "thumb_h": 0,
    }

    rgb_full, exif = decode_preview(path_str, max_size=None, want_exif=True)
    if rgb_full is None:
        return result

    photo = RawPhoto(path=Path(path_str), rgb=rgb_full,
                     height=rgb_full.shape[0], width=rgb_full.shape[1])
    photo.exif = exif
    report = assess(photo, source="jpeg_preview")

    h, w = rgb_full.shape[:2]
    scale = thumb_size / max(h, w)
    if scale < 1:
        tw, th = max(1, int(w * scale)), max(1, int(h * scale))
        thumb = Image.fromarray(rgb_full).resize((tw, th), Image.LANCZOS)
        thumb_arr = np.asarray(thumb)
    else:
        thumb_arr = np.ascontiguousarray(rgb_full)

    result.update(
        score=report.score,
        blurry=report.is_blurry,
        issues=list(report.issues),
        meta={
            "width": w, "height": h,
            "iso": report.iso,
            "shutter": report.shutter_speed,
            "f_number": report.f_number,
            "laplacian_var": report.laplacian_var,
            "aesthetic": report.aesthetic,
            "aesthetic_parts": report.aesthetic_parts,
            "aesthetic_notes": report.aesthetic_notes,
            "overall": report.overall,
        },
        thumb=np.ascontiguousarray(thumb_arr).tobytes(),
        thumb_w=thumb_arr.shape[1],
        thumb_h=thumb_arr.shape[0],
    )
    return result
