"""PyMuPDF text markers and deterministic FAI-centred Stage 2 seed crops."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw


DEFAULT_SEED_MARKER_SCALE = 10.0
DEFAULT_SEED_MIN_PAGE_FRACTION = 0.12
MARKER_SCHEMA_VERSION = 2
MARKER_EXTRACTOR = "pymupdf"


def _center(box: list[float]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def extract_page_words(page: Any, fitz: Any) -> list[dict[str, Any]]:
    """Extract page words in displayed CropBox top-left coordinates (points)."""
    page_rect = page.rect
    rotation_matrix = page.rotation_matrix
    words: list[dict[str, Any]] = []
    for entry in page.get_text("words"):
        text = str(entry[4]).strip()
        if not text:
            continue
        rect = fitz.Rect(entry[0], entry[1], entry[2], entry[3]) * rotation_matrix
        box = [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)]
        if not (all(math.isfinite(v) for v in box) and box[2] > box[0] and box[3] > box[1]):
            continue
        if not rect.intersects(page_rect):
            continue
        words.append({"text": text, "bbox": box})
    return words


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
    # Lazy import keeps image-only CLI operation usable without PyMuPDF installed.
    import fitz

    pages = []
    with fitz.open(str(pdf_path.resolve())) as doc:
        for index, page in enumerate(doc):
            item: dict[str, Any] = {"page_index": index + 1, "markers": []}
            try:
                rotation = int(page.rotation) % 360
                # page.rect is already the displayed (post-rotation) CropBox in points,
                # matching `pdftoppm -png -cropbox`.
                size = float(page.rect.width), float(page.rect.height)
                item["rotation"] = rotation
                item["size_points"] = [size[0], size[1]]
                words = extract_page_words(page, fitz)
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
                                            "bbox": box})
                item["status"] = "ok" if words else "no_text"
            except Exception as exc:
                item.update(status="error", error=f"{type(exc).__name__}: {exc}", markers=[])
            pages.append(item)
    result = {"schema_version": MARKER_SCHEMA_VERSION, "extractor": MARKER_EXTRACTOR,
              "source_pdf": str(pdf_path.resolve()),
              "coordinate_system": "PyMuPDF displayed CropBox top-left, points", "pages": pages}
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(output)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return result


def count_estimated_fai_points(markers_path: Path, *, dpi: float = 180.0) -> tuple[int, int] | None:
    """Count valid automatic FAI candidates from cached text-layer markers without rendering PNGs.

    Returns ``(estimated_points, page_count)`` when at least one page has readable text
    (including valid zero-FAI drawings), or ``None`` when the marker file is unreadable
    or contains no readable pages.
    """
    if not markers_path.is_file():
        return None
    try:
        data = json.loads(markers_path.read_text(encoding="utf-8"))
        pages = data.get("pages")
        if not isinstance(pages, list) or not pages:
            return None
        scale = max(1.0, float(dpi)) / 72.0
        total_points = 0
        has_readable_page = False
        for page in pages:
            page_index = int(page["page_index"])
            status = page.get("status")
            if status in {"no_text", "error"}:
                continue
            if status != "ok":
                return None
            size_points = page.get("size_points")
            if not isinstance(size_points, list) or len(size_points) != 2:
                return None
            width_px = max(1, round(float(size_points[0]) * scale))
            height_px = max(1, round(float(size_points[1]) * scale))
            hints = load_page_markers(markers_path, page_index, (width_px, height_px))
            if hints["status"] != "ok":
                return None
            has_readable_page = True
            plan = generate_seed_candidates(hints, (width_px, height_px))
            total_points += len(plan["candidates"])
        if not has_readable_page:
            return None
        return total_points, len(pages)
    except (OSError, ValueError, KeyError, TypeError):
        return None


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
            mapped = [max(0, mapped[0]), max(0, mapped[1]),
                      min(image_size[0], mapped[2]), min(image_size[1], mapped[3])]
            if mapped[0] < mapped[2] and mapped[1] < mapped[3]:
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


def _same_marker(left: dict, right: dict) -> bool:
    a, b = left["bbox"], right["bbox"]
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    areas = [(box[2] - box[0]) * (box[3] - box[1]) for box in (a, b)]
    return min(areas) > 0 and max(areas) <= 2 * min(areas) and intersection / min(areas) >= .65


def generate_seed_candidates(
    page_hints: dict, page_size: tuple[int, int],
    marker_scale: float = DEFAULT_SEED_MARKER_SCALE,
    min_page_fraction: float = DEFAULT_SEED_MIN_PAGE_FRACTION,
) -> dict:
    """Build once per page; numbers alone never identify or merge distinct markers."""
    width, height = page_size
    if width <= 0 or height <= 0 or not math.isfinite(marker_scale) or marker_scale < 1:
        raise ValueError("Invalid page size or seed marker scale")
    if not math.isfinite(min_page_fraction) or not 0 < min_page_fraction <= 1:
        raise ValueError("Seed minimum page fraction must be within (0, 1]")
    messages = {
        "no_text": "PDF 本页没有可提取文字层，无法生成 FAI 初始框；请使用带文字层的 PDF。",
        "error": "PDF 本页文字提取失败，无法生成 FAI 初始框；请检查 spire_extraction.log。",
        "unavailable": "缺少或无法读取 PDF 标记提取结果，无法生成 FAI 初始框；请检查依赖及提取日志。",
    }
    status = page_hints.get("status", "unavailable")
    if status != "ok":
        return {"status": status, "message": messages.get(status, messages["unavailable"]),
                "candidates": [], "rejected": []}
    groups: list[list[dict]] = []
    rejected = []
    for marker in page_hints["markers"]:
        if marker["kind"] != "FAI":
            continue
        if not re.fullmatch(r"\d{1,6}", str(marker.get("value") or "")):
            rejected.append({"marker": marker, "reason": "missing_fai_number"})
            continue
        group = next((g for g in groups if any(_same_marker(marker, m) for m in g)), None)
        if group is None:
            groups.append([marker])
        else:
            group.append(marker)
    candidates = []
    spcs = [m for m in page_hints["markers"] if m["kind"] == "SPC" and m.get("value")]
    for group in groups:
        if len({m["value"] for m in group}) != 1:
            rejected.append({"markers": group, "reason": "conflicting_fai_numbers"})
            continue
        marker = group[0]
        b = marker["bbox"]
        cx, cy = _center(b)
        diameter = max(b[2] - b[0], b[3] - b[1])
        side = max(marker_scale * diameter, min_page_fraction * min(page_size))
        seed = [max(0, math.floor(cx - side / 2)), max(0, math.floor(cy - side / 2)),
                min(width, math.ceil(cx + side / 2)), min(height, math.ceil(cy + side / 2))]
        # Proximity is diagnostic evidence only. Field extraction must confirm SPC
        # from the final crop; do not persist a speculative code as an established field.
        nearby_spcs = sorted((m for m in spcs if math.dist(_center(m["bbox"]), (cx, cy)) <= 3 * diameter),
                             key=lambda m: math.dist(_center(m["bbox"]), (cx, cy)))
        candidates.append({"marker_id": marker["id"], "fai_number": marker["value"],
                           "marker_bbox_full_image": list(b), "initial_bbox_full_image": seed,
                           "spc_code": None, "spc_candidates": nearby_spcs,
                           "source_marker_ids": [m["id"] for m in group]})
    return {"status": "needs_review" if rejected else "ok", "candidates": candidates, "rejected": rejected,
            "message": f"{len(rejected)} 个 FAI 文字候选缺少编号或编号冲突，未自动提交 Stage 3。" if rejected else ""}


def select_seed_in_region(seeds: list[dict], focus_box: list[int]) -> dict:
    """Manual selection must intersect a real FAI marker, never infer a leader relation."""
    x1, y1, x2, y2 = focus_box
    matches = []
    for seed in seeds:
        b = seed["marker_bbox_full_image"]
        if min(x2, b[2]) > max(x1, b[0]) and min(y2, b[3]) > max(y1, b[1]):
            matches.append(seed)
    if len(matches) != 1:
        raise ValueError("请让选区包含一个可读取编号的 FAI 标记；当前没有唯一匹配，手动选框已保留。")
    return matches[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = extract_pdf_markers(args.pdf, args.output)
    print(f"PyMuPDF: {len(result['pages'])} pages, {sum(len(p['markers']) for p in result['pages'])} marker hints")
