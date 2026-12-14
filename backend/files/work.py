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
    return "could_not_clean" if "clean" in actions else "could_not_convert"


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


def _pipeline(job, source, folder):
    """The chosen steps, in this order, each working on what the step before made: clean, then convert."""
    kind = source.kind
    working = folder / f"original.{kind}"
    storage.copy_to(source, working)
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
    if "convert" not in job.actions:
        _stage(job.id, 3)
        _keep(job.id, working.read_bytes(), kind, found, outcome, suffix="-clean")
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
        _keep(job.id, content, "pdf", {"converted": 1, **{k: n for k, n in removed.items() if n}, "not_checked": 1}, outcome)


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
        storage.save([content] if isinstance(content, bytes) else content, shown_name=name, kind=kind, job=job, delete_after=job.file.delete_after)
        _finish(job_id, Job.DONE, outcome, found)


def _finish(job_id, status, result, found, error=""):
    """Ends a job: `found` is {kind of finding: how many}."""
    if not Job.objects.filter(pk=job_id).update(status=status, stage=4, finished_at=timezone.now(), error_code=error):
        return
    report, _ = Report.objects.get_or_create(job_id=job_id, defaults={"result": result})
    Finding.objects.bulk_create(Finding(report=report, kind=kind, how_many=n) for kind, n in found.items())
    target, actions = Job.objects.values_list("file_id", "actions").get(pk=job_id)
    for action in actions:  # one line for each thing done, as the design lists them
        audit.record(f"{action.capitalize()} file", "OK" if status == Job.DONE else "Failed", target)
