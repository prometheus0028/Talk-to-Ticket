"""Strict upload security validator: extension, MIME, magic bytes, ZIP bombs, macros, encryption."""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePath

import filetype
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.core.config import Settings

_UNSAFE_FILENAME_CHARS_RE = re.compile(r'[\x00-\x1f\x7f"\';<>|:*?]')

ALLOWED_DOC_EXTENSIONS = frozenset({".docx", ".pdf", ".txt", ".md", ".vtt", ".srt"})
REJECTED_MACRO_EXTENSIONS = frozenset({".docm", ".dotm", ".xlsm", ".pptm", ".exe", ".js", ".bat", ".sh", ".ps1"})
ALLOWED_AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".ogg", ".webm", ".m4a", ".mp4", ".flac"})

_MAX_ZIP_ENTRIES = 1000
_MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB
_MAX_ZIP_RATIO = 100.0


class UploadValidationError(ValueError):
    """Typed, user-actionable upload rejection."""

    def __init__(self, code: str, message: str, next_action: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.next_action = next_action


@dataclass(frozen=True)
class ValidatedUpload:
    sanitized_filename: str
    extension: str
    detected_mime: str
    size_bytes: int
    file_kind: str  # mom | transcript | audio


def _sanitize_filename(filename: str) -> str:
    raw_name = PurePath(filename.replace("\\", "/")).name.strip()
    raw_name = _UNSAFE_FILENAME_CHARS_RE.sub("_", raw_name).strip(" .")
    if not raw_name or raw_name in (".", ".."):
        raise UploadValidationError("INVALID_FILENAME", "Uploaded filename is invalid.")
    return raw_name[:240]


def _validate_docx_archive(data: bytes) -> None:
    if not data.startswith(b"PK\x03\x04"):
        raise UploadValidationError(
            "MIME_MISMATCH",
            "File has a .docx extension but is not a valid OOXML ZIP archive.",
            "Upload a genuine .docx Word document.",
        )
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise UploadValidationError(
            "CORRUPT_DOCX",
            "The uploaded .docx file is corrupt or unreadable.",
            "Re-export the document as .docx or .txt and try again.",
        ) from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            raise UploadValidationError(
                "ARCHIVE_TOO_COMPLEX",
                "The .docx archive contains too many entries and was rejected for safety.",
            )
        total_uncompressed = 0
        names: set[str] = set()
        for info in infos:
            name = info.filename
            if name.startswith("/") or name.startswith("\\") or ".." in PurePath(name).parts:
                raise UploadValidationError(
                    "PATH_TRAVERSAL_ARCHIVE",
                    "The uploaded archive contains unsafe paths and was rejected.",
                )
            if info.flag_bits & 0x1:
                raise UploadValidationError(
                    "ENCRYPTED_DOCX",
                    "Password-protected or encrypted .docx files are not supported.",
                    "Remove password protection before uploading.",
                )
            lower = name.lower()
            if "vbaproject.bin" in lower or lower.endswith(".bin") and "macros" in lower:
                raise UploadValidationError(
                    "MACRO_DOCUMENT_REJECTED",
                    "Documents containing macros are rejected for security.",
                    "Save as a standard macro-free .docx or .pdf.",
                )
            total_uncompressed += info.file_size
            if info.compress_size > 0 and (info.file_size / info.compress_size) > _MAX_ZIP_RATIO:
                raise UploadValidationError(
                    "DECOMPRESSION_BOMB",
                    "The uploaded archive failed compression-ratio safety checks.",
                )
            if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                raise UploadValidationError(
                    "DECOMPRESSION_BOMB",
                    "The uploaded archive expands beyond the allowed safety limit.",
                )
            names.add(name)

        if "[Content_Types].xml" not in names or "word/document.xml" not in names:
            raise UploadValidationError(
                "INVALID_DOCX_STRUCTURE",
                "The uploaded archive does not contain required Word document structure.",
                "Upload a valid .docx file.",
            )


def _validate_pdf_bytes(data: bytes, max_pages: int) -> None:
    if not data.startswith(b"%PDF-"):
        raise UploadValidationError(
            "MIME_MISMATCH",
            "File has a .pdf extension but does not contain a valid PDF header.",
            "Upload a genuine PDF document.",
        )
    try:
        reader = PdfReader(io.BytesIO(data))
    except PdfReadError as exc:
        raise UploadValidationError(
            "CORRUPT_PDF",
            "The uploaded PDF is corrupt or cannot be parsed.",
            "Re-export the PDF or upload a .txt/.docx copy.",
        ) from exc
    if reader.is_encrypted:
        raise UploadValidationError(
            "ENCRYPTED_PDF",
            "Password-protected or encrypted PDFs cannot be processed.",
            "Remove PDF encryption before uploading.",
        )
    page_count = len(reader.pages)
    if page_count == 0:
        raise UploadValidationError("EMPTY_FILE", "The uploaded PDF contains no pages.")
    if page_count > max_pages:
        raise UploadValidationError(
            "PDF_TOO_LONG",
            f"PDF has {page_count} pages, exceeding the limit of {max_pages}.",
            "Split the document into smaller files before uploading.",
        )


def _validate_text_bytes(data: bytes) -> None:
    if b"\x00" in data[:4096]:
        raise UploadValidationError(
            "MIME_MISMATCH",
            "Uploaded text file appears to contain binary data.",
            "Upload a plain UTF-8 text, Markdown, VTT, or SRT file.",
        )
    # Reject spoofed PDF/ZIP renamed to .txt
    if data.startswith(b"%PDF-") or data.startswith(b"PK\x03\x04"):
        raise UploadValidationError(
            "MIME_MISMATCH",
            "File content does not match its text extension.",
            "Use the correct file extension (.pdf or .docx).",
        )


def _validate_audio_bytes(data: bytes, extension: str) -> str:
    kind = filetype.guess(data)
    if kind is not None and kind.mime.startswith(("audio/", "video/webm", "video/mp4")):
        return str(kind.mime)
    # Fallback magic-byte checks for common browser MediaRecorder containers.
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "audio/wav"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm"
    if data.startswith(b"OggS"):
        return "audio/ogg"
    if data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if data.startswith(b"fLaC"):
        return "audio/flac"
    if extension in (".m4a", ".mp4") and len(data) >= 12 and data[4:8] == b"ftyp":
        return "audio/mp4"
    raise UploadValidationError(
        "INVALID_AUDIO_CONTENT",
        "Uploaded file content does not match a supported audio format.",
        "Upload WAV, MP3, OGG, WebM, M4A, or FLAC audio.",
    )


def validate_upload(
    *,
    filename: str,
    content_type: str | None,
    data: bytes,
    file_kind: str,
    settings: Settings,
) -> ValidatedUpload:
    """Validate uploaded bytes rigorously before saving or parsing."""
    safe_name = _sanitize_filename(filename)
    ext = PurePath(safe_name).suffix.lower()
    if ext in REJECTED_MACRO_EXTENSIONS:
        raise UploadValidationError(
            "MACRO_OR_EXECUTABLE_REJECTED",
            f"File type {ext} is rejected for security.",
            "Upload a macro-free .docx, text-based .pdf, .txt, .vtt, or .srt file.",
        )
    if not data:
        raise UploadValidationError("EMPTY_FILE", "Uploaded file is empty.")
    if len(data) > settings.max_upload_bytes:
        raise UploadValidationError(
            "FILE_TOO_LARGE",
            f"File exceeds the maximum allowed size of {settings.max_upload_mb} MB.",
            "Compress or split the file before uploading.",
        )

    if file_kind == "audio":
        if ext not in ALLOWED_AUDIO_EXTENSIONS:
            raise UploadValidationError(
                "UNSUPPORTED_AUDIO_FORMAT",
                f"Audio format {ext or '(none)'} is not supported.",
                f"Supported formats: {', '.join(sorted(ALLOWED_AUDIO_EXTENSIONS))}.",
            )
        detected_mime = _validate_audio_bytes(data, ext)
        return ValidatedUpload(
            sanitized_filename=safe_name,
            extension=ext,
            detected_mime=detected_mime,
            size_bytes=len(data),
            file_kind="audio",
        )

    if ext not in ALLOWED_DOC_EXTENSIONS:
        raise UploadValidationError(
            "UNSUPPORTED_FILE_TYPE",
            f"File format {ext or '(none)'} is not supported.",
            f"Supported formats: {', '.join(sorted(ALLOWED_DOC_EXTENSIONS))}.",
        )

    if ext == ".docx":
        _validate_docx_archive(data)
        detected_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif ext == ".pdf":
        _validate_pdf_bytes(data, max_pages=settings.max_pdf_pages)
        detected_mime = "application/pdf"
    else:
        _validate_text_bytes(data)
        detected_mime = content_type if content_type and content_type.startswith("text/") else "text/plain"

    return ValidatedUpload(
        sanitized_filename=safe_name,
        extension=ext,
        detected_mime=detected_mime,
        size_bytes=len(data),
        file_kind="mom" if file_kind == "mom" else "transcript",
    )
