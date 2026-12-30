"""Locate drawing metadata in displayed PDF coordinates and crop the original page PNG."""
from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from PIL import Image

from spire_fai_markers import extract_page_words

PIPELINE_STOPPING = threading.Event()
_REVISION = "metadata_revision.png"
_TITLE = "metadata_title.png"

if TYPE_CHECKING:
    import fitz

    Words = list[tuple[str, fitz.Rect]]
    Bounds = tuple[float, float, float, float]


def _row(words: Words, anchor: fitz.Rect, labels: tuple[str, ...]) -> fitz.Rect | None:
    """Match ordered labels on a common baseline. CAD PDFs often overprint labels."""
    h = anchor.height
    start = anchor.x1
    for label in labels:
        last = next((box for text, box in words if text == label
                     and start - h * 0.3 <= box.x0 < anchor.x0 + 120 * h
                     and abs(box.y0 - anchor.y0) < 0.7 * h), None)
        if last is None:
            return None
        start = last.x1
    return last


def _horizontal_rules(page: fitz.Page, header: fitz.Rect) -> list[tuple[float, float, float]]:
    """Join the separate cell edges drawn by CAD exports into full table rules."""
    import fitz

    h = header.height
    matrix = page.rotation_matrix
    segments = []
    for path in page.get_cdrawings():
        for item in path["items"]:
            if item[0] not in {"l", "re"}:
                continue
            rect = fitz.Rect(*item[1], *item[2]) if item[0] == "l" else fitz.Rect(item[1])
            rect = rect.normalize() * matrix
            if rect.width < h or rect.x1 < header.x0 or rect.y1 < header.y1:
                continue
            if item[0] == "l" and rect.height > 0.1 * h:
                continue
            for y in {rect.y0, rect.y1}:
                segments.append((round(y, 1), rect.x0, rect.x1))

    rules: list[list[float]] = []
    for y, left, right in sorted(segments):
        if rules and rules[-1][0] == y and left <= rules[-1][2] + 0.2 * h:
            rules[-1][2] = max(right, rules[-1][2])
        else:
            rules.append([y, left, right])
    return [(y, left, right) for y, left, right in rules
            if header.x0 - 5*h <= left <= header.x0 and header.x1 <= right <= header.x1 + header.width]


def _revision_bounds(page: fitz.Page, words: Words) -> Bounds | None:
    for label, rev in words:
        if label != "REV":
            continue
        end = _row(words, rev, ("ECO", "DESCRIPTION", "OF", "REVISION"))
        if end is None:
            continue
        header = rev | end
        h = header.height
        rules = _horizontal_rules(page, header)
        # Follow consecutive full-width dividers, including all lines of each record.
        last_rule = header.y1
        edges = []
        for y, left, right in rules:
            if y - last_rule > 12 * h:
                break
            if y > last_rule:
                edges.append((left, right))
                last_rule = y

        # A drawing can switch from vector lines to flattened borders mid-table.
        # Extend past the last separator only for consecutive version/date pairs.
        bottom = last_rule if len(edges) >= 2 else header.y1
        left = min((a for a, _ in edges), default=header.x0 - 2*h)
        right = max((b for _, b in edges), default=header.x1)
        versions = [box for text, box in words if re.fullmatch(r"[A-Z0-9]{1,5}", text)
                    and abs(box.x0 - rev.x0) < 2*h and box.y0 > bottom]
        dates = sorted((box for text, box in words if re.fullmatch(r"\d{1,4}[-./]\d{1,2}[-./]\d{1,4}", text)
                        and header.x0 + 0.3*header.width < box.x0 < header.x1 + header.width
                        and box.y0 > bottom), key=lambda box: box.y0)
        for date in dates:
            if date.y0 - bottom > 12*h:
                break
            if any(bottom <= v.y0 <= date.y1 for v in versions):
                bottom = date.y1
                right = max(right, date.x1 + h)
        if bottom > header.y1:
            return left - h, header.y0 - 3*h, right + h, bottom + 1.5*h
    return None


def _title_bounds(words: Words) -> Bounds | None:
    for label, drawing in words:
        if label != "DRAWING":
            continue
        rev = _row(words, drawing, ("NUMBER", "REV"))
        if rev is None:
            continue
        h = drawing.height
        title = next((box for text, box in words if text == "TITLE"
                      and abs(box.x0 - drawing.x0) < 3*h
                      and h < drawing.y0 - box.y0 < 35*h), None)
        if title is None:
            continue
        # Include the complete title cell (even handwriting without PDF text)
        # and the value under REV. Keep the adjacent DRAFTER/DATE cells out.
        values = [box for text, box in words if re.fullmatch(r"[A-Z0-9-]{1,8}", text)
                  and abs(box.x0 - rev.x0) < 4*h and rev.y1 <= box.y0 <= rev.y1 + 5*h]
        if values:
            return (min(title.x0, drawing.x0) - 2*h, title.y0 - 2*h,
                    max(rev.x1, *(box.x1 for box in values)) + 3*h,
                    max(box.y1 for box in values) + 2*h)
    return None


def _crop_in_child(
    pdf_path: Path, page_path: Path, output_dir: Path,
) -> tuple[Path | None, Path | None]:
    """Return only fresh, positively located crops. Never reuse stale PNGs on resume."""
    import fitz

    with fitz.open(pdf_path) as doc:
        page = doc[0]
        width, height = page.rect.width, page.rect.height
        words = sorted(((w["text"].upper().rstrip(".:#"), fitz.Rect(w["bbox"]))
                        for w in extract_page_words(page, fitz)), key=lambda w: w[1].x0)
        revision = _revision_bounds(page, words)
        title = _title_bounds(words)
    if not revision and not title:
        return None, None

    with Image.open(page_path) as image:
        sx, sy = image.width / width, image.height / height

        def save(bounds: Bounds | None, name: str) -> Path | None:
            if not bounds:
                return None
            x0, y0, x1, y1 = bounds
            box = (max(0, math.floor(x0 * sx)), max(0, math.floor(y0 * sy)),
                   min(image.width, math.ceil(x1 * sx)), min(image.height, math.ceil(y1 * sy)))
            path = output_dir / name
            crop = image.crop(box)
            try:
                crop.save(path)
            finally:
                crop.close()
            return path

        return save(revision, _REVISION), save(title, _TITLE)


def _terminate_child(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def crop_page1_metadata(
    pdf_path: Path, page_path: Path, output_dir: Path,
    *, cancelled: Callable[[], bool] | None = None,
) -> tuple[Path | None, Path | None]:
    """Isolate PyMuPDF execution in a cancellable child process."""
    if PIPELINE_STOPPING.is_set() or (cancelled and cancelled()):
        return None, None
    command = [
        sys.executable, "-m", "web_backend.page1_layout",
        str(pdf_path.resolve()), str(page_path.resolve()), str(output_dir.resolve()),
    ]
    runtime_keys = {
        "PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "LC_CTYPE",
        "PYTHONPATH", "PYTHONHOME", "PYTHONIOENCODING", "PYTHONUTF8",
        "PYTHONDONTWRITEBYTECODE", "VIRTUAL_ENV", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
    }
    child_env = {k: v for k, v in os.environ.items() if k in runtime_keys}
    child_env["PYTHON_DOTENV_DISABLED"] = "1"
    child = subprocess.Popen(
        command,
        cwd=Path(__file__).resolve().parents[1],
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        while True:
            try:
                stdout, stderr = child.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if PIPELINE_STOPPING.is_set() or (cancelled and cancelled()):
                    return None, None
        if PIPELINE_STOPPING.is_set() or (cancelled and cancelled()):
            return None, None
        if child.returncode:
            raise RuntimeError(f"Page 1 crop failed ({child.returncode}): {stderr[-500:]}")
        lines = [line for line in stdout.splitlines() if line.strip()]
        if not lines:
            return None, None
        revision, title = json.loads(lines[-1])
        return (
            output_dir / _REVISION if revision else None,
            output_dir / _TITLE if title else None,
        )
    finally:
        _terminate_child(child)
        if child.stdout:
            child.stdout.close()
        if child.stderr:
            child.stderr.close()


if __name__ == "__main__":
    paths = _crop_in_child(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
    print(json.dumps([bool(path) for path in paths]))
