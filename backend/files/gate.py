"""The one door for files. The server decides the type from the name and the first bytes, never the browser.

Adapted from the upload checks of Cohortly. Word and PowerPoint files are also looked into (inspect_office), and a
PDF is opened by a separate limited program (core/tools.py, render_pdf.py) before it is accepted.
"""
import tempfile
from pathlib import Path, PurePath

from django.conf import settings

from core import tools

from . import inspect_office

FIRST_BYTES = {
    "pdf": b"%PDF",
    "docx": b"PK\x03\x04",
    "pptx": b"PK\x03\x04",
    "png": b"\x89PNG",
    "jpg": b"\xff\xd8\xff",
}
# What can be done today, and what is still being built, for each kind of file.
READY = {"docx": ["convert", "clean", "blackout"], "pptx": ["convert", "clean", "blackout"], "pdf": ["convert", "clean", "scan", "blackout"],
         "png": ["clean", "scan"], "jpg": ["clean", "scan"]}
SOON = {
    "docx": [], "pptx": [], "pdf": [],
    "png": [], "jpg": [],
}


class Refused(Exception):
    """Why a file was not accepted, in words that are safe to show."""


def clean_name(name):
    """A name fit to show and to save: no folders, no control characters, no characters a file system refuses, not
    too long."""
    name = PurePath(str(name).replace("\\", "/")).name
    name = "".join(c for c in name if c.isprintable()).strip()
    # Characters no file system accepts, and that markup or a header could misread, become "_" (paper finding 1)
    name = "".join("_" if c in '<>:"|?*' else c for c in name).strip(" .") or "file"
    if len(name) <= 120:
        return name
    suffix = PurePath(name).suffix[:10]
    return name[: 120 - len(suffix)] + suffix


def check(upload):
    """Returns (shown name, kind), or raises Refused."""
    name = clean_name(upload.name)
    kind = PurePath(name).suffix.lower().lstrip(".")
    kind = "jpg" if kind == "jpeg" else kind
    if kind not in FIRST_BYTES:
        raise Refused("Only PDF, Word, PowerPoint, PNG and JPG files are accepted.")
    if upload.size > settings.MAX_UPLOAD_BYTES:
        raise Refused("The file is larger than 20 MB.")
    upload.seek(0)
    start = upload.read(8)
    upload.seek(0)
    if start.startswith(b"MZ"):
        raise Refused(f"Its name says {name}, but it is a program.")
    if not start.startswith(FIRST_BYTES[kind]):
        raise Refused(f"Its name says {name}, but the content is something else.")
    if kind in inspect_office.MAIN_PART:
        try:
            inspect_office.check(upload, kind, name)
        except inspect_office.Refused as refusal:
            raise Refused(str(refusal)) from None
    if kind == "pdf":
        _look_inside_pdf(upload)
    return name, kind


def _look_inside_pdf(upload):
    """Locked, damaged, empty or over 100 pages is refused. A separate limited program opens it, never the server."""
    with tempfile.TemporaryDirectory(prefix="doc2all-gate-", dir=settings.CONVERTER_WORKDIR or None, ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / "input.pdf"
        with open(copy, "wb") as target:
            for chunk in upload.chunks():
                target.write(chunk)
        upload.seek(0)
        try:
            tools.pdf_pages(copy, folder, timeout=20)
        except tools.ToolError as refusal:
            raise Refused(str(refusal)) from None
