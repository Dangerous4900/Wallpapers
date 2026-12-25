#!/usr/bin/env python3
"""Generate lightweight thumbnails and a README.md gallery for wallpapers."""

from __future__ import annotations

import argparse
import html
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 250_000_000

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"}
IGNORE_DIRS = {".git", ".github", "thumbnails", "videowall", "__pycache__", "node_modules"}
THUMB_DIR = Path("thumbnails")
README_PATH = Path("README.md")

THUMB_MAX_WIDTH = 480
THUMB_MAX_HEIGHT = 480
THUMB_QUALITY = 78
DISPLAY_WIDTH = 240
COLUMNS = 4
SECTION_SIZE = 60
BG_COLOR = (13, 17, 23)  # GitHub dark canvas (#0d1117)


def natural_key(text: str) -> list[int | str]:
    parts = re.split(r"(\d+)", text.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def gfm_slug(heading: str) -> str:
    slug = heading.strip().lower().replace(" ", "-")
    slug = re.sub(r"[^a-z0-9_-]", "", slug)
    return slug


def find_wallpapers(root: Path) -> list[Path]:
    wallpapers: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS and not d.startswith(".")]
        for fname in filenames:
            if fname.startswith("."):
                continue
            path = Path(dirpath) / fname
            if path.suffix.lower() in IMAGE_EXTS:
                wallpapers.append(path.relative_to(root))
    wallpapers.sort(key=lambda p: natural_key(p.as_posix()))
    return wallpapers


def thumb_path_for(rel_path: Path) -> Path:
    return THUMB_DIR / f"{rel_path.as_posix()}.jpg"


def generate_one(args: tuple[str, str, bool]) -> tuple[str, str]:
    src_str, dst_str, force = args
    src = Path(src_str)
    dst = Path(dst_str)

    if dst.exists() and not force:
        return src_str, "skipped"

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as img:
            if getattr(img, "is_animated", False):
                img.seek(0)
            img = ImageOps.exif_transpose(img)

            if img.mode == "P":
                img = img.convert("RGBA" if "transparency" in img.info else "RGB")

            if img.mode in ("RGBA", "LA"):
                background = Image.new("RGB", img.size, BG_COLOR)
                alpha = img.split()[-1]
                background.paste(img.convert("RGB"), mask=alpha)
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")

            img.thumbnail((THUMB_MAX_WIDTH, THUMB_MAX_HEIGHT), Image.Resampling.LANCZOS)
            img.save(
                dst,
                format="JPEG",
                quality=THUMB_QUALITY,
                optimize=True,
                progressive=True,
            )
        return src_str, "created"
    except Exception as exc:  # noqa: BLE001
        if dst.exists():
            dst.unlink(missing_ok=True)
        print(f"WARNING: failed to thumbnail {src_str}: {exc}", file=sys.stderr)
        return src_str, "failed"


def cleanup_orphans(expected_thumbs: set[Path]) -> int:
    if not THUMB_DIR.exists():
        return 0
    removed = 0
    for path in list(THUMB_DIR.rglob("*")):
        if path.is_file() and path not in expected_thumbs:
            path.unlink()
            removed += 1
    for path in sorted(THUMB_DIR.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    return removed


def build_readme(wallpapers: list[Path], failed: set[str]) -> str:
    total = len(wallpapers)
    sections: list[tuple[str, str, list[Path]]] = []
    used_slugs: dict[str, int] = {}

    for i in range(0, total, SECTION_SIZE):
        chunk = wallpapers[i : i + SECTION_SIZE]
        start_label = chunk[0].stem
        end_label = chunk[-1].stem
        heading = f"{start_label}-{end_label}" if len(chunk) > 1 else start_label
        base_slug = gfm_slug(heading) or f"section-{i // SECTION_SIZE + 1}"
        count = used_slugs.get(base_slug, 0)
        used_slugs[base_slug] = count + 1
        slug = base_slug if count == 0 else f"{base_slug}-{count}"
        sections.append((heading, slug, chunk))

    lines: list[str] = [
        "# Wallpapers",
        "",
        f"**{total} wallpapers** — click any preview to view or download the full-resolution image.",
        "",
    ]

    if len(sections) > 1:
        nav = " · ".join(f"[{heading}](#{slug})" for heading, slug, _ in sections)
        lines.extend([nav, ""])

    lines.extend(["---", ""])

    for heading, _slug, chunk in sections:
        lines.extend([f"## {heading}", "", "<table>"])
        for row_start in range(0, len(chunk), COLUMNS):
            row = chunk[row_start : row_start + COLUMNS]
            lines.append("<tr>")
            for rel_path in row:
                rel_posix = rel_path.as_posix()
                href = quote(rel_posix, safe="/")
                thumb_rel = thumb_path_for(rel_path)
                if rel_posix not in failed and thumb_rel.exists():
                    src = quote(thumb_rel.as_posix(), safe="/")
                else:
                    src = href
                label = html.escape(rel_posix, quote=True)
                lines.append(
                    f'<td align="center" width="{100 // COLUMNS}%">'
                    f'<a href="{href}"><img src="{src}" width="{DISPLAY_WIDTH}" alt="{label}"></a>'
                    f'<br><sub><a href="{href}">{label}</a></sub>'
                    f"</td>"
                )
            lines.append("</tr>")
        lines.extend(["</table>", ""])

    lines.extend(
        [
            "---",
            "",
            "<sub>Previews are generated automatically by "
            "[.github/workflows/update-preview.yml](.github/workflows/update-preview.yml).</sub>",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Regenerate all thumbnails")
    parser.add_argument(
        "--invalidate-from",
        type=Path,
        help="File listing modified image paths (one per line) to regenerate",
    )
    args = parser.parse_args()

    root = Path(".")
    wallpapers = find_wallpapers(root)
    print(f"Found {len(wallpapers)} wallpapers.")

    invalidated: set[str] = set()
    if args.invalidate_from and args.invalidate_from.exists():
        for line in args.invalidate_from.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line:
                invalidated.add(Path(line).as_posix())

    expected_thumbs = {thumb_path_for(p) for p in wallpapers}
    removed = cleanup_orphans(expected_thumbs)
    if removed:
        print(f"Removed {removed} orphaned thumbnails.")

    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    tasks = [
        (p.as_posix(), thumb_path_for(p).as_posix(), args.force or p.as_posix() in invalidated)
        for p in wallpapers
    ]

    created = skipped = 0
    failed: set[str] = set()
    workers = min(os.cpu_count() or 2, 8)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(generate_one, task) for task in tasks]
        for future in as_completed(futures):
            src_str, status = future.result()
            if status == "created":
                created += 1
            elif status == "skipped":
                skipped += 1
            else:
                failed.add(src_str)

    print(f"Thumbnails: {created} created, {skipped} unchanged, {len(failed)} failed.")

    readme_content = build_readme(wallpapers, failed)
    README_PATH.write_text(readme_content, encoding="utf-8")
    print(f"Wrote {README_PATH} ({len(readme_content.encode('utf-8'))} bytes).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
