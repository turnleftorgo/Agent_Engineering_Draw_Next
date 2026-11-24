"""Spire.PDF text-layer hints for Stage 2; draws only red/blue rectangles."""
from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw


SPIRE_PROMPT_APPENDIX = """

【PDF 文字定位辅助框】
输入是当前模块的原始工程图，只额外绘制了红色矩形和蓝色矩形。
红框提示 FAI 文字及编号所在位置；蓝框提示 SPC 文字及代码所在位置。
框由 PDF 文字坐标和边距估算，可能误检、漏检或被模块/分块边缘裁切。
这些框不是最终集群边界，也不证明 FAI/SPC 配对。自行读取原图中的编号和代码，
根据原图的尺寸标注、引线、箭头和目标结构判断归属及完整整体 bbox。
图上未额外添加数字、字母、配对线或其他文字。不要将彩色框当作工程图线条。
必须检查所有原始 FAI 标记，包括没有彩色框的标记；说明文字中的 FAI 不算标记。
marker_bbox 仍框住实际 FAI 圆形标记，bbox 仍覆盖完整关联链和物理目标。
"""


def _center(box: list[float]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _bounds(fragment: Any) -> list[float] | None:
    bounds = list(fragment.Bounds)
    if not bounds:
        return None
    box = [min(float(b.X) for b in bounds), min(float(b.Y) for b in bounds),
           max(float(b.X + b.Width) for b in bounds), max(float(b.Y + b.Height) for b in bounds)]
    return box if all(math.isfinite(v) for v in box) and box[2] > box[0] and box[3] > box[1] else None


def _value_below(label: dict, words: list[dict], pattern: str) -> dict | None:
    x, y = _center(label["bbox"])
    h = max(label["bbox"][3] - label["bbox"][1], 1)
    found = []
    for word in words:
        if not re.fullmatch(pattern, word["text"], re.I) or word["text"].upper() in {"FAI", "SPC"}:
            continue
        wx, wy = _center(word["bbox"])
        dx, dy = (wx - x) / h, (wy - y) / h
        if abs(dx) <= 2.2 and 0.35 <= dy <= 3:
            found.append((abs(dx) + abs(dy - 1.15), word))
    return min(found, key=lambda item: item[0])[1] if found else None


def _marker_box(label: dict, value: dict | None, size: tuple[float, float]) -> list[float]:
    box, other = label["bbox"], (value or label)["bbox"]
    pad = max(box[3] - box[1], 1) * 0.65
    return [max(0, min(box[0], other[0]) - pad), max(0, min(box[1], other[1]) - pad),
            min(size[0], max(box[2], other[2]) + pad), min(size[1], max(box[3], other[3]) + pad)]


def rotate_box(box: list[float], size: tuple[float, float], rotation: int) -> list[float]:
    """Map unrotated CropBox coordinates into the displayed page (clockwise)."""
    w, h = size
    x1, y1, x2, y2 = box
    if rotation == 90:
        return [h - y2, x1, h - y1, x2]
    if rotation == 180:
        return [w - x2, h - y2, w - x1, h - y1]
    if rotation == 270:
        return [y1, w - x2, y2, w - x1]
    return list(box)


def extract_pdf_markers(pdf_path: Path, output: Path) -> dict:
    # Lazy import keeps image-only CLI operation usable without Spire's native runtime.
    from spire.pdf import PdfDocument, PdfTextFinder, PdfPageRotateAngle

    doc = PdfDocument()
    pages = []
    try:
        doc.LoadFromFile(str(pdf_path.resolve()))
        for index in range(doc.Pages.Count):
            item: dict[str, Any] = {"page_index": index + 1, "markers": []}
            try:
                page = doc.Pages.get_Item(index)
                rotation = page.Rotation.value * 90
                # Extract in a stable frame; Spire's rotated text rectangles are not
                # the same coordinate frame as Poppler's displayed page.
                page.Rotation = PdfPageRotateAngle.RotateAngle0
                size = float(page.ActualSize.Width), float(page.ActualSize.Height)
                item["rotation"] = rotation
                item["size_points"] = list(reversed(size)) if rotation in {90, 270} else list(size)
                words = []
                for fragment in PdfTextFinder(page).FindAllText():
                    text, box = str(fragment.Text).strip(), _bounds(fragment)
                    if text and box:
                        words.append({"text": text, "bbox": box})
                item["text_fragments"] = len(words)
                for word in words:
                    kind = word["text"].upper()
                    if kind not in {"FAI", "SPC"}:
                        continue
                    value = _value_below(word, words, r"\d{1,6}" if kind == "FAI" else r"[A-Za-z]{1,3}")
                    box = _marker_box(word, value, size)
                    if box[0] >= box[2] or box[1] >= box[3]:
                        continue
                    item["markers"].append({"id": f"p{index+1:03d}_{len(item['markers'])+1:03d}",
                                            "kind": kind, "value": value["text"] if value else None,
                                            "bbox": rotate_box(box, size, rotation)})
                item["status"] = "ok" if words else "no_text"
            except Exception as exc:
                item.update(status="error", error=f"{type(exc).__name__}: {exc}", markers=[])
            pages.append(item)
    finally:
        doc.Close()
    result = {"schema_version": 1, "source_pdf": str(pdf_path.resolve()),
              "coordinate_system": "Spire page top-left, points", "pages": pages}
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(output)
    return result


def load_page_markers(path: Path | None, page_index: int, image_size: tuple[int, int]) -> dict:
    """Convert a page's Spire coordinates to the actual rendered page dimensions."""
    empty = {"status": "unavailable", "markers": []}
    if path is None:
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        page = next(p for p in data["pages"] if p["page_index"] == page_index)
        if page["status"] != "ok":
            return {**empty, "status": page["status"], "error": page.get("error")}
        width, height = page["size_points"]
        if not all(math.isfinite(v) and v > 0 for v in (width, height)):
            raise ValueError("Invalid PDF page dimensions")
        sx, sy = image_size[0] / width, image_size[1] / height
        markers = []
        for marker in page["markers"]:
            box = marker["bbox"]
            if len(box) != 4 or not all(math.isfinite(v) for v in box) or marker["kind"] not in {"FAI", "SPC"}:
                continue
            mapped = [box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy]
            markers.append({**marker, "bbox": mapped})
        return {"status": "ok", "markers": markers}
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        return {**empty, "error": f"{type(exc).__name__}: {exc}"}


def markers_in_region(markers: list[dict], region: list | tuple) -> list[dict]:
    """Clip markers intersecting a module/tile and translate into its coordinates."""
    x, y, right, bottom = region
    result = []
    for marker in markers:
        b = marker["bbox"]
        box = [max(b[0], x), max(b[1], y), min(b[2], right), min(b[3], bottom)]
        if box[0] < box[2] and box[1] < box[3]:
            result.append({**marker, "bbox": [box[0] - x, box[1] - y, box[2] - x, box[3] - y]})
    return result


def draw_marker_hints(image: Image.Image, markers: list[dict]) -> Image.Image:
    """Draw rectangles on a copy; never annotate text, connecting lines or crop sources."""
    annotated = image.copy()
    draw = ImageDraw.Draw(annotated)
    stroke = max(2, round(min(image.size) * 0.001))
    for marker in markers:
        if marker["kind"] not in {"FAI", "SPC"}:
            continue
        b = marker["bbox"]
        box = [max(0, round(b[0])), max(0, round(b[1])),
               min(image.width - 1, round(b[2])), min(image.height - 1, round(b[3]))]
        if box[0] < box[2] and box[1] < box[3]:
            draw.rectangle(box, outline=(220, 0, 0) if marker["kind"] == "FAI" else (0, 90, 230), width=stroke)
    return annotated


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = extract_pdf_markers(args.pdf, args.output)
    print(f"Spire: {len(result['pages'])} pages, {sum(len(p['markers']) for p in result['pages'])} marker hints")
