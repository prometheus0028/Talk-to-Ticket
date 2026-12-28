"""Optional OCR adapter for scanned image-only PDFs using pypdfium2 + Tesseract CLI/pytesseract.

Gracefully degrades with an explicit warning when no Tesseract binary is installed on the host.
"""

from __future__ import annotations

import shutil
import subprocess  # noqa: S404
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium


@dataclass(frozen=True)
class OcrResult:
    page_texts: list[str]
    engine: str
    warnings: list[str] = field(default_factory=list)


def is_tesseract_available() -> bool:
    """Return True if pytesseract or the tesseract CLI executable is usable on this host."""
    if shutil.which("tesseract"):
        return True
    try:
        import pytesseract

        _ = pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def _ocr_image_file(image_path: Path, tesseract_bin: str | None) -> str:
    if tesseract_bin:
        proc = subprocess.run(  # noqa: S603
            [tesseract_bin, str(image_path), "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Tesseract failed with exit code {proc.returncode}")
        return proc.stdout
    import pytesseract
    from PIL import Image

    with Image.open(image_path) as img:
        return str(pytesseract.image_to_string(img))


def extract_text_from_scanned_pdf(
    pdf_bytes: bytes,
    *,
    max_pages: int = 50,
    scale: float = 2.0,
) -> OcrResult:
    """Render each PDF page via pypdfium2 and run local Tesseract OCR safely."""
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin:
        try:
            import pytesseract

            _ = pytesseract.get_tesseract_version()
        except Exception:
            return OcrResult(
                page_texts=[],
                engine="none",
                warnings=["OCR_ENGINE_UNAVAILABLE"],
            )

    page_texts: list[str] = []
    warnings: list[str] = []
    pdf_doc: Any = pdfium.PdfDocument(pdf_bytes)
    try:
        total_pages = min(len(pdf_doc), max_pages)
        if len(pdf_doc) > max_pages:
            warnings.append("OCR_PAGE_LIMIT_REACHED")
        with tempfile.TemporaryDirectory(prefix="ttt_ocr_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx in range(total_pages):
                page = pdf_doc[idx]
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil()
                img_path = tmp_root / f"page_{idx + 1}.png"
                pil_img.save(img_path, format="PNG")
                try:
                    text = _ocr_image_file(img_path, tesseract_bin)
                    page_texts.append(text)
                except Exception:
                    warnings.append(f"OCR_PAGE_FAILED_{idx + 1}")
                    page_texts.append("")
                finally:
                    pil_img.close()
    finally:
        pdf_doc.close()

    return OcrResult(
        page_texts=page_texts,
        engine="tesseract",
        warnings=warnings,
    )
