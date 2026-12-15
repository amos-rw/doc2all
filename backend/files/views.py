"""The calls for files and work (docs/design/server-interfaces.md). Answers look like docs/design/api-examples.md.

Every call needs a signed-in user (settings), and every file and job is looked up only among the user's own: another
person's item is "not found", exactly like one that does not exist (SR-04).
"""
import re
import tempfile
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from core import audit, limits, tools
from core.errors import Problem

from . import gate, storage, work
from .models import Job, StoredFile

OFFICE_TYPE = "application/vnd.openxmlformats-officedocument"
TYPES = {"pdf": "application/pdf", "zip": "application/zip", "docx": f"{OFFICE_TYPE}.wordprocessingml.document",
         "pptx": f"{OFFICE_TYPE}.presentationml.presentation", "png": "image/png", "jpg": "image/jpeg",
         "txt": "text/plain; charset=utf-8"}
DID = {"convert": "Convert", "clean": "Clean", "scan": "Scan to text", "blackout": "Black out"}
DOING = {"clean": "Cleaning hidden data", "convert": "Converting", "scan": "Reading the text", "blackout": "Blacking out"}
STEPS = ["I checked what the file really is", "I opened a copy to work on", None, "Checking the result"]  # None: what this job does
# kind -> (all is well, title, detail, tag), for each thing the cleaning counts
_CLEANED = {
    "attached": ("Attached files and objects", "They could hold anything.", False),
    "author": ("Names and other stored details", "Who made or changed the file, and details stored with it.", True),
    "history": ("Tracked changes", "The text now reads as the changes made it.", True),
    "comments": ("Comments", "With the names of who wrote them.", True),
    "hidden_text": ("Hidden text", "Text that was in the file but not shown.", True),
    "hidden_slides": ("Hidden slides", "Slides that were in the file but not shown.", True),
    "notes": ("Speaker notes", "Notes under the slides.", True),
    "previews": ("Preview pictures", "A small picture of the first page.", True),
    "photo_details": ("Camera, date, place and notes", "Details the camera or a program stored in the picture.", True),
}
# kind -> (all is well, title, detail, tag)
FINDINGS = {
    "converted": (True, "Converted to PDF", "Made from a copy of your file.", "Done"),
    "pages_drawn": (True, "Pages saved as images: {n}", "Made from a copy of your file. One PNG picture per page, in a .zip file.", "Done"),
    "only_visible": (True, "Only what shows on the page was kept", "Scripts, attachments, forms and hidden details in the PDF are not in the pictures.", "Left out"),
    "macro": (True, "Macros left out: {n}", "Programs inside the file were never opened.", "Removed"),
    "outside_link": (True, "Outside links blocked: {n}", "The file asked for something from outside. Nothing was fetched.", "Blocked"),
    "outside_field": (True, "Fetching fields blocked: {n}", "The file tried to pull in other text or pictures. It could not.", "Blocked"),
    "not_checked": (False, "Other hidden content not checked yet", "Names, comments and hidden text can still be in the PDF.", "Not checked"),
    "too_long": (False, "This document is longer than 100 pages", "Nothing was made from it.", "Refused"),
    "too_large": (False, "The pictures of this document would be too large", "Nothing was made from it.", "Refused"),
    "could_not_convert": (False, "This file could not be converted", "It may be damaged or protected by a password.", "Failed"),
    "deleted_meanwhile": (False, "The file was deleted", "Nothing was made from it.", "Stopped"),
    "unused": (True, "Unknown or unused parts removed: {n}", "Parts the file does not need. They never show, but they could carry data.", "Removed"),
    "text_read": (True, "Pages read on our server: {n}", "The file never left Doc2All.", "Done"),
    "only_picture_read": (True, "Only the picture was read", "Camera details and hidden data were left out of the copy that was read.", "Left out"),
    "no_text": (True, "No text was found", "The file may hold no text, or be too blurred to read.", "Checked"),
    "too_big_picture": (False, "This picture is too large to read", "Nothing was made from it.", "Refused"),
    "too_long_scan": (False, "This document is longer than 20 pages", "Scan up to 20 pages at a time. Nothing was made from it.", "Refused"),
    "could_not_scan": (False, "The text could not be read", "The file may be damaged.", "Failed"),
    "blacked": (True, "Details blacked out: {n}", "They are removed from the file, not just covered.", "Removed"),
    "nothing_chosen": (True, "Nothing was blacked out", "You chose to keep every detail I found.", "Kept"),
    "left_as_is": (True, "Details you kept: {n}", "They are still in the file, as you chose.", "Kept"),
    "pages_as_pictures": (True, "Pages turned into pictures: {n}", "The PDF holds only the pictures, so no text is left under the black.", "Done"),
    "searched_again": (True, "Searched again", "None of the blacked-out details is left anywhere in the file.", "Clean"),
    "blackout_problem": (False, "Searched again: a detail is still there", "I give nothing back. Try Clean as well, which removes attached files.", "Found"),
    "could_not_blackout": (False, "The details could not be blacked out", "The file may be damaged.", "Failed"),
    "script": (True, "Scripts and automatic actions removed: {n}", "They could run when the file is opened.", "Removed"),
    "versions": (True, "Earlier versions removed: {n}", "Old content kept at the end of the file, which some readers can bring back.", "Removed"),
    "hidden_layers": (False, "Hidden layers found: {n}", "I cannot take them out of a PDF. Convert to images keeps only what shows.", "Kept"),
    "trailing": (True, "Data hidden after the picture removed", "A picture can carry a whole other file after its end.", "Removed"),
    "no_active": (True, "Nothing that runs by itself was found", "No macros, controls or outside links.", "Checked"),
    "rescan_clean": (True, "Scanned again", "Nothing hidden that can run is left.", "Clean"),
    "rescan_problem": (False, "Scanned again: something is still there", "I could not take it out safely. Do not share this file.", "Found"),
    "could_not_clean": (False, "This file could not be cleaned", "It may be damaged.", "Failed"),
    **{f"removed_{kind}": (True, f"{title} removed: {{n}}", detail, "Removed") for kind, (title, detail, _ok) in _CLEANED.items()},
    **{f"kept_{kind}": (ok, f"{title} kept: {{n}}", "You chose to keep this." if ok else "You chose to keep them. I cannot promise they are safe.", "Kept")
       for kind, (title, _detail, ok) in _CLEANED.items()},
}


def _many(n, one, more=None):
    return f"{n} {one if n == 1 else more or one + 's'}"


def _groups(kind, found):
    """What the check screen lists: counts only, never values (SR-19). "active" is always listed."""
    if kind in ("png", "jpg"):
        hidden = ", ".join(a for a in (_many(found["unused"], "unknown block"), "data after the end of the picture" if found["trailing"] else "0 ")
                           if not a.startswith("0 ")) or "None found"
        details = _many(found["photo_details"], "block of details", "blocks of details") + (", with a location" if found["location"] else "")
        groups = [("active", "always", "Hidden data that does not belong", hidden, True, True),
                  ("author", "choice", "Camera, date, place and notes", details, True, found["photo_details"])]
        return [{"key": key, "rule": rule, "title": title, "detail": detail, "remove": remove} for key, rule, title, detail, remove, count in groups if count]
    if kind == "pdf":
        active = [_many(found["script"], "script or automatic action", "scripts or automatic actions"),
                  _many(found["outside_link"], "outside action"), _many(found["versions"], "earlier version")]
        active = ", ".join(a for a in active if not a.startswith("0 ")) or "None found"
        groups = [
            ("active", "always", "Runs by itself or reaches outside", active, True, True),
            ("attached", "keepable", "Attached files", f"{_many(found['attached'], 'file')}. If you keep them, I cannot say All clear.", True, found["attached"]),
            ("author", "choice", "Who made the file", _many(found["author"], "name or stored detail", "names or stored details"), True, found["author"]),
            ("comments", "choice", "Comments and marks", _many(found["comments"], "comment or mark", "comments or marks"), False, found["comments"]),
            ("previews", "choice", "Page previews", _many(found["previews"], "small preview"), True, found["previews"]),
        ]
        return [{"key": key, "rule": rule, "title": title, "detail": detail, "remove": remove} for key, rule, title, detail, remove, count in groups if count]
    active = [_many(found["macro"], "macro or control", "macros or controls"), _many(found["outside_link"], "outside link"),
              _many(found["outside_field"], "fetching field"), _many(found["unused"], "unused part")]
    active = ", ".join(a for a in active if not a.startswith("0 ")) or "None found"
    hidden = (_many(found["hidden_text"], "piece of hidden text", "pieces of hidden text") if kind == "docx" else
              ", ".join(a for a in (_many(found["hidden_slides"], "hidden slide"), _many(found["notes"], "page of notes", "pages of notes"))
                        if not a.startswith("0 ")))
    groups = [
        ("active", "always", "Runs by itself or reaches outside", active, True, True),
        ("attached", "keepable", "Attached files and objects", f"{_many(found['attached'], 'file or object', 'files or objects')}. If you keep them, I cannot say All clear.", True, found["attached"]),
        ("author", "choice", "Who made the file", _many(found["author"], "name or stored detail", "names or stored details"), True, found["author"]),
        ("history", "choice", "Edit history", _many(found["history"], "tracked change"), True, found["history"]),
        ("comments", "choice", "Comments", _many(found["comments"], "comment"), False, found["comments"]),
        ("hidden", "choice", "Hidden text" if kind == "docx" else "Hidden slides and speaker notes", hidden, True,
         found["hidden_text"] + found["hidden_slides"] + found["notes"]),
        ("previews", "choice", "Preview picture", _many(found["previews"], "small preview"), True, found["previews"]),
    ]
    return [{"key": key, "rule": rule, "title": title, "detail": detail, "remove": remove} for key, rule, title, detail, remove, count in groups if count]


def _ms(moment):
    return int(moment.timestamp() * 1000)


def _live_file(request, file_id):
    record = get_object_or_404(StoredFile, pk=file_id, owner=request.user)  # the owner check (SR-04)
    if record.gone:
        raise Problem(404, "not_found", "This file was deleted.")
    return record


def _job(request, job_id):
    job = get_object_or_404(Job.objects.select_related("file"), pk=job_id, owner=request.user)  # the owner check (SR-04)
    # A job cut off by a server restart must not look busy for ever. A waiting job may wait for others first.
    patience = settings.CONVERTER_TIMEOUT * (3 if job.status == Job.RUNNING else settings.MAX_ACTIVE_JOBS + 3)
    if job.status in (Job.WAITING, Job.RUNNING) and timezone.now() - job.started_at > timedelta(seconds=patience):
        work._finish(job.id, Job.FAILED, "failed", {"could_not_convert": 1}, error="interrupted")
        job.refresh_from_db()
    return job


@api_view(["POST"])
@parser_classes([MultiPartParser])
def upload(request):
    storage.purge_expired()
    limits.count("upload", request, settings.UPLOADS_PER_HOUR, who=f"user:{request.user.id}",  # per user (SR-09)
                 message=f"That is {settings.UPLOADS_PER_HOUR} uploads in an hour. Try again later.")
    sent = request.FILES.get("file")
    if sent is None:
        raise Problem(400, "no_file", "Choose a file.")
    try:
        name, kind = gate.check(sent)
    except gate.Refused as refusal:
        audit.record("Upload", "Refused", actor=request.user.id)
        raise Problem(400, "refused", str(refusal)) from None
    record = storage.save(sent.chunks(), shown_name=name, kind=kind, owner_id=request.user.id)
    audit.record("Upload", target=record.id, actor=request.user.id)
    return Response({"id": record.id, "name": name, "kind": kind, "size": record.size, "expiresAt": _ms(record.delete_after),
                     "allowed": gate.READY[kind], "soon": gate.SOON[kind]})


@api_view(["DELETE"])
def delete_file(request, file_id):
    record = _live_file(request, file_id)
    source = record.job.file if record.job else record
    storage.remove_with_results(source)
    audit.record("Delete file", target=source.id, actor=request.user.id)
    return Response({"deletedAt": _ms(timezone.now())})


def attachment(name):
    """The download header. The plain name keeps only safe letters; the full name goes encoded in filename*, so no
    character from a file name can end the header or be read as markup (paper finding 1)."""
    plain = re.sub(r"[^A-Za-z0-9 ._()-]", "_", name).strip() or "download"
    return f"attachment; filename=\"{plain}\"; filename*=utf-8''{quote(name, safe='')}"


@api_view(["GET"])
def download(request, file_id):
    storage.purge_expired()
    record = _live_file(request, file_id)
    try:
        content = open(storage.path_of(record), "rb")
    except FileNotFoundError:
        raise Problem(404, "not_found", "This file was deleted.") from None
    response = FileResponse(content, content_type=TYPES.get(record.kind, "application/octet-stream"))
    response["Content-Disposition"] = attachment(record.shown_name)
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"  # shown by mistake, it can run nothing
    audit.record("Download", target=record.id, actor=request.user.id)
    return response


@api_view(["GET"])
def check_file(request, file_id):
    """Opens a copy in the separate cleaning program and lists what is hidden. Nothing found is saved."""
    record = _live_file(request, file_id)
    if record.job or "clean" not in gate.READY[record.kind]:
        raise Problem(400, "not_ready", "That cannot be done with this file yet.")
    limits.count("check", request, settings.CHECKS_PER_HOUR, message="That is a lot of checks in an hour. Try again later.")
    with tempfile.TemporaryDirectory(prefix="doc2all-check-", dir=settings.CONVERTER_WORKDIR or None, ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / f"input.{record.kind}"
        storage.copy_to(record, copy)
        try:
            found = tools.clean_file(copy, record.kind, folder)["found"]
        except tools.ToolError as problem:
            audit.record("Check file", "Failed", record.id, actor=request.user.id)
            raise Problem(400, "unreadable", str(problem)) from None
    audit.record("Check file", target=record.id, actor=request.user.id)
    return Response({"groups": _groups(record.kind, found)})


MATCH_LABELS = {"ids": "ID", "phones": "Phone", "emails": "Email"}


@api_view(["GET"])
def file_matches(request, file_id):
    """Finds ID numbers, phones and emails in a copy, in the separate black out program, for the owner to choose.
    The values are in this answer only: never saved, never logged, never in the audit line (SR-19)."""
    record = _live_file(request, file_id)
    if record.job or "blackout" not in gate.READY[record.kind]:
        raise Problem(400, "not_ready", "That cannot be done with this file yet.")
    limits.count("check", request, settings.CHECKS_PER_HOUR, message="That is a lot of checks in an hour. Try again later.")
    with tempfile.TemporaryDirectory(prefix="doc2all-check-", dir=settings.CONVERTER_WORKDIR or None, ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / f"input.{record.kind}"
        storage.copy_to(record, copy)
        try:
            found = tools.blackout(copy, record.kind, folder)["matches"]
        except tools.ToolError as problem:
            audit.record("Find personal details", "Failed", record.id, actor=request.user.id)
            raise Problem(400, "unreadable", str(problem)) from None
    audit.record("Find personal details", target=record.id, actor=request.user.id)
    matches = [{"id": f"m{n + 1}", "kind": m["kind"], "label": MATCH_LABELS[m["kind"]], "value": m["value"]} for n, m in enumerate(found)]
    return Response({"title": record.shown_name, "person": "", "matches": matches})


@api_view(["POST"])
def start_job(request):
    data = request.data if isinstance(request.data, dict) else {}
    record = _live_file(request, str(data.get("fileId", "")))
    asked = data.get("actions")
    if not isinstance(asked, list) or not asked:
        raise Problem(400, "no_action", "Choose what to do with the file.")
    if record.job or any(action not in gate.READY[record.kind] for action in asked):
        raise Problem(400, "not_ready", "That cannot be done with this file yet.")
    keep = data.get("keep", [])
    if not isinstance(keep, list) or len(keep) > 20 or not all(isinstance(k, str) for k in keep):
        raise Problem(400, "bad_keep", "The list of things to keep is not right.")
    keep = [k for k in dict.fromkeys(keep) if k in work.CLEAN_GROUPS and k != "active"]  # what runs by itself always goes (SR-15)
    busy = Job.objects.filter(status__in=(Job.WAITING, Job.RUNNING), started_at__gt=timezone.now() - timedelta(seconds=settings.CONVERTER_TIMEOUT * (settings.MAX_ACTIVE_JOBS + 3)))
    if busy.filter(file=record).exists():
        raise Problem(429, "busy", "This file is already being worked on.")
    if busy.count() >= settings.MAX_ACTIVE_JOBS:
        raise Problem(429, "busy", "Doc2All is busy. Try again in a minute.")
    if "scan" in asked and len(set(asked)) > 1:
        raise Problem(400, "scan_alone", "Scan to text is done on its own. Start the other work separately.")
    if data.get("outsideOcr") is True:  # needs a key and the user's consent for this file: not on this server yet (SR-17)
        raise Problem(400, "not_available", "Reading outside Doc2All is not available. Choose to read it on our server.")
    blackout = data.get("blackout", [])
    if not isinstance(blackout, list) or len(blackout) > 200 or not all(isinstance(b, str) and re.fullmatch(r"m[1-9]\d{0,2}", b) for b in blackout):
        raise Problem(400, "bad_blackout", "The list of things to black out is not right.")
    # clean first, then black out, then convert: the PDF is made from the clean, blacked-out copy
    actions = [a for a in ("clean", "blackout", "convert", "scan") if a in asked]
    job = Job.objects.create(owner=request.user, file=record, actions=actions, keep=keep if "clean" in actions else [],
                             blackout=sorted(set(blackout), key=lambda b: int(b[1:])) if "blackout" in actions else [])
    work.start(job)
    return Response({"id": job.id})


@api_view(["GET"])
def job_state(request, job_id):
    job = _job(request, job_id)
    status = job.status if job.status in (Job.DONE, Job.FAILED) else "working"
    labels = [label or ", ".join(DOING[a] for a in job.actions) for label in STEPS]
    steps = [{"label": label, "state": "done" if i < job.stage else "now" if i == job.stage else "waiting"} for i, label in enumerate(labels)]
    return Response({"id": job.id, "status": status, "progress": job.stage / len(STEPS), "steps": steps})


@api_view(["GET"])
def report(request, job_id):
    job = _job(request, job_id)
    found = getattr(job, "report", None)
    if found is None:
        raise Problem(404, "not_ready", "The report is not ready yet.")
    result = job.results.first()
    lines = []
    for line in found.findings.all():
        ok, title, detail, tag = FINDINGS[line.kind]
        lines.append({"ok": ok, "title": title.format(n=line.how_many), "detail": detail, "tag": tag})
    return Response({"jobId": job.id, "fileId": job.file.id, "resultId": result.id if result else None, "fileName": job.file.shown_name,
                     "actions": job.actions, "outcome": found.result, "findings": lines, "expiresAt": _ms(job.file.delete_after),
                     "fileDeleted": job.file.gone})


@api_view(["GET"])
def history(request):
    storage.purge_expired()
    latest = {}
    for job in Job.objects.filter(owner=request.user, report__isnull=False).select_related("file", "report").order_by("started_at"):
        latest[job.file_id] = job
    items = []
    for job in sorted(latest.values(), key=lambda j: j.started_at, reverse=True):
        result = job.results.first()
        items.append({"id": job.id, "jobId": job.id, "fileId": job.file.id, "resultId": result.id if result else None,
                      "name": job.file.shown_name, "did": ", ".join(DID[a] if i == 0 else DID[a].lower() for i, a in enumerate(job.actions)), "outcome": job.report.result,
                      "expiresAt": _ms(job.file.delete_after), "deleted": job.file.gone})
    return Response({"items": items})


@api_view(["DELETE"])
def remove_history(request, job_id):
    source = _job(request, job_id).file
    storage.remove_with_results(source)
    audit.record("Remove from history", target=source.id, actor=request.user.id)
    source.delete()  # takes its jobs, results, reports and findings with it
    return Response({"ok": True})
