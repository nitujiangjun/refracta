"""CLI 入口：python -m photo_tool ..."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .decoder import RAW_EXT, SUPPORTED_EXT, decode_raw
from .enhancer import enhance_pipeline
from .quality import assess
from .styles import StyleRegistry, export_style_to_cube


app = typer.Typer(help="尼康 Z30 照片自动筛选与修图工具", add_completion=False)
console = Console()

# 默认 styles 目录（项目根目录下的 styles/）
DEFAULT_STYLES_DIR = Path(__file__).resolve().parent.parent.parent / "styles"


def _find_raw_files(input_dir: Path) -> list[Path]:
    input_dir = Path(input_dir)
    if not input_dir.exists():
        console.print(f"[red]输入目录不存在: {input_dir}")
        sys.exit(1)
    files = sorted(
        [p for p in input_dir.rglob("*")
         if p.suffix.lower() in SUPPORTED_EXT and p.is_file()]
    )
    return files


# ============================================================
# 主命令：批量处理
# ============================================================

@app.command("process")
def process(
    input: Path = typer.Argument(..., help="输入目录（包含 NEF 等 RAW 文件）"),
    output: Path = typer.Argument(..., help="输出目录"),
    style: str = typer.Option(None, "--style", "-s", help="风格名称（内置 14 种 + 导入 + 自定义）"),
    preview: bool = typer.Option(False, "--preview", help="使用内嵌 JPEG 预览解码（更快）"),
    skip_crop: bool = typer.Option(False, "--skip-crop", help="跳过智能裁切"),
    no_enhance: bool = typer.Option(False, "--no-enhance", help="不做自动修图（只生成质量报告）"),
    styles_dir: Path = typer.Option(None, "--styles-dir", help="styles/ 目录路径"),
):
    """批量处理：质量评估 + 自动修图 + 风格化 + 输出 JPEG + JSON 报告"""
    styles_root = Path(styles_dir) if styles_dir else DEFAULT_STYLES_DIR
    registry = StyleRegistry(styles_root)
    files = _find_raw_files(input)

    if not files:
        console.print(f"[yellow]在 {input} 下未找到可识别的照片文件（支持 RAW 与 JPG）")
        return

    if style and style not in registry.styles:
        console.print(f"[red]风格 '{style}' 未找到。可用风格: {', '.join(registry.styles.keys())}")
        return

    # 输出目录
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    enhanced_dir = output / "_enhanced"
    enhanced_dir.mkdir(exist_ok=True)

    console.print(Panel.fit(
        f"[bold]照片自动处理管线[/bold]\n"
        f"输入: {input}\n"
        f"输出: {output}\n"
        f"文件数: {len(files)}\n"
        f"风格: {style or '(无)'}\n"
        f"预览模式: {'是' if preview else '否'}",
        border_style="cyan",
    ))

    # 处理
    report_entries = []
    t0 = time.time()
    ok_count = 0
    skip_count = 0
    error_count = 0

    for i, f in enumerate(files, 1):
        console.print(f"[{i}/{len(files)}] {f.name}", end=" ")

        # 解码
        photo = decode_raw(f, use_embedded_preview=preview)
        if not photo.is_valid:
            console.print(f"[red]解码失败: {photo.error}")
            error_count += 1
            continue

        # 质量评估（JPG 用 jpeg 阈值，RAW 用 raw 阈值）
        source = "raw" if f.suffix.lower() in RAW_EXT else "jpeg_preview"
        quality = assess(photo, source=source)
        console.print(f"清晰度 {quality.score:.0f}/100", end="")
        if quality.is_blurry:
            console.print(" [yellow]⚠ 疑似糊焦[/yellow]", end="")
        if quality.issues:
            console.print(f" [dim]({', '.join(quality.issues[:2])})[/dim]", end="")

        # 修图
        result_img = None
        if not no_enhance:
            try:
                from PIL import Image
                img = Image.fromarray(photo.rgb)
                img = enhance_pipeline(img, do_crop=not skip_crop)
                result_img = img
            except Exception as e:
                console.print(f"\n  [red]修图失败: {e}")

        # 风格化
        if result_img is not None and style:
            try:
                result_img = registry.apply(result_img, style)
            except Exception as e:
                console.print(f"\n  [red]风格应用失败: {e}")

        # 保存
        if result_img is not None:
            out_path = enhanced_dir / (f.stem + ".jpg")
            result_img.save(out_path, "JPEG", quality=95, subsampling=0)
            console.print(f" → [green]✓[/green] {out_path.name}")
            ok_count += 1
        else:
            skip_count += 1
            console.print()

        # 报告条目
        report_entry = {
            "filename": f.name,
            "path": str(f),
            "output": str(enhanced_dir / (f.stem + ".jpg")) if result_img else None,
            "quality": quality.to_dict(),
            "style": style,
        }
        report_entries.append(report_entry)

    # 总耗时
    elapsed = time.time() - t0

    # 写 JSON 报告
    report_path = output / "quality_report.json"
    report_data = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "input_dir": str(input),
        "output_dir": str(output),
        "style": style,
        "elapsed_seconds": round(elapsed, 1),
        "summary": {
            "total": len(files),
            "ok": ok_count,
            "skipped": skip_count,
            "errors": error_count,
            "blurry_count": sum(1 for e in report_entries if e["quality"]["is_blurry"]),
        },
        "files": report_entries,
    }
    report_path.write_text(json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # 最终摘要
    summary = report_data["summary"]
    console.print()
    console.print(Panel.fit(
        f"[bold green]处理完成[/bold green]\n\n"
        f"总耗时: {elapsed:.1f}s\n"
        f"成功: {summary['ok']} | 跳过: {summary['skipped']} | 错误: {summary['errors']}\n"
        f"疑似糊焦: {summary['blurry_count']}\n"
        f"质量报告: {report_path}",
        border_style="green",
    ))


# ============================================================
# 列出风格
# ============================================================

@app.command("list-styles")
def list_styles(
    styles_dir: Path = typer.Option(None, "--styles-dir", help="styles/ 目录路径"),
):
    """列出所有可用风格（内置 + 导入 + 自定义）"""
    styles_root = Path(styles_dir) if styles_dir else DEFAULT_STYLES_DIR
    registry = StyleRegistry(styles_root)

    table = Table(title=f"可用风格（共 {len(registry.styles)} 种）", show_lines=False)
    table.add_column("代号", style="cyan bold")
    table.add_column("名称")
    table.add_column("类型", justify="center")

    # 分类
    groups = {
        "builtin": [], "cube": [], "custom": []
    }
    for s in registry.list():
        groups.setdefault(s.kind, []).append(s)

    kind_labels = {
        "builtin": "内置", "cube": ".cube", "custom": "自定义"
    }

    # 先内置，再导入，再自定义
    for kind in ("builtin", "cube", "custom"):
        for s in groups.get(kind, []):
            table.add_row(s.name, s.display_name, kind_labels.get(s.kind, s.kind))

    console.print(table)


# ============================================================
# 导出风格为 .cube
# ============================================================

@app.command("export-style")
def export_style(
    style_name: str = typer.Argument(..., help="要导出的风格代号"),
    output_lut: Path = typer.Argument(..., help="输出 .cube 文件路径"),
    styles_dir: Path = typer.Option(None, "--styles-dir", help="styles/ 目录路径"),
    lut_size: int = typer.Option(33, "--lut-size", help="LUT 采样尺寸（默认 33）"),
):
    """把内置或自定义风格导出为标准 .cube LUT"""
    styles_root = Path(styles_dir) if styles_dir else DEFAULT_STYLES_DIR
    registry = StyleRegistry(styles_root)

    style = registry.get(style_name)
    if not style:
        console.print(f"[red]风格 '{style_name}' 未找到。可用: {', '.join(registry.styles.keys())}")
        return

    if style.kind == "cube":
        console.print(f"[yellow]'{style_name}' 本身就是 .cube 文件，直接复制到目标路径")
        import shutil
        output_lut.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(style.source_file, output_lut)
        console.print(f"[green]✓[/green] {output_lut}")
        return

    if not style.has_params:
        console.print(f"[red]风格 '{style_name}' 无可导出的参数")
        return

    export_style_to_cube(style.params, output_lut, lut_size=lut_size)
    console.print(f"[green]✓[/green] 已导出: {output_lut}")


# ============================================================
# 质量报告查看
# ============================================================

@app.command("show-report")
def show_report(
    report_path: Path = typer.Argument(..., help="quality_report.json 路径"),
    show_blurry: bool = typer.Option(True, "--only-blurry", help="只显示疑似糊焦的"),
):
    """查看已生成的质量报告"""
    data = json.loads(report_path.read_text(encoding="utf-8"))

    summary = data["summary"]
    console.print(Panel.fit(
        f"[bold]质量报告[/bold]\n"
        f"生成时间: {data['generated_at']}\n"
        f"总文件: {summary['total']}\n"
        f"疑似糊焦: {summary['blurry_count']} 个\n"
        f"风格: {data['style'] or '(无)'}",
        border_style="cyan",
    ))

    table = Table(show_lines=False)
    table.add_column("文件")
    table.add_column("清晰度")
    table.add_column("ISO")
    table.add_column("快门")
    table.add_column("光圈")
    table.add_column("问题")

    for entry in data["files"]:
        q = entry["quality"]
        if show_blurry and not q["is_blurry"] and not q["issues"]:
            continue
        score_str = f"{q['score']:.0f}"
        if q["is_blurry"]:
            score_str = f"[red]{score_str}[/red]"
        issues_str = ", ".join(q["issues"][:2]) if q["issues"] else "[dim]—[/dim]"
        table.add_row(
            entry["filename"],
            score_str,
            str(q["iso"] or "-"),
            f"{q['shutter_speed']:.4f}s" if q["shutter_speed"] else "-",
            f"f/{q['f_number']}" if q["f_number"] else "-",
            issues_str,
        )

    console.print(table)


if __name__ == "__main__":
    app()
