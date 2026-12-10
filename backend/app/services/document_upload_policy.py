"""What ``POST /documents/upload`` accepts: a size cap and a file-extension allow-list.

The route is the one general-purpose door into the controlled-document library (the Documents
page, a new revision from the document detail panel, the part-create drawing, the work-order and
purchase-order attachments, the manual laser-nest PDF and the Hank chat attachment all reach it).
Until PR 3a it did ``await file.read()`` with no bound and took any file type. Both rules live
here, as data, so the route stays thin and a test can read the exact policy.

Scope: ONLY ``POST /documents/upload``. Other paths that store bytes through the shared
``document_revision_service`` helpers (the laser-nest replace verbs, Hank intake, PO upload, the
kiosk evidence path) keep their own caps and their own content rules; this module does not
reach them.

The size cap is ``settings.DOCUMENT_UPLOAD_MAX_BYTES`` (default 50 MiB, owner decision
2026-12-10), enforced through :mod:`app.core.upload_limits` so an oversized upload is refused
413 before its spool is pulled into memory.

The extension rule is judged on the file NAME's last suffix, case-insensitively: ``a.tar.gz`` is
``.gz``, ``drawing.PDF`` is ``.pdf``, and a name with no suffix (``README``, ``.bashrc``) is
refused. It is a coarse guard against uploading something that is not an engineering, quality or
office record (an executable, a script); it does not sniff content, and the stored MIME type is
still resolved separately by ``resolve_upload_mime_type``.
"""

from typing import Optional

from fastapi import HTTPException, status

from app.core.upload_limits import format_byte_limit

# Every extension the document library accepts, lower-case with the leading dot. Kept broad on
# purpose: the library holds drawings, CAD and CAM sources, certificates, photos, spreadsheets,
# office documents and archived mail, and refusing a format the shop already files would break
# a working flow.
DOCUMENT_UPLOAD_EXTENSIONS = frozenset(
    {
        # Drawings and documents
        ".pdf",
        # CAD
        ".dxf",
        ".dwg",
        ".step",
        ".stp",
        ".igs",
        ".iges",
        ".x_t",
        ".x_b",
        ".sat",
        ".stl",
        ".sldprt",
        ".sldasm",
        ".slddrw",
        ".ipt",
        ".iam",
        ".idw",
        ".prt",
        ".asm",
        # CNC / CAM programs
        ".nc",
        ".tap",
        # Images
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
        ".heic",
        ".webp",
        # Spreadsheets
        ".xlsx",
        ".xls",
        ".xlsm",
        ".csv",
        # Office documents and text
        ".docx",
        ".doc",
        # Macro-enabled Word: in use in production (2026-12-10 read-only check).
        ".docm",
        ".pptx",
        ".txt",
        ".rtf",
        # Mail
        ".msg",
        ".eml",
        # Archives
        ".zip",
        ".7z",
        # Structured data
        ".xml",
        ".json",
    }
)

UNSUPPORTED_DOCUMENT_TYPE_DETAIL = (
    "This file type can't be uploaded to the document library. Upload a drawing, CAD or CAM file, "
    "image, spreadsheet, office document, mail message or archive."
)


def document_file_extension(file_name: Optional[str]) -> Optional[str]:
    """The file name's last suffix, lower-cased with its dot (``.pdf``), or ``None`` when it has none.

    A leading-dot name with no other dot (``.bashrc``) has no suffix, as with ``pathlib``. Only the
    final path component counts, whichever separator the client used.
    """
    if not file_name:
        return None
    base = file_name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    stem, dot, suffix = base.rpartition(".")
    if not dot or not stem or not suffix:
        return None
    return "." + suffix.lower()


def is_allowed_document_file_name(file_name: Optional[str]) -> bool:
    extension = document_file_extension(file_name)
    return extension is not None and extension in DOCUMENT_UPLOAD_EXTENSIONS


def ensure_allowed_document_file_name(file_name: Optional[str]) -> None:
    """Refuse 415 when the file name's extension is not on :data:`DOCUMENT_UPLOAD_EXTENSIONS`."""
    if not is_allowed_document_file_name(file_name):
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=UNSUPPORTED_DOCUMENT_TYPE_DETAIL)


def document_too_large_detail(max_bytes: int) -> str:
    """The 413 ``detail``: ``File too large. Documents can be at most 50 MB.``"""
    return f"File too large. Documents can be at most {format_byte_limit(max_bytes)}."
