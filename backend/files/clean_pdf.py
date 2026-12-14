"""Looks for hidden content in a PDF, and cleans it (SR-15). A program of its own.

Started only through core/tools.py, with a time limit, a memory limit, a clean environment and a throwaway folder.
It uses pypdf, written in Python, and prints counts only, never text from the file.

    python -I clean_pdf.py look  <file> pdf
    python -I clean_pdf.py clean <file> <out file> pdf <groups to remove, comma separated>

The cleaned file is written again from the start, with only the parts the pages use. So earlier versions kept at the
end of the file, and objects nothing uses, are always left behind.

The groups:
  active    scripts, actions that start by themselves, media, outside actions (start a program, send a form, open
            another file), earlier versions. Always removed. A web link the reader may click stays
  attached  attached files. Removed unless the user keeps them
  author    document details and XMP data, private application data. The user chooses
  comments  comments, highlights and other marks, with their authors. The user chooses (kept unless asked)
  previews  small page pictures. The user chooses
Hidden layers are counted but cannot be taken out of a PDF: the report says so, and Convert to images keeps only
what shows.
"""
import io
import json
import sys

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject

SCRIPT_ACTIONS = {"/JavaScript", "/Rendition", "/RichMediaExecute", "/Sound", "/Movie", "/GoTo3DView"}
OUTSIDE_ACTIONS = {"/Launch", "/SubmitForm", "/ImportData", "/GoToR", "/GoToE"}
MEDIA_MARKS = {"/RichMedia", "/Screen", "/Movie", "/Sound", "/3D"}
COMMENT_MARKS = {"/Text", "/FreeText", "/Popup", "/Highlight", "/Underline", "/StrikeOut", "/Squiggly", "/Caret", "/Ink",
                 "/Stamp", "/Square", "/Circle", "/Line", "/Polygon", "/PolyLine", "/Redact"}
DETAILS = ("/Metadata", "/PieceInfo")


class Counts(dict):
    def add(self, key, n=1):
        self[key] = self.get(key, 0) + n


def _dict(item):
    item = item.get_object() if item is not None else None
    return item if isinstance(item, DictionaryObject) else None


def _judge_action(action, counts, seen):
    """'script', 'outside' or None, for an action and the actions that follow it."""
    action = _dict(action)
    if action is None or id(action) in seen or len(seen) > 1000:
        return None
    seen.add(id(action))
    kind = action.get("/S")
    verdict = "script" if kind in SCRIPT_ACTIONS else "outside" if kind in OUTSIDE_ACTIONS else None
    following = action.get("/Next")
    following = following.get_object() if following is not None else None
    for nxt in (following if isinstance(following, ArrayObject) else [following] if following is not None else []):
        verdict = verdict or _judge_action(nxt, counts, seen)
    return verdict


def _name_tree_size(tree, depth=0):
    tree = _dict(tree)
    if tree is None or depth > 50:
        return 0
    names = tree.get("/Names")
    count = len(names.get_object()) // 2 if names is not None else 0
    for kid in (tree.get("/Kids") or ArrayObject()).get_object():
        count += _name_tree_size(kid, depth + 1)
    return count


def _drop(dictionary, key, apply):
    if apply and key in dictionary:
        del dictionary[NameObject(key)]


def _fields(fields, depth=0):
    for field in (fields.get_object() if fields is not None else []):
        field = _dict(field)
        if field is None or depth > 50:
            continue
        yield field
        if "/Kids" in field:
            yield from _fields(field["/Kids"], depth + 1)


def _bookmarks(outlines):
    """Every bookmark, also inside others, each once, however the file links them."""
    seen, todo = set(), [_dict(outlines)]
    while todo and len(seen) < 100_000:
        item = todo.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        yield item
        todo += [_dict(item.get(key)) for key in ("/First", "/Next")]


def process(writer, raw, remove, apply):
    """Counts what is hidden, and removes it when `apply` is set. `raw` is the file as it came."""
    counts = Counts(script=0, outside_link=0, versions=0, attached=0, author=0, comments=0, previews=0, hidden_layers=0)
    eof = raw.count(b"%%EOF") - (1 if b"/Linearized" in raw[:2048] else 0)
    counts["versions"] = max(0, eof - 1)
    root = writer._root_object
    names = _dict(root.get("/Names"))
    if names is not None:
        if "/JavaScript" in names:
            counts.add("script", max(1, _name_tree_size(names["/JavaScript"])))
            _drop(names, "/JavaScript", apply)
        if "/EmbeddedFiles" in names:
            counts.add("attached", _name_tree_size(names["/EmbeddedFiles"]))
            _drop(names, "/EmbeddedFiles", apply and "attached" in remove)
    opening = root.get("/OpenAction")
    if opening is not None and isinstance(opening.get_object(), DictionaryObject):
        verdict = _judge_action(opening, counts, set())
        if verdict:
            counts.add("script" if verdict == "script" else "outside_link")
            _drop(root, "/OpenAction", apply)
    if "/AA" in root:
        counts.add("script")
        _drop(root, "/AA", apply)
    form = _dict(root.get("/AcroForm"))
    if form is not None:
        if "/XFA" in form:  # a second kind of form, which can carry scripts
            counts.add("script")
            _drop(form, "/XFA", apply)
        for field in _fields(form.get("/Fields")):
            if "/AA" in field:
                counts.add("script")
                _drop(field, "/AA", apply)
            if "/A" in field and _judge_action(field["/A"], counts, set()):
                counts.add("script")
                _drop(field, "/A", apply)
    for bookmark in _bookmarks(root.get("/Outlines")):  # a bookmark can carry an action too
        if "/A" in bookmark:
            verdict = _judge_action(bookmark["/A"], counts, set())
            if verdict:
                counts.add("script" if verdict == "script" else "outside_link")
                _drop(bookmark, "/A", apply)
    for key in DETAILS:
        if key in root:
            counts.add("author")
            _drop(root, key, apply and "author" in remove)
    info = writer.metadata
    if info:
        counts.add("author", sum(1 for value in info.values() if str(value).strip()))
        if apply and "author" in remove:
            writer.metadata = None
    layers = _dict(root.get("/OCProperties"))
    if layers is not None:
        settings = _dict(layers.get("/D"))
        off = settings.get("/OFF") if settings is not None else None
        counts["hidden_layers"] = len(off.get_object()) if off is not None else 0
    for page in writer.pages:
        if "/AA" in page:
            counts.add("script")
            _drop(page, "/AA", apply)
        if "/Thumb" in page:
            counts.add("previews")
            _drop(page, "/Thumb", apply and "previews" in remove)
        if "/PieceInfo" in page:
            counts.add("author")
            _drop(page, "/PieceInfo", apply and "author" in remove)
        marks = page.get("/Annots")
        if marks is None:
            continue
        kept = ArrayObject()
        for reference in marks.get_object():
            mark = _dict(reference)
            if mark is None:
                continue
            kind, leave_out = mark.get("/Subtype"), False
            if "/AA" in mark:
                counts.add("script")
                _drop(mark, "/AA", apply)
            if "/A" in mark:
                verdict = _judge_action(mark["/A"], counts, set())
                if verdict:
                    counts.add("script" if verdict == "script" else "outside_link")
                    _drop(mark, "/A", apply)
                    leave_out = kind == "/Link"
            if kind in MEDIA_MARKS:
                counts.add("script")
                leave_out = True
            elif kind == "/FileAttachment":
                counts.add("attached")
                leave_out = leave_out or "attached" in remove
            elif kind in COMMENT_MARKS:
                if kind != "/Popup":
                    counts.add("comments")
                leave_out = leave_out or "comments" in remove
            if not (apply and leave_out):
                kept.append(reference)
        if apply:
            page[NameObject("/Annots")] = kept
    return counts


def look(path, remove=()):
    raw = open(path, "rb").read()
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        raise ValueError("locked")
    return process(PdfWriter(clone_from=reader), raw, set(remove), apply=False)


def main(arguments):
    if len(arguments) < 3 or arguments[0] not in ("look", "clean"):
        sys.exit(9)
    if arguments[0] == "look":
        print(json.dumps({"found": look(arguments[1])}))
        return
    source, target = arguments[1], arguments[2]
    remove = set(arguments[4].split(",")) if len(arguments) > 4 and arguments[4] else set()
    raw = open(source, "rb").read()
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        sys.exit(2)
    writer = PdfWriter(clone_from=reader)
    before = process(writer, raw, remove, apply=True)
    first = io.BytesIO()
    writer.write(first)
    # Written a second time from a fresh reading: only what the pages really use is copied, so objects left behind
    # by the removals (an attached file behind its name, a script behind its action) do not travel on.
    again = PdfWriter(clone_from=PdfReader(io.BytesIO(first.getvalue())))
    if "author" in remove:
        again.metadata = None
    with open(target, "wb") as out:
        again.write(out)
    print(json.dumps({"before": before, "after": look(target), "blocked": {}}))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception:  # nothing from the file is printed, only that it could not be read
        sys.exit(2)
