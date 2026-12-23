#!/usr/bin/env python3
"""Standalone non-Docker verification script for PyMuPDF FAI/SPC marker extraction.

Usage:
  1. Run built-in synthetic verification suite (zero external files, zero Docker):
       python3 tests/verify_pdf_markers.py

  2. Inspect real PDF drawings and optionally save red/blue preview PNGs:
       python3 tests/verify_pdf_markers.py debugging_point1.pdf reference.pdf \\
           --dump-preview /tmp/marker_preview

  3. Run strict regression assertions against real PDF drawings:
       python3 tests/verify_pdf_markers.py \\
           --case debugging_point1.pdf:1:fai=14,spc=11,min_seeds=13 \\
           --case reference.pdf:2:fai=18,spc=19 \\
           --case reference.pdf:5:fai=14,spc=9
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Any

PROJECT_DIR = Path(__file__).resolve().parents[1]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import fitz
from PIL import Image

from spire_fai_markers import (
    MARKER_EXTRACTOR,
    MARKER_SCHEMA_VERSION,
    draw_marker_hints,
    extract_pdf_markers,
    generate_seed_candidates,
    load_page_markers,
    select_seed_in_region,
)


def _draw_per_glyph(
    page: fitz.Page,
    x: float,
    y: float,
    text: str,
    *,
    fontsize: float = 12.0,
    y_jitters: list[float] | None = None,
    double_struck: bool = False,
) -> None:
    font = fitz.Font("helv")
    cx = x
    for idx, ch in enumerate(text):
        dy = y_jitters[idx] if y_jitters and idx < len(y_jitters) else 0.0
        page.insert_text((cx, y + dy), ch, fontname="helv", fontsize=fontsize)
        if double_struck:
            page.insert_text((cx + 0.08, y + dy), ch, fontname="helv", fontsize=fontsize)
        cx += font.text_length(ch, fontsize=fontsize)


def _render_page_image(pdf_path: Path, page_index: int, dpi: int = 144) -> Image.Image:
    with fitz.open(str(pdf_path)) as doc:
        pix = doc[page_index - 1].get_pixmap(dpi=dpi, alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _check_synthetic_suite(preview_dir: Path | None) -> list[str]:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        # Case 1: ABBYY-style per-glyph Tj, 4/6-digit FAI numbers, baseline jitter,
        # false-positive words (FAIL/FAIR/SPCS), double-struck synthetic bold, and a blank page.
        doc = fitz.open()
        p1 = doc.new_page(width=800, height=500)
        _draw_per_glyph(p1, 90, 100, "FAI")
        _draw_per_glyph(p1, 90, 116, "1024")
        _draw_per_glyph(p1, 140, 100, "SPC", y_jitters=[0.04, -0.06, 0.04])
        _draw_per_glyph(p1, 144, 116, "AB")
        # Same-line distractor across the page
        _draw_per_glyph(p1, 560, 100, "REV.")
        _draw_per_glyph(p1, 260, 100, "FAI")
        _draw_per_glyph(p1, 260, 116, "123456")
        # False positives that broke naive <=2-char merging
        _draw_per_glyph(p1, 400, 100, "FAIL")
        _draw_per_glyph(p1, 400, 116, "99")
        _draw_per_glyph(p1, 460, 100, "FAIR")
        _draw_per_glyph(p1, 460, 116, "88")
        _draw_per_glyph(p1, 510, 100, "SPCS")
        _draw_per_glyph(p1, 510, 116, "X")
        # Double-struck synthetic bold
        _draw_per_glyph(p1, 100, 260, "FAI", double_struck=True)
        _draw_per_glyph(p1, 100, 276, "7", double_struck=True)
        _draw_per_glyph(p1, 145, 260, "SPC", double_struck=True)
        _draw_per_glyph(p1, 149, 276, "J", double_struck=True)
        # Blank page (no text layer)
        doc.new_page(width=400, height=300)

        abbyy_pdf = root / "synthetic_abbyy.pdf"
        abbyy_json = root / "synthetic_abbyy.json"
        doc.save(abbyy_pdf)
        doc.close()

        result = extract_pdf_markers(abbyy_pdf, abbyy_json)
        if result.get("schema_version") != MARKER_SCHEMA_VERSION or result.get("extractor") != MARKER_EXTRACTOR:
            failures.append(f"[synthetic_abbyy] unexpected metadata: {result.get('schema_version')}/{result.get('extractor')}")
        page1, page2 = result["pages"][0], result["pages"][1]
        fai_vals = sorted(m["value"] for m in page1["markers"] if m["kind"] == "FAI")
        spc_vals = sorted(m["value"] for m in page1["markers"] if m["kind"] == "SPC")
        if fai_vals != ["1024", "123456", "7"]:
            failures.append(f"[synthetic_abbyy] expected FAI ['1024', '123456', '7'], got {fai_vals}")
        if spc_vals != ["AB", "J"]:
            failures.append(f"[synthetic_abbyy] expected SPC ['AB', 'J'], got {spc_vals}")
        if page2["status"] != "no_text" or page2["markers"]:
            failures.append(f"[synthetic_abbyy] page 2 expected no_text, got {page2['status']}")

        # Downstream contract: load_page_markers -> generate_seed_candidates -> select_seed_in_region
        page_img = _render_page_image(abbyy_pdf, 1, dpi=144)
        hints = load_page_markers(abbyy_json, 1, page_img.size)
        plan = generate_seed_candidates(hints, page_img.size)
        if plan["status"] != "ok" or len(plan["candidates"]) != 3:
            failures.append(f"[synthetic_abbyy] seed plan failed: status={plan['status']}, count={len(plan['candidates'])}")
        else:
            first_seed = plan["candidates"][0]
            selected = select_seed_in_region(plan["candidates"], [round(v) for v in first_seed["marker_bbox_full_image"]])
            if selected["marker_id"] != first_seed["marker_id"]:
                failures.append("[synthetic_abbyy] manual select_seed_in_region mismatch")
        if preview_dir is not None:
            preview_dir.mkdir(parents=True, exist_ok=True)
            draw_marker_hints(page_img, hints["markers"]).save(preview_dir / "synthetic_abbyy_p1.png")

        # Case 2: Rotated pages (/Rotate 90, 180, 270) + non-zero CropBox pixel alignment.
        for rot, text_rot, (x, y), (nx, ny) in (
            (90, 90, (200, 300), (218, 300)),
            (180, 180, (300, 400), (300, 382)),
            (270, 270, (250, 300), (232, 300)),
        ):
            rdoc = fitz.open()
            rp = rdoc.new_page(width=600, height=800)
            rp.insert_text((x, y), "FAI", fontsize=14, rotate=text_rot)
            rp.insert_text((nx, ny), "740", fontsize=14, rotate=text_rot)
            rp.insert_text((10, 15), "FAI", fontsize=14, rotate=text_rot)  # outside CropBox
            rp.set_cropbox(fitz.Rect(50, 40, 550, 760))
            rp.set_rotation(rot)
            rpdf = root / f"synthetic_rot_{rot}.pdf"
            rjson = root / f"synthetic_rot_{rot}.json"
            rdoc.save(rpdf)
            rdoc.close()

            rres = extract_pdf_markers(rpdf, rjson)
            rp1 = rres["pages"][0]
            markers = rp1["markers"]
            if len(markers) != 1 or markers[0]["kind"] != "FAI" or markers[0]["value"] != "740":
                failures.append(f"[synthetic_rot_{rot}] expected 1 FAI '740', got {markers}")
                continue
            rimg = _render_page_image(rpdf, 1, dpi=72)
            rhints = load_page_markers(rjson, 1, rimg.size)
            box = rhints["markers"][0]["bbox"]
            pixels = rimg.load()
            xs, ys = [], []
            for py in range(rimg.height):
                for px in range(rimg.width):
                    if pixels[px, py][0] < 200:
                        xs.append(px)
                        ys.append(py)
            if not xs or not (box[0] <= min(xs) and box[1] <= min(ys) and box[2] >= max(xs) and box[3] >= max(ys)):
                failures.append(
                    f"[synthetic_rot_{rot}] marker bbox {[round(v, 1) for v in box]} "
                    f"does not enclose rendered pixels {(min(xs), min(ys), max(xs), max(ys)) if xs else None}"
                )
            if preview_dir is not None:
                draw_marker_hints(rimg, rhints["markers"]).save(preview_dir / f"synthetic_rot_{rot}_p1.png")

    return failures


def _parse_case(spec: str) -> tuple[Path, int, dict[str, int]]:
    """Parse '<pdf_path>:<page_index>:<k=v,k=v,...>'."""
    parts = spec.rsplit(":", 2)
    if len(parts) != 3:
        raise ValueError(f"Invalid --case spec {spec!r}; expected '<pdf>:<page>:<k=v,...>'")
    pdf_path = Path(parts[0]).expanduser().resolve()
    page_index = int(parts[1])
    rules: dict[str, int] = {}
    for item in parts[2].split(","):
        item = item.strip()
        if not item:
            continue
        key, val = item.split("=", 1)
        rules[key.strip()] = int(val.strip())
    return pdf_path, page_index, rules


def _inspect_real_pdfs(
    pdfs: list[Path],
    cases: list[tuple[Path, int, dict[str, int]]],
    preview_dir: Path | None,
) -> list[str]:
    failures: list[str] = []
    all_pdfs: list[Path] = []
    for p in pdfs + [c[0] for c in cases]:
        resolved = p.expanduser().resolve()
        if resolved not in all_pdfs:
            all_pdfs.append(resolved)

    extracted: dict[Path, tuple[dict[str, Any], Path]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        for idx, pdf_path in enumerate(all_pdfs):
            if not pdf_path.is_file():
                failures.append(f"[real_pdf] file not found: {pdf_path}")
                continue
            out_json = tmp_root / f"markers_{idx}.json"
            result = extract_pdf_markers(pdf_path, out_json)
            extracted[pdf_path] = (result, out_json)

            print(f"\n=== Real PDF: {pdf_path.name} (extractor={result.get('extractor')}, v{result.get('schema_version')}) ===")
            print(f"{'Page':>4} | {'Status':<8} | {'Rot':>3} | {'Words':>6} | {'FAI':>4} | {'SPC':>4} | {'Seeds':>5} | {'Rej':>3} | Sample FAIs")
            print("-" * 82)
            for page in result["pages"]:
                pno = page["page_index"]
                w_pt, h_pt = page.get("size_points", [1000, 800])
                img_size = (max(1, round(w_pt * 2)), max(1, round(h_pt * 2)))
                hints = load_page_markers(out_json, pno, img_size)
                plan = generate_seed_candidates(hints, img_size)
                fais = [m for m in page["markers"] if m["kind"] == "FAI"]
                spcs = [m for m in page["markers"] if m["kind"] == "SPC"]
                sample = ", ".join(str(m.get("value") or "?") for m in fais[:8])
                if len(fais) > 8:
                    sample += ", ..."
                print(
                    f"{pno:>4} | {page['status']:<8} | {page.get('rotation', 0):>3} | "
                    f"{page.get('text_fragments', 0):>6} | {len(fais):>4} | {len(spcs):>4} | "
                    f"{len(plan['candidates']):>5} | {len(plan['rejected']):>3} | {sample}"
                )
                if preview_dir is not None and page["status"] == "ok" and page["markers"]:
                    preview_dir.mkdir(parents=True, exist_ok=True)
                    img = _render_page_image(pdf_path, pno, dpi=144)
                    mapped = load_page_markers(out_json, pno, img.size)
                    draw_marker_hints(img, mapped["markers"]).save(
                        preview_dir / f"{pdf_path.stem}_p{pno:03d}.png"
                    )

        for pdf_path, page_index, rules in cases:
            if pdf_path not in extracted:
                continue
            result, out_json = extracted[pdf_path]
            page = next((p for p in result["pages"] if p["page_index"] == page_index), None)
            if page is None:
                failures.append(f"[{pdf_path.name}:p{page_index}] page not found")
                continue
            w_pt, h_pt = page.get("size_points", [1000, 800])
            img_size = (max(1, round(w_pt * 2)), max(1, round(h_pt * 2)))
            hints = load_page_markers(out_json, page_index, img_size)
            plan = generate_seed_candidates(hints, img_size)
            actual = {
                "fai": sum(1 for m in page["markers"] if m["kind"] == "FAI"),
                "spc": sum(1 for m in page["markers"] if m["kind"] == "SPC"),
                "seeds": len(plan["candidates"]),
            }
            for key, expected in rules.items():
                if key in actual and actual[key] != expected:
                    failures.append(
                        f"[{pdf_path.name}:p{page_index}] expected {key}=={expected}, got {actual[key]}"
                    )
                elif key.startswith("min_") and key[4:] in actual and actual[key[4:]] < expected:
                    failures.append(
                        f"[{pdf_path.name}:p{page_index}] expected {key[4:]}>={expected}, got {actual[key[4:]]}"
                    )
                elif key not in actual and not (key.startswith("min_") and key[4:] in actual):
                    failures.append(f"[{pdf_path.name}:p{page_index}] unknown rule key: {key}")

    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pdfs", nargs="*", type=Path, help="Optional real PDF files to inspect")
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        help="Strict assertion: '<pdf_path>:<page>:<fai=N,spc=N,min_fai=N,min_spc=N,seeds=N,min_seeds=N>'",
    )
    parser.add_argument("--skip-synthetic", action="store_true", help="Skip built-in synthetic PDF checks")
    parser.add_argument("--dump-preview", type=Path, default=None, help="Save red/blue marker preview PNGs here")
    args = parser.parse_args()

    parsed_cases = [_parse_case(spec) for spec in args.case]
    failures: list[str] = []

    if not args.skip_synthetic:
        print("Running built-in synthetic PDF verification suite (PyMuPDF, no Docker)...")
        syn_failures = _check_synthetic_suite(args.dump_preview)
        if syn_failures:
            failures.extend(syn_failures)
        else:
            print("  [PASS] Per-glyph Tj (ABBYY style), 4/6-digit FAI, baseline jitter, false-positive suppression, double-struck bold, blank page")
            print("  [PASS] Rotated pages (90/180/270) + non-zero CropBox pixel alignment")
            print("  [PASS] Downstream pipeline contract (load_page_markers -> generate_seed_candidates -> select_seed_in_region)")

    if args.pdfs or parsed_cases:
        failures.extend(_inspect_real_pdfs(args.pdfs, parsed_cases, args.dump_preview))

    if args.dump_preview is not None:
        print(f"\nPreview PNGs written to: {args.dump_preview.resolve()}")

    if failures:
        print("\nFAILED CHECKS:")
        for err in failures:
            print(f"  - {err}")
        return 1

    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
