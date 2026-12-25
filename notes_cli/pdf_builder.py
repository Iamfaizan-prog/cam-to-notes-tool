from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import textwrap
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .ledger import Ledger, LedgerRow


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def format_long_date(date_iso: str) -> str:
    try:
        d = date.fromisoformat(date_iso)
        return d.strftime("%A, %d %B %Y").replace(" 0", " ")
    except ValueError:
        return date_iso


def _make_text_page(
    *,
    title: str,
    subtitle: str = "",
    body: str = "",
    width: int = 1400,
    height: int = 1000,
) -> Image.Image:
    page = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(page)
    draw.rectangle([0, 0, width, 18], fill=(37, 99, 235))

    title_font = _load_font(46)
    sub_font = _load_font(28)
    body_font = _load_font(24)

    y = 110
    for line in textwrap.wrap(title, width=42) or [""]:
        draw.text((90, y), line, fill=(17, 24, 39), font=title_font)
        y += 60

    if subtitle:
        y += 12
        for line in textwrap.wrap(subtitle, width=65):
            draw.text((90, y), line, fill=(100, 116, 139), font=sub_font)
            y += 40

    if body:
        y += 30
        draw.line([90, y, width - 90, y], fill=(226, 232, 240), width=3)
        y += 32
        for para in body.splitlines():
            wrapped = textwrap.wrap(para, width=78) or [""]
            for line in wrapped:
                if y > height - 80:
                    break
                draw.text((90, y), line, fill=(30, 41, 59), font=body_font)
                y += 36

    return page


def build_class_pdf(
    *,
    folder: Path,
    rows: list[LedgerRow],
    ledger: Ledger,
    max_edge: int,
    jpeg_quality: int,
    dry_run: bool = False,
) -> str:
    pdf_path = folder / "class.pdf"
    valid_rows = [r for r in rows if r.dest_path and Path(r.dest_path).exists()]

    if not valid_rows:
        if pdf_path.exists():
            if dry_run:
                print(f"[DRY-RUN] Would remove {pdf_path} (no photos left)")
                return "removed"
            pdf_path.unlink()
            ledger.delete_pdf_state(pdf_path)
            return "removed"
        return "empty"

    desired_hashes = [r.sha256 for r in valid_rows]
    current_hashes = ledger.get_pdf_hashes(pdf_path)
    if pdf_path.exists() and current_hashes == desired_hashes:
        return "unchanged"

    if dry_run:
        print(f"[DRY-RUN] Would build {pdf_path} ({len(valid_rows)} page(s))")
        return "built"

    pages: list[Image.Image] = []
    built_hashes: list[str] = []

    try:
        for row in valid_rows:
            img_path = Path(row.dest_path)  # type: ignore[arg-type]
            try:
                with Image.open(img_path) as raw:
                    oriented = ImageOps.exif_transpose(raw)
                    rgb = oriented.convert("RGB")
                    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                    pages.append(rgb)
                    built_hashes.append(row.sha256)
            except Exception as exc:
                print(f"Warning: skipping corrupt image in PDF ({img_path.name}): {exc}")

        if not pages:
            return "empty"

        folder.mkdir(parents=True, exist_ok=True)
        tmp_path = folder / "class.pdf.tmp"
        pages[0].save(
            tmp_path,
            format="PDF",
            resolution=150.0,
            save_all=True,
            append_images=pages[1:],
            quality=jpeg_quality,
        )
        os.replace(tmp_path, pdf_path)
        ledger.set_pdf_hashes(pdf_path, built_hashes)
        return "built"
    finally:
        for p in pages:
            p.close()


def build_custom_pdf(
    *,
    output_pdf: Path,
    items: list[dict],
    max_edge: int,
    jpeg_quality: int,
    title: str = "",
    cover_note: str = "",
    include_dividers: bool = True,
    dry_run: bool = False,
) -> int:
    """
    Build a custom merged PDF from selected image records:
    items = [{'path': Path, 'subject': str, 'subject_name': str, 'class_date': str}, ...]
    Returns total PDF page count.
    """
    if not items:
        raise ValueError("Select at least one photo to include in the PDF.")

    if dry_run:
        return len(items)

    pages: list[Image.Image] = []
    try:
        if title.strip() or cover_note.strip():
            pages.append(
                _make_text_page(
                    title=title.strip() or "Class Notes Export",
                    subtitle=f"{len(items)} photo(s)",
                    body=cover_note.strip(),
                )
            )

        last_group: tuple[str, str] | None = None
        for item in items:
            img_path = Path(item["path"])
            if not img_path.exists():
                continue

            subj = str(item.get("subject") or "")
            subj_name = str(item.get("subject_name") or subj)
            cdate = str(item.get("class_date") or "")

            if include_dividers and (cdate, subj) != last_group:
                pages.append(
                    _make_text_page(
                        title=format_long_date(cdate),
                        subtitle=f"{subj} — {subj_name}" if subj else "",
                    )
                )
                last_group = (cdate, subj)

            try:
                with Image.open(img_path) as raw:
                    rgb = ImageOps.exif_transpose(raw).convert("RGB")
                    rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                    pages.append(rgb)
            except Exception as exc:
                print(f"Warning: skipping unreadable image ({img_path.name}): {exc}")

        if not pages:
            raise ValueError("None of the selected photos could be decoded into the PDF.")

        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = output_pdf.with_suffix(".pdf.tmp")
        pages[0].save(
            tmp_path,
            format="PDF",
            resolution=150.0,
            save_all=True,
            append_images=pages[1:],
            quality=jpeg_quality,
        )
        os.replace(tmp_path, output_pdf)
        return len(pages)
    finally:
        for p in pages:
            p.close()
