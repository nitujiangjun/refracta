"""后台工作线程：扫描缩略图 / 生成预览

关键设计：
- 用 NEF 内嵌 JPEG 预览做快速解码（~260ms/张），不走全解码
- 缩略图与质量评估共用同一张全尺寸预览，一次解码两用
- 所有图像以 QImage 跨线程传递（QPixmap 只能在 GUI 线程创建）
"""
from __future__ import annotations

import io
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import rawpy
from PIL import Image
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QImage

from ..adjust import AdjustParams, apply_tone
from ..decoder import RAW_EXT
from ..styles import StyleRegistry


# LibRaw 不是全局线程安全的：解码已由 fastio 内部串行化
from ..fastio import _LOCK as _DECODE_LOCK, decode_preview


def numpy_to_qimage(rgb: np.ndarray) -> QImage:
    """numpy (H,W,3) uint8 → QImage（深拷贝，脱离原数组内存）

    注：必须用 tobytes() 构造，直接传 arr.data（memoryview）会得到
    尺寸正确但像素缓冲无效的 QImage，绘制时崩溃。
    """
    arr = np.ascontiguousarray(rgb)
    h, w, ch = arr.shape
    return QImage(arr.tobytes(), w, h, w * ch, QImage.Format.Format_RGB888).copy()


def fast_decode(path: Path, max_size: Optional[int] = None,
                want_exif: bool = False):
    """快速解码（转发到 fastio，主进程与子进程共用同一实现）"""
    return decode_preview(path, max_size=max_size, want_exif=want_exif)


def _path_to_jpeg(path: Path, max_size: int = 1024,
                  quality: int = 85) -> Optional[bytes]:
    """解码照片 → 压成 JPEG 字节（AI worker 共用）。失败返回 None。"""
    rgb = fast_decode(path, max_size=max_size)
    if rgb is None or getattr(rgb, "size", 0) == 0:
        return None
    img = Image.fromarray(np.asarray(rgb)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


# ============================================================
# 渲染缓存：解码 → 缩放 → 色调 → 风格，每层独立缓存
# ============================================================

class _LRU:
    """极简 LRU（线程内使用，不再额外加锁）"""

    def __init__(self, maxsize: int):
        self._data: "OrderedDict" = OrderedDict()
        self._max = max(1, int(maxsize))

    def get(self, key):
        try:
            value = self._data.pop(key)
        except KeyError:
            return None
        self._data[key] = value
        return value

    def put(self, key, value):
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self._max:
            self._data.popitem(last=False)

    def clear(self):
        self._data.clear()


_DECODE_CACHE = _LRU(3)      # path → 内嵌 JPEG 全尺寸 RGB
_RESIZE_CACHE = _LRU(6)      # (path, size) → 缩放后 RGB
_TONE_CACHE = _LRU(6)        # (path, size, 参数) → 色调处理结果
_STYLE_CACHE = _LRU(4)       # (色调键, 风格, 强度) → 成品
_QIMAGE_CACHE = _LRU(2)      # path → 原片 QImage


def _decode(path: Path) -> Optional[np.ndarray]:
    key = str(path)
    cached = _DECODE_CACHE.get(key)
    if cached is not None:
        return cached
    rgb = fast_decode(path, max_size=None)
    if rgb is None:
        return None
    _DECODE_CACHE.put(key, rgb)
    return rgb


def _resize_to(rgb: np.ndarray, size: int) -> np.ndarray:
    h, w = rgb.shape[:2]
    if max(h, w) <= size:
        return rgb
    import cv2

    s = size / float(max(h, w))
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    return cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)


def _original_qimage(path: Path, base: np.ndarray) -> QImage:
    key = str(path)
    cached = _QIMAGE_CACHE.get(key)
    if cached is not None:
        return cached
    img = numpy_to_qimage(base)
    _QIMAGE_CACHE.put(key, img)
    return img


def adjust_cache_key(p: Optional[AdjustParams]):
    """把 AdjustParams 压成可哈希的键（曲线 / 裁切单独归一化）"""
    if p is None:
        return None
    d = p.to_dict()
    d["curve"] = tuple(round(float(x), 4) for x in p.curve) if p.has_curve() else None
    d["crop"] = tuple(round(float(x), 4) for x in p.crop) if p.crop else None
    return tuple(sorted(d.items()))


def histogram_data(rgb: np.ndarray, bins: int = 128) -> dict:
    """RGB + 亮度直方图（按 99 分位归一化，避免单峰把其余压平）"""
    if rgb is None or getattr(rgb, "size", 0) == 0:
        return {}
    step = max(1, max(rgb.shape[0], rgb.shape[1]) // 320)
    small = rgb[::step, ::step]
    out: dict = {}
    for i, key in enumerate("rgb"):
        counts, _ = np.histogram(small[..., i], bins=bins, range=(0, 256))
        out[key] = counts.astype(np.float32)
    lum = (small[..., 0] * 0.299 + small[..., 1] * 0.587 + small[..., 2] * 0.114)
    counts, _ = np.histogram(lum, bins=bins, range=(0, 255))
    out["l"] = counts.astype(np.float32)

    scale = float(np.percentile(out["l"], 99.0))
    if scale <= 0:
        scale = float(out["l"].max()) or 1.0
    for key in "rgbl":
        out[key] = np.clip(out[key] / scale, 0.0, 1.0)
    out["clip_lo"] = float((lum < 2).mean())
    out["clip_hi"] = float((lum > 253).mean())
    return out


@dataclass
class RenderJob:
    """一次预览渲染请求"""

    token: int
    path: Path
    style: Optional[str] = None
    strength: float = 1.0
    adjust: Optional[AdjustParams] = None
    draft_size: int = 900
    full_size: int = 1700
    want_draft: bool = True
    want_final: bool = True


class ScanWorker(QThread):
    """扫描目录：多进程并行解码 + 评估，生成缩略图与分数

    LibRaw 非线程安全，因此并行靠多进程（每个进程独立状态）。
    进程池不可用时自动退回串行，功能不受影响。
    """

    thumbnail_ready = pyqtSignal(int, str, QImage, float, bool, list, dict)
    progress = pyqtSignal(int, int)
    finished_all = pyqtSignal(int)

    def __init__(self, files: list[Path], thumb_size: int = 300,
                 max_workers: Optional[int] = None, start_index: int = 0):
        super().__init__()
        self.files = files
        self.thumb_size = thumb_size
        self.max_workers = max_workers
        self.start_index = start_index   # 追加导入时，回调 index 从这里开始偏移
        self._stop = False

    def stop(self):
        self._stop = True

    def _emit_result(self, res):
        if not res or not res.get("thumb"):
            return
        arr = np.frombuffer(res["thumb"], dtype=np.uint8).reshape(
            res["thumb_h"], res["thumb_w"], 3)
        qimg = numpy_to_qimage(arr)
        self.thumbnail_ready.emit(
            res["index"], res["path"], qimg, res["score"],
            res["blurry"], res["issues"], res["meta"])

    def run(self):
        import os
        from concurrent.futures import ProcessPoolExecutor, as_completed

        from ..scan_task import scan_one

        total = len(self.files)
        workers = self.max_workers or min(4, max(1, (os.cpu_count() or 2) - 1))
        tasks = [(i + self.start_index, str(p), self.thumb_size)
                 for i, p in enumerate(self.files)]
        done = 0
        completed: set[int] = set()
        pool = None

        try:
            import multiprocessing as mp

            ctx = mp.get_context("spawn")
            pool = ProcessPoolExecutor(max_workers=workers, mp_context=ctx)
            futures = {pool.submit(scan_one, t): t[0] for t in tasks}
            for fut in as_completed(futures):
                if self._stop:
                    break
                done += 1
                try:
                    res = fut.result()
                except Exception:
                    res = None
                if res:
                    completed.add(res["index"])
                    self._emit_result(res)
                self.progress.emit(done, total)
        except Exception:
            pass
        finally:
            if pool is not None:
                try:
                    pool.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass

        # 进程池失败或中途退出的剩余项 → 串行补齐
        if not self._stop and len(completed) < total:
            for i, p in enumerate(self.files):
                if self._stop:
                    break
                if (i + self.start_index) in completed:
                    continue
                try:
                    res = scan_one((i + self.start_index, str(p), self.thumb_size))
                    if res:
                        self._emit_result(res)
                except Exception:
                    pass
                done = max(done, len(completed) + 1)

        self.finished_all.emit(len(completed) if completed else done)


class AutoAdjustWorker(QThread):
    """一键修图：多进程并行分析（解码 + 场景识别 + 参数推算）"""

    one_ready = pyqtSignal(int, dict)
    progress = pyqtSignal(int, int)
    finished_all = pyqtSignal(int)

    def __init__(self, tasks: list[tuple], max_workers: Optional[int] = None):
        super().__init__()
        self.tasks = tasks
        self.max_workers = max_workers
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        import os
        from concurrent.futures import ProcessPoolExecutor, as_completed

        from ..auto_task import auto_one

        total = len(self.tasks)
        workers = self.max_workers or min(4, max(1, (os.cpu_count() or 2) - 1))
        done = 0

        try:
            import multiprocessing as mp

            ctx = mp.get_context("spawn")
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
                futures = [pool.submit(auto_one, t) for t in self.tasks]
                for fut in as_completed(futures):
                    if self._stop:
                        break
                    done += 1
                    try:
                        res = fut.result()
                    except Exception:
                        res = None
                    if res:
                        self.one_ready.emit(res["index"], res)
                    self.progress.emit(done, total)
        except Exception:
            for t in self.tasks:
                if self._stop:
                    break
                try:
                    res = auto_one(t)
                except Exception:
                    res = None
                done += 1
                if res:
                    self.one_ready.emit(res["index"], res)
                self.progress.emit(done, total)

        self.finished_all.emit(done)


class PreviewWorker(QThread):
    """常驻预览渲染线程

    一个线程循环处理「最新」任务：拖动滑块时提交的任务会覆盖尚未开始的旧任务，
    正在渲染的任务在阶段边界检查 token 主动放弃，避免线程反复创建 / 阻塞等待。

    分阶段：
      草稿（draft_size，交互中先出图）→ 全清（full_size，停手后替换）
    缓存（模块级，跨任务复用）：
      解码结果 → 缩放结果 → 色调结果 → 风格结果，每层只算变化的那一层
    """

    draft_ready = pyqtSignal(int, str, QImage, QImage, bool, object)
    preview_ready = pyqtSignal(int, str, QImage, QImage, bool, object)
    stats = pyqtSignal(str, int, bool)          # path, 毫秒, 是否命中缓存
    render_progress = pyqtSignal(int, int, str)  # token, 0~100, 阶段文案

    def __init__(self, registry: StyleRegistry):
        super().__init__()
        self.registry = registry
        self._cv = threading.Condition()
        self._job: Optional[RenderJob] = None
        self._stop = False

    # ---- 任务投递 ----

    def submit(self, job: "RenderJob"):
        with self._cv:
            self._job = job
            self._cv.notify()

    def stop(self):
        with self._cv:
            self._stop = True
            self._cv.notify()

    def _cancelled(self, token: int) -> bool:
        with self._cv:
            if self._stop:
                return True
            return self._job is not None and self._job.token > token

    # ---- 主循环 ----

    def run(self):
        while True:
            with self._cv:
                while self._job is None and not self._stop:
                    self._cv.wait(0.2)
                if self._stop:
                    return
                job = self._job
                self._job = None
            if job.want_draft and not self._cancelled(job.token):
                self._render_stage(job, "draft")
            if job.want_final and not self._cancelled(job.token):
                self._render_stage(job, "final")

    def _render_stage(self, job: "RenderJob", stage: str):
        size = job.draft_size if stage == "draft" else job.full_size
        base = _decode(job.path)
        if base is None:
            # 解码失败：不会有图出来，通知 UI 收起进度浮层
            self.render_progress.emit(job.token, 100, "")
            return
        if stage == "draft" and (job.draft_size >= job.full_size
                                 or max(base.shape[:2]) <= job.draft_size):
            # 草稿和成品会是同一张，等 final 一次出图（不推进度，避免误隐藏）
            return

        label = "草稿预览" if stage == "draft" else "高清预览"
        # 同一 token 内：草稿占 0~42%，全清占 42~100%，连续不回退
        if stage == "draft":
            lo, hi = 0.0, 42.0
        else:
            lo, hi = 42.0, 98.0
        self.render_progress.emit(job.token, int(lo), label)

        def _cb(frac: float, name: str):
            if self._cancelled(job.token):
                return
            pct = int(lo + frac * (hi - lo))
            self.render_progress.emit(job.token, pct, f"{label} · {name}")

        import time
        started = time.perf_counter()
        styled, hit = self._compose(job, size, progress_cb=_cb)
        if styled is None or self._cancelled(job.token):
            if styled is None:
                self.render_progress.emit(job.token, 100, label)
            return
        elapsed = int((time.perf_counter() - started) * 1000)

        original = _original_qimage(job.path, base)
        qimg = numpy_to_qimage(styled)
        hist = histogram_data(styled)
        if stage != "draft":
            # 全清完成才到 100%，UI 据此隐藏进度浮层
            self.render_progress.emit(job.token, 100, label)
        if stage == "draft":
            self.draft_ready.emit(job.token, str(job.path), qimg, original,
                                  bool(job.style), hist)
        else:
            self.preview_ready.emit(job.token, str(job.path), qimg, original,
                                    bool(job.style), hist)
        self.stats.emit(str(job.path), elapsed, hit)

    def _compose(self, job: "RenderJob", size: int, progress_cb=None):
        """按「缩放 → 色调 → 风格」逐层取缓存，返回 (rgb, 是否全部命中)"""
        path_key = str(job.path)
        hit = True

        preview = _RESIZE_CACHE.get((path_key, size))
        if preview is None:
            base = _decode(job.path)
            if base is None:
                return None, False
            preview = _resize_to(base, size)
            _RESIZE_CACHE.put((path_key, size), preview)
            hit = False

        tone_key = (path_key, size, adjust_cache_key(job.adjust))
        toned = _TONE_CACHE.get(tone_key)
        if toned is None:
            if job.adjust is not None and not job.adjust.is_default():
                toned = apply_tone(preview, job.adjust,
                                   progress_cb=progress_cb)
            else:
                toned = preview
            _TONE_CACHE.put(tone_key, toned)
            hit = False

        if not job.style:
            return toned, hit

        style_key = (tone_key, job.style, round(float(job.strength), 3))
        styled = _STYLE_CACHE.get(style_key)
        if styled is None:
            img = Image.fromarray(np.ascontiguousarray(toned))
            styled = np.array(self.registry.apply(
                img, job.style, strength=job.strength))
            _STYLE_CACHE.put(style_key, styled)
            hit = False
        return styled, hit


class ExportWorker(QThread):
    """批量导出：RAW 深度调整 + 风格，写 JPEG

    raw_quality=True 时用 rawpy 全解码：白平衡走 user_wb、降噪走 noise_thr、
    负高光时开启高光混合恢复，然后再套色调层与风格。
    raw_quality=False 时用内嵌 JPEG（快，但只有色调层）。
    """

    progress = pyqtSignal(int, int, str)     # done, total, filename
    finished_all = pyqtSignal(int, int, str)  # done, failed, out_dir

    def __init__(self, files: list[Path], registry: StyleRegistry,
                 style_name: Optional[str], strength: float,
                 out_dir: Path, quality: int = 95,
                 adjust_map: Optional[list[AdjustParams]] = None,
                 raw_quality: bool = True):
        super().__init__()
        self.files = files
        self.registry = registry
        self.style_name = style_name
        self.strength = strength
        self.out_dir = out_dir
        self.quality = quality
        self.adjust_map = adjust_map or []
        self.raw_quality = raw_quality
        self._stop = False

    def stop(self):
        self._stop = True

    def _adjust_for(self, i: int) -> Optional[AdjustParams]:
        if i < len(self.adjust_map):
            return self.adjust_map[i]
        return None

    def run(self):
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            self.finished_all.emit(0, len(self.files), str(self.out_dir))
            return

        done = 0
        failed = 0
        total = len(self.files)
        for i, path in enumerate(self.files):
            if self._stop:
                break
            try:
                params = self._adjust_for(i)
                skip_wb = False
                is_raw = path.suffix.lower() in RAW_EXT
                if self.raw_quality and is_raw:
                    # RAW：传感器级解码，白平衡已在解码层应用，色调层跳过 WB
                    rgb = decode_raw_adjusted(path, params)
                    skip_wb = True
                else:
                    # JPG 或非 RAW 质量模式：走 Pillow 快速解码，WB 在色调层处理
                    rgb = fast_decode(path, max_size=None)

                if rgb is None:
                    failed += 1
                    continue

                if params is not None and not params.is_default():
                    rgb = apply_tone(rgb, params, skip_wb=skip_wb)

                img = Image.fromarray(rgb)
                if self.style_name:
                    img = self.registry.apply(img, self.style_name, strength=self.strength)

                out_path = self.out_dir / f"{path.stem}.jpg"
                n = 1
                while out_path.exists():
                    out_path = self.out_dir / f"{path.stem}_{n}.jpg"
                    n += 1
                img.save(out_path, "JPEG", quality=self.quality, subsampling=0)
                done += 1
            except Exception:
                failed += 1
            self.progress.emit(i + 1, total, path.name)

        self.finished_all.emit(done, failed, str(self.out_dir))


def decode_raw_adjusted(path: Path,
                        params: Optional[AdjustParams]) -> Optional[np.ndarray]:
    """RAW 全解码，白平衡/降噪/高光恢复直接作用在传感器数据上"""
    try:
        with _DECODE_LOCK:
            with rawpy.imread(str(path)) as raw:
                kwargs: dict = {
                    "output_bps": 8,
                    "no_auto_bright": False,
                }
                if params is not None and (params.temp or params.tint):
                    wb = list(raw.camera_whitebalance[:4]) if raw.camera_whitebalance else [1.0, 1.0, 1.0, 1.0]
                    if len(wb) < 4:
                        wb = wb + [wb[-1]] * (4 - len(wb))
                    t = params.temp / 100.0
                    ti = params.tint / 100.0
                    wb[0] *= (1.0 + 0.45 * t)     # R
                    wb[2] *= (1.0 - 0.45 * t)     # B
                    wb[1] *= (1.0 - 0.25 * ti)    # G（正值转品红）
                    kwargs["user_wb"] = wb
                else:
                    kwargs["use_camera_wb"] = True

                if params is not None and params.denoise_luma:
                    # 只是解码前的轻量预降噪，主降噪已交给色调层的双边滤波，
                    # 这里给一半强度避免和预览效果叠加成"糊面"
                    kwargs["noise_thr"] = 100 + params.denoise_luma * 1.0

                if params is not None and params.highlights < 0:
                    try:
                        kwargs["highlight_mode"] = rawpy.HighlightMode.Blend
                    except Exception:
                        pass

                return raw.postprocess(**kwargs)
    except Exception:
        return None


class AISuggestWorker(QThread):
    """调用 DeepSeek 视觉模型给单张照片出修图建议（后台线程，不阻塞 UI）。

    解码当前照片的内嵌预览 → 压成 JPEG → 发给 deepseek-flash，
    成功回传 {"params","film","reason"}，失败回传错误字符串。
    """

    finished = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, path: Path, api_key: str, base_url: str,
                 available_styles: list[str], parent=None):
        super().__init__(parent)
        self._path = path
        self._api_key = api_key
        self._base_url = base_url
        self._styles = list(available_styles or [])

    def run(self):
        try:
            from ..ai.deepseek import suggest_edits

            rgb = fast_decode(self._path, max_size=1024)
            if rgb is None or getattr(rgb, "size", 0) == 0:
                self.failed.emit("无法解码当前照片")
                return
            img = Image.fromarray(np.asarray(rgb)).convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85)

            result = suggest_edits(buf.getvalue(), self._api_key,
                                   self._base_url, self._styles)
            self.finished.emit(result)
        except Exception as e:
            self.failed.emit(str(e))


class AIRankWorker(QThread):
    """批量调用 deepseek-flash 对一组照片排序（后台线程，不阻塞 UI）。

    candidates: [(item_index, Path), ...]
    成功回传 (ordered_item_indices, reasons_by_item_index)，从好到差。
    """

    finished = pyqtSignal(list, dict)
    failed = pyqtSignal(str)

    def __init__(self, candidates: list, api_key: str, base_url: str,
                 parent=None):
        super().__init__(parent)
        self._candidates = list(candidates)
        self._api_key = api_key
        self._base_url = base_url

    def run(self):
        try:
            from ..ai.deepseek import rank_photos

            images = []
            for _idx, path in self._candidates:
                rgb = fast_decode(path, max_size=320)
                if rgb is None or getattr(rgb, "size", 0) == 0:
                    self.failed.emit(f"无法解码：{Path(path).name}")
                    return
                img = Image.fromarray(np.asarray(rgb)).convert("RGB")
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=72)
                images.append(buf.getvalue())

            res = rank_photos(images, self._api_key, self._base_url)
            item_indices = [c[0] for c in self._candidates]
            ordered = [item_indices[k] for k in res["order"]]
            reasons = {item_indices[k]: v
                       for k, v in (res.get("reasons") or {}).items()}
            self.finished.emit(ordered, reasons)
        except Exception as e:
            self.failed.emit(str(e))


class AICommandWorker(QThread):
    """按用户自然语言指令修当前照片（后台线程）。

    成功回传 {"params","film","reason"}，失败回传错误字符串。
    """

    finished = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, path: Path, command: str, api_key: str, base_url: str,
                 available_styles: list[str], parent=None):
        super().__init__(parent)
        self._path = path
        self._command = command
        self._api_key = api_key
        self._base_url = base_url
        self._styles = list(available_styles or [])

    def run(self):
        try:
            from ..ai.deepseek import apply_command

            jpg = _path_to_jpeg(self._path, max_size=1024, quality=85)
            if jpg is None:
                self.failed.emit("无法解码当前照片")
                return
            result = apply_command(jpg, self._command, self._api_key,
                                   self._base_url, self._styles)
            self.finished.emit(result)
        except Exception as e:
            self.failed.emit(str(e))


class AIBatchWorker(QThread):
    """对一组照片逐张跑 AI（自动建议或同一指令），带进度，不阻塞 UI。

    candidates: [(item_index, Path), ...]
    command: None/空 = 每张自动出建议；非空 = 对每张执行同一指令。
    信号：one_done(idx, result) 每张成功；progress(done, total)；
          all_done(applied, failed) 全部结束。
    """

    progress = pyqtSignal(int, int)
    one_done = pyqtSignal(int, dict)
    all_done = pyqtSignal(int, int)

    def __init__(self, candidates: list, command: str, api_key: str,
                 base_url: str, available_styles: list[str], parent=None):
        super().__init__(parent)
        self._candidates = list(candidates)
        self._command = (command or "").strip() or None
        self._api_key = api_key
        self._base_url = base_url
        self._styles = list(available_styles or [])
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            from ..ai.deepseek import apply_command, suggest_edits
        except Exception:
            self.all_done.emit(0, len(self._candidates))
            return

        applied = 0
        failed_count = 0
        total = len(self._candidates)
        for i, (idx, path) in enumerate(self._candidates):
            if self._stop:
                break
            try:
                jpg = _path_to_jpeg(path, max_size=1024, quality=85)
                if jpg is None:
                    failed_count += 1
                else:
                    if self._command:
                        res = apply_command(jpg, self._command, self._api_key,
                                            self._base_url, self._styles)
                    else:
                        res = suggest_edits(jpg, self._api_key,
                                            self._base_url, self._styles)
                    self.one_done.emit(idx, res)
                    applied += 1
            except Exception:
                failed_count += 1
            self.progress.emit(i + 1, total)
        self.all_done.emit(applied, failed_count)


class AITagWorker(QThread):
    """对一组照片逐张打 AI 内容标签，带进度，不阻塞 UI。

    信号：one_done(idx, tags, caption)；progress(done, total)；
          all_done(applied, failed)。
    """

    progress = pyqtSignal(int, int)
    one_done = pyqtSignal(int, list, str)
    all_done = pyqtSignal(int, int)

    def __init__(self, candidates: list, api_key: str, base_url: str,
                 parent=None):
        super().__init__(parent)
        self._candidates = list(candidates)
        self._api_key = api_key
        self._base_url = base_url
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            from ..ai.deepseek import tag_photo
        except Exception:
            self.all_done.emit(0, len(self._candidates))
            return

        applied = 0
        failed_count = 0
        total = len(self._candidates)
        for i, (idx, path) in enumerate(self._candidates):
            if self._stop:
                break
            try:
                jpg = _path_to_jpeg(path, max_size=512, quality=72)
                if jpg is None:
                    failed_count += 1
                else:
                    res = tag_photo(jpg, self._api_key, self._base_url)
                    self.one_done.emit(idx, res["tags"], res.get("caption", ""))
                    applied += 1
            except Exception:
                failed_count += 1
            self.progress.emit(i + 1, total)
        self.all_done.emit(applied, failed_count)


# ============================================================
# 线稿工作台：阶段计算 + AI 配色（全部后台跑，不阻塞界面）
# ============================================================

class SketchTaskWorker(QThread):
    """跑一个可调用对象并把结果回传，线稿五个阶段共用。

    每个阶段都是纯 numpy 计算（几百毫秒到几秒），放后台线程才不会卡界面；
    阶段函数无副作用，因此结果可以直接回填到对话框的缓存里。
    """

    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn, *args, parent=None, **kwargs):
        super().__init__(parent)
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            self.done.emit(self._fn(*self._args, **self._kwargs))
        except Exception as e:
            self.failed.emit(str(e))


class SketchPlanWorker(QThread):
    """把当前画面 + 用户的对话要求发给 AI，换回一套调色板与线条/画风建议。"""

    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, image_bytes: bytes, prompt: str, api_key: str,
                 base_url: str, parent=None):
        super().__init__(parent)
        self._image = image_bytes
        self._prompt = prompt
        self._api_key = api_key
        self._base_url = base_url

    def run(self):
        try:
            from ..ai.deepseek import plan_sketch

            self.done.emit(plan_sketch(self._image, self._prompt,
                                       self._api_key, self._base_url))
        except Exception as e:
            self.failed.emit(str(e))


class ImageGenWorker(QThread):
    """调生图 API，回传若干张候选图字节（可能一次好几张，也可能空）。

    请求体直接透传给 ai.imagegen.generate，界面只负责组装参数，
    这样换服务商、换模型都不用改线程代码。
    """

    done = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, request: dict, parent=None):
        super().__init__(parent)
        self._request = dict(request)

    def run(self):
        try:
            from ..ai.imagegen import generate

            self.done.emit(generate(**self._request))
        except Exception as e:
            self.failed.emit(str(e))


class SemanticWorker(QThread):
    """让看图模型给色块贴语义标签（天空 / 植被 / 建筑 …）。"""

    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, image_bytes: bytes, regions: list, api_key: str,
                 base_url: str, parent=None):
        super().__init__(parent)
        self._image = image_bytes
        self._regions = list(regions)
        self._api_key = api_key
        self._base_url = base_url

    def run(self):
        try:
            from ..ai.deepseek import plan_semantics

            self.done.emit(plan_semantics(self._image, self._regions,
                                          self._api_key, self._base_url))
        except Exception as e:
            self.failed.emit(str(e))
