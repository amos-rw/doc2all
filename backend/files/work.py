"""Does a job: copies the file into a throwaway folder, runs the program, keeps the result, writes the report."""
import io
import logging
import tempfile
import threading
import zipfile
from pathlib import Path, PurePath

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from pypdf import PdfReader

from core import audit, tools

from . import neutralize, storage
from .models import Finding, Job, Report, StoredFile

log = logging.getLogger(__name__)


def start(job):
    if settings.JOBS_INLINE:
        run(job.id)
    else:
        # In the server process for now. The design puts a separate sandbox runner here.
        threading.Thread(target=_in_thread, args=(job.id,), daemon=True).start()


def _in_thread(job_id):
    try:
        run(job_id)
    finally:
        connection.close()


def _stage(job_id, stage):
    changes = {"started_at": timezone.now()} if stage == 1 else {}
    Job.objects.filter(pk=job_id).update(status=Job.RUNNING, stage=stage, **changes)


def run(job_id):
    try:
        job = Job.objects.select_related("file").get(pk=job_id)
        source = job.file
        _stage(job_id, 1)
        with tempfile.TemporaryDirectory(prefix="doc2all-job-", dir=settings.CONVERTER_WORKDIR or None, ignore_cleanup_errors=True) as folder:
            _pipeline(job, source, Path(folder))
    except (Job.DoesNotExist, StoredFile.DoesNotExist):
        return  # removed from History while we were working
    except tools.PdfRefused as refusal:
        reason = getattr(refusal, "reason", "could_not_convert")
        _finish(job_id, Job.FAILED, "failed", {reason: 1}, error="convert_failed" if reason == "could_not_convert" else reason)
    except (tools.ToolError, neutralize.Unreadable):
        _finish(job_id, Job.FAILED, "failed", {_could_not(job_id): 1}, error="convert_failed")
    except Exception:  # anything unexpected still ends the job; the log keeps the details, the user does not see them
        log.exception("Job %s failed", job_id)
        _finish(job_id, Job.FAILED, "failed", {_could_not(job_id): 1}, error="internal")


def _could_not(job_id):
    actions = Job.objects.filter(pk=job_id).values_list("actions", flat=True).first() or []
    for action, line in (("scan", "could_not_scan"), ("clean", "could_not_clean"), ("blackout", "could_not_blackout")):
        if action in actions:
            return line
    return "could_not_convert"


CLEAN_GROUPS = ("active", "attached", "author", "history", "comments", "hidden", "previews")
GROUP_OF = {"macro": "active", "outside_link": "active", "outside_field": "active", "unused": "active", "attached": "attached", "author": "author",
            "history": "history", "comments": "comments", "hidden_text": "hidden", "hidden_slides": "hidden", "notes": "hidden",
            "previews": "previews", "trailing": "active", "photo_details": "author", "script": "active", "versions": "active"}


def clean_findings(result, keep):
    """Report lines and outcome from the cleaning program's counts (before, after, blocked). A program counts only
    what its kind of file can hold, so a missing count is 0."""
    before, after, blocked = result["before"], result["after"], result["blocked"]
    found = {}
    for part in ("macro", "script", "outside_link", "outside_field"):
        if before.get(part) or blocked.get(part):
            found[part] = max(before.get(part, 0), blocked.get(part, 0))
    if not found:
        found["no_active"] = 1
    for part in ("unused", "trailing", "versions"):
        if before.get(part):
            found[part] = before[part]
    for part, group in GROUP_OF.items():
        if group != "active" and before.get(part):
            found[f"{'kept' if group in keep else 'removed'}_{part}"] = before[part]
    left = [part for part, group in GROUP_OF.items() if after.get(part) and (group == "active" or group not in keep)]
    if left:
        found["rescan_problem"] = 1
        return found, "alert"
    found["rescan_clean"] = 1
    if before.get("hidden_layers"):  # a PDF's hidden layers cannot be taken out: never "All clear"
        found["hidden_layers"] = before["hidden_layers"]
        return found, "kept"
    return found, "kept" if "attached" in keep and before.get("attached") else "clear"


def blackout_findings(counts):
    """Report lines from the black out program's counts."""
    found = {"blacked": counts["blacked"]} if counts["chosen"] else {"nothing_chosen": 1}
    if counts["found"] > counts["chosen"]:
        found["left_as_is"] = counts["found"] - counts["chosen"]
    if counts["pictures"] and counts["chosen"]:
        found["pages_as_pictures"] = counts["pictures"]
    found["blackout_problem" if counts["left"] else "searched_again"] = 1
    return found


def _pipeline(job, source, folder):
    """The chosen steps, in this order, each working on what the step before made: clean, then convert."""
    kind = source.kind
    working = folder / f"original.{kind}"
    storage.copy_to(source, working)
    if "scan" in job.actions:  # always on its own
        _scan(job, working, folder)
        return
    found, outcome = {}, "converted"
    if "clean" in job.actions:
        cleaned = folder / f"clean.{kind}"
        remove = set(CLEAN_GROUPS) - {"active"} - set(job.keep)
        found, outcome = clean_findings(tools.clean_file(working, kind, folder, target=cleaned, remove=remove), job.keep)
        _stage(job.id, 2)
        if outcome == "alert":  # something could not be removed: nothing is given back
            _finish(job.id, Job.FAILED, "alert", found, error="not_clean")
            return
        working = cleaned
    if "blackout" in job.actions:
        blacked = folder / f"blacked.{kind}"
        counts = tools.blackout(working, kind, folder, target=blacked, chosen=[int(b[1:]) - 1 for b in job.blackout],
                                numbered_in=folder / f"original.{kind}")
        lines = blackout_findings(counts)
        found = {**found, **lines}
        if "blackout_problem" in lines:  # a chosen detail is still in the file: nothing is given back
            _finish(job.id, Job.FAILED, "alert", found, error="not_blacked_out")
            return
        if "clean" not in job.actions:
            outcome = "blacked"
        working = blacked
    if "convert" not in job.actions:
        _stage(job.id, 3)
        _keep(job.id, working.read_bytes(), kind, found, outcome, suffix="-clean" if "clean" in job.actions else "-blacked-out")
        return
    if kind == "pdf":
        _pdf_to_images(job.id, working, folder, found, outcome)
        return
    copy = folder / f"input.{kind}"
    removed = neutralize.safe_copy(working, copy, kind)
    _stage(job.id, 2)
    pdf = tools.office_convert(copy, "pdf", folder)
    _stage(job.id, 3)
    content = pdf.read_bytes()
    if not content.startswith(b"%PDF"):
        raise tools.ToolError("No PDF was made.")
    if len(PdfReader(io.BytesIO(content)).pages) > settings.MAX_PAGES:
        _finish(job.id, Job.FAILED, "failed", {"too_long": 1}, error="too_long")
        return
    if "clean" in job.actions:
        _keep(job.id, content, "pdf", {**found, "converted": 1}, outcome)
    else:
        _keep(job.id, content, "pdf", {**found, "converted": 1, **{k: n for k, n in removed.items() if n}, "not_checked": 1}, outcome)


def _scan(job, working, folder):
    """Reads the text on our server. A picture is cleaned first, so the reader gets only the blocks that draw it, and
    its size is checked before anything draws it. A PDF's pages are drawn by the separate program first."""
    kind = working.suffix.lstrip(".")
    found = {}
    if kind in ("png", "jpg"):
        picture = folder / f"read.{kind}"
        counts = tools.clean_file(working, kind, folder, target=picture, remove={"author"})
        if counts["after"].get("pixels", 0) > settings.MAX_SCAN_PIXELS:
            _finish(job.id, Job.FAILED, "failed", {"too_big_picture": 1}, error="too_big")
            return
        pictures, found["only_picture_read"] = [picture], 1
    else:
        if tools.pdf_pages(working, folder) > settings.MAX_SCAN_PAGES:
            _finish(job.id, Job.FAILED, "failed", {"too_long_scan": 1}, error="too_long")
            return
        tools.pdf_pages(working, folder, render=True, dpi=settings.SCAN_DPI, timeout=settings.CONVERTER_TIMEOUT * 2)
        pictures = sorted((folder / "pages").glob("page-*.png"))
    _stage(job.id, 2)
    texts = [tools.read_text(picture, folder).strip() for picture in pictures]
    _stage(job.id, 3)
    text = texts[0] if len(texts) == 1 else "\n\n".join(f"--- Page {i} ---\n{t}" for i, t in enumerate(texts, 1))
    found.update({"text_read": len(pictures)} if text.strip() else {"no_text": 1})
    _keep(job.id, (text + "\n").encode("utf-8"), "txt", found, "read", suffix="-text")


PNG = b"\x89PNG\r\n\x1a\n"


def _pdf_to_images(job_id, copy, folder, found, outcome):
    """The pages are drawn by a separate limited program; we only pack the pictures it made into one .zip."""
    _stage(job_id, 2)
    pages = tools.pdf_pages(copy, folder, render=True, timeout=settings.CONVERTER_TIMEOUT * 3)
    _stage(job_id, 3)
    pictures = sorted((folder / "pages").glob("page-*.png"))
    if len(pictures) != pages or any(p.read_bytes()[:8] != PNG for p in pictures):
        raise tools.ToolError("The pages could not be drawn.")
    packed = folder / "pages.zip"  # on disk, not in the server's memory
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_STORED) as box:  # PNG is already compressed
        for picture in pictures:
            box.write(picture, picture.name)
    with open(packed, "rb") as content:
        _keep(job_id, iter(lambda: content.read(1024 * 1024), b""), "zip", {**found, "pages_drawn": pages, "only_visible": 1}, outcome, suffix="-pages")


def _keep(job_id, content, kind, found, outcome, suffix=""):
    """`content` is the result's bytes, or chunks of them."""
    with transaction.atomic():
        job = Job.objects.select_related("file").get(pk=job_id)
        if job.file.gone:  # deleted while we were working: keep nothing
            _finish(job_id, Job.FAILED, "failed", {"deleted_meanwhile": 1}, error="deleted")
            return
        name = f"{PurePath(job.file.shown_name).stem[:100]}{suffix}.{kind}"
        storage.save([content] if isinstance(content, bytes) else content, shown_name=name, kind=kind, owner_id=job.owner_id, job=job, delete_after=job.file.delete_after)
        _finish(job_id, Job.DONE, outcome, found)


def _finish(job_id, status, result, found, error=""):
    """Ends a job: `found` is {kind of finding: how many}."""
    if not Job.objects.filter(pk=job_id).update(status=status, stage=4, finished_at=timezone.now(), error_code=error):
        return
    report, _ = Report.objects.get_or_create(job_id=job_id, defaults={"result": result})
    Finding.objects.bulk_create(Finding(report=report, kind=kind, how_many=n) for kind, n in found.items())
    target, actions, owner_id = Job.objects.values_list("file_id", "actions", "owner_id").get(pk=job_id)
    for action in actions:  # one line for each thing done, as the design lists them
        audit.record(f"{action.capitalize()} file", "OK" if status == Job.DONE else "Failed", target, actor=owner_id or "")
    if status == Job.DONE and owner_id:
        from accounts import notices  # late: accounts needs the files models first
        notices.file_ready(owner_id, StoredFile.objects.get(pk=target))
