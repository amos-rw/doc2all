"""Finds ID numbers, phone numbers and emails in a file, and removes the ones the owner chose (SR-16). A program of
its own, started only through core/tools.py with a time limit, a memory limit, a clean environment and a throwaway
folder.

    python -I blackout.py find  <file> <kind>
    python -I blackout.py apply <file> <out file> <kind> <match numbers, comma separated> [<file they were found in>]

`find` is the one program that prints values from a file: the details it found, so their owner can choose. The server
shows them to the owner and never saves or logs them. `apply` prints counts only. The match numbers are the places in
the list that `find` gives, and `apply` finds them again the same way, so no value is ever passed to it or stored.

Word and PowerPoint: the text is replaced in every part of the file, also when a detail is split over several pieces
of formatting, in links and in the document details. A PDF: every page is drawn as a picture, the details are covered
with black on the picture, and a new PDF is made of the pictures only, so no text is left under the black.
Afterwards the result is searched again: `left` counts chosen details still found anywhere in it.
"""
import io
import json
import re
import sys
import zipfile
import zlib
from pathlib import Path
from xml.dom import minidom

if __package__:
    from .neutralize import is_xml
else:  # run as its own program: load the file next to this one, nothing else
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from neutralize import is_xml

MOST_MATCHES = 200
COVER = "█" * 6  # what stands where a detail was
KINDS = (  # checked in this order; a later kind never takes text an earlier one already took
    ("ids", re.compile(r"(?<![\w+])[12] ?\d{4} ?\d ?\d{7} ?\d ?\d{2}(?!\w)")),  # national ID: 16 digits
    # Every part has a most length, as in real addresses: without it, long text with no @ took minutes (finding 1)
    ("emails", re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}(?![A-Za-z0-9-])")),
    ("phones", re.compile(r"(?<![\w+])(?:\+\d{1,3}[ .-]?\(?\d{1,4}\)?(?:[ .-]?\d{2,4}){2,4}|0\d{2,3}[ .-]?\d{3}[ .-]?\d{3,4})(?![\w])")),
)
TEXT = {"w:t", "a:t", "w:instrText", "w:delText"}  # text pieces; they are joined per paragraph to find split details
PARAGRAPHS = {"w:p", "a:p"}
PAGE_DPI = 150


def _key(kind, value):
    """Two ways of writing the same detail are one match."""
    return (kind, value.lower() if kind == "emails" else re.sub(r"\D", "", value))


def find_in(text, taken=None):
    """(start, end, kind, key, value) for each detail in the text, in order."""
    found, used = [], [False] * len(text)
    for kind, pattern in KINDS:
        for match in pattern.finditer(text):
            if any(used[match.start():match.end()]):
                continue
            digits = re.sub(r"\D", "", match.group())
            if kind == "phones" and not 9 <= len(digits) <= 15:
                continue
            used[match.start():match.end()] = [True] * (match.end() - match.start())
            found.append((match.start(), match.end(), kind, _key(kind, match.group()), match.group()))
    return sorted(found)


def _ordered(texts):
    """The list of matches, each detail once, in the order it first appears."""
    matches, seen = [], {}
    for text in texts:
        for _start, _end, kind, key, value in find_in(text):
            if key not in seen and len(matches) < MOST_MATCHES:
                seen[key] = len(matches)
                matches.append({"kind": kind, "value": value, "key": key})
    return matches


# Word and PowerPoint ------------------------------------------------------------------------------------------------

def _office_parts(path):
    with zipfile.ZipFile(path) as package:
        return [(info, package.read(info)) for info in package.infolist()]


def _paragraph_texts(dom):
    for paragraph in dom.getElementsByTagName("*"):
        if paragraph.tagName not in PARAGRAPHS:
            continue
        pieces = [node for node in paragraph.getElementsByTagName("*") if node.tagName in TEXT]
        pieces = [(node, node.firstChild) for node in pieces if node.firstChild is not None and node.firstChild.nodeType == node.TEXT_NODE]
        yield pieces, "".join(text.data for _node, text in pieces)


def _all_values(dom):
    """Every text and attribute value in the part, for details that stand alone (a link, a document detail)."""
    todo = [dom.documentElement]
    while todo:
        node = todo.pop()
        if node.nodeType == node.TEXT_NODE:
            yield node, None
        elif node.nodeType == node.ELEMENT_NODE:
            for name in list(node.attributes.keys()):
                yield node, name
            todo.extend(node.childNodes)


def _office_texts(parts):
    texts, doms = [], []
    for info, raw in parts:
        if not is_xml(info.filename):
            continue
        try:
            dom = minidom.parseString(raw)
        except Exception:
            continue
        doms.append((info, dom))
        texts += [text for _pieces, text in _paragraph_texts(dom)]
        texts += [node.data if name is None else node.getAttribute(name) for node, name in _all_values(dom)]
    return texts, doms


def _cover(text, keys):
    """The text with each chosen detail replaced, and how many were replaced."""
    spans = [(start, end) for start, end, _kind, key, _value in find_in(text) if key in keys]
    for start, end in reversed(spans):
        text = text[:start] + COVER + text[end:]
    return text, len(spans)


def _apply_office(source, target, keys):
    parts = _office_parts(source)
    _texts, doms = _office_texts(parts)
    changed, count = {}, 0
    for info, dom in doms:
        touched = False
        for pieces, text in _paragraph_texts(dom):
            spans = [(s, e) for s, e, _k, key, _v in find_in(text) if key in keys]
            if not spans:
                continue
            count += len(spans)
            touched = True
            # Each piece keeps only its own characters that are not part of a chosen detail; the first piece that a
            # detail starts in gets the cover.
            offset = 0
            for _node, piece in pieces:
                start, end, kept = offset, offset + len(piece.data), []
                for i, char in enumerate(piece.data, start):
                    inside = next(((s, e) for s, e in spans if s <= i < e), None)
                    if inside is None:
                        kept.append(char)
                    elif i == inside[0]:
                        kept.append(COVER)
                piece.data = "".join(kept)
                offset = end
        for node, name in list(_all_values(dom)):
            value = node.data if name is None else node.getAttribute(name)
            new, n = _cover(value, keys)
            if n:
                count += n
                touched = True
                if name is None:
                    node.data = new
                else:
                    node.setAttribute(name, new)
        if touched:
            changed[info.filename] = dom.toxml(encoding="UTF-8")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        for info, raw in parts:
            out.writestr(info, changed.get(info.filename, raw))
    return count


def _office_left(path, keys):
    """Chosen details still found anywhere: in the text of the parts, or in the bytes of any part."""
    parts = _office_parts(path)
    texts, _doms = _office_texts(parts)
    texts += [raw.decode("utf-8", "replace") for _info, raw in parts]
    return sum(1 for text in texts for *_s, key, _v in find_in(text) if key in keys)


# PDF ----------------------------------------------------------------------------------------------------------------

def _pdf_open(path):
    import pypdfium2 as pdfium
    return pdfium.PdfDocument(str(path))


def _page_text(page):
    textpage = page.get_textpage()
    count = textpage.count_chars()
    text = textpage.get_text_range(0, count) if count else ""
    if len(text) != count:  # one character for each box, so a match can be found on the page
        text = "".join(textpage.get_text_range(i, 1)[:1] or " " for i in range(count))
    return textpage, text


def _pdf_texts(document):
    texts = []
    for i in range(len(document)):
        page = document[i]
        textpage, text = _page_text(page)
        texts.append(text)
        textpage.close()
        page.close()
    return texts


def _pdf_object(number, body):
    return f"{number} 0 obj\n".encode() + body + b"\nendobj\n"


def _apply_pdf(source, target, keys):
    """Each page drawn as a picture with the chosen details covered; the new PDF holds only these pictures."""
    document = _pdf_open(source)
    objects, kids, count = [], [], 0
    for i in range(len(document)):
        page = document[i]
        left, bottom, right, top = page.get_cropbox()
        rotation = page.get_rotation()
        page.set_rotation(0)  # the boxes are measured without turning; the new page is turned the same way instead
        textpage, text = _page_text(page)
        scale = PAGE_DPI / 72
        boxes = []
        for start, end, _kind, key, _value in find_in(text):
            if key not in keys:
                continue
            count += 1
            lines = []  # one box for each line the detail is on, so the gaps do not show how many words it had
            for c in range(start, end):
                if not text[c].strip():
                    continue
                l, b, r, t = textpage.get_charbox(c, loose=True)
                line = next((x for x in lines if b < x[3] and t > x[1]), None)
                if line is None:
                    lines.append([l, b, r, t])
                else:
                    line[:] = [min(line[0], l), min(line[1], b), max(line[2], r), max(line[3], t)]
            boxes += lines
        textpage.close()
        bitmap = page.render(scale=scale, rev_byteorder=True, may_draw_forms=False)
        w, h, stride = bitmap.width, bitmap.height, bitmap.stride
        pixels = bytearray(b"".join(bytes(bitmap.buffer[y * stride: y * stride + w * 3]) for y in range(h)))
        page.close()
        for box_left, box_bottom, box_right, box_top in boxes:
            x0, x1 = max(0, int((box_left - left) * scale) - 2), min(w, int((box_right - left) * scale) + 3)
            y0, y1 = max(0, int((top - box_top) * scale) - 2), min(h, int((top - box_bottom) * scale) + 3)
            for y in range(y0, y1):
                pixels[(y * w + x0) * 3:(y * w + x1) * 3] = bytes(3 * (x1 - x0))
        width, height = right - left, top - bottom
        number = 3 + len(objects)
        picture = zlib.compress(bytes(pixels), 6)
        content = f"q {width:.2f} 0 0 {height:.2f} 0 0 cm /P Do Q".encode()
        objects += [
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.2f} {height:.2f}] /Rotate {rotation} "
            f"/Resources << /XObject << /P {number + 1} 0 R >> >> /Contents {number + 2} 0 R >>".encode(),
            f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB /BitsPerComponent 8 "
            f"/Filter /FlateDecode /Length {len(picture)} >>\nstream\n".encode() + picture + b"\nendstream",
            f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
        ]
        kids.append(f"{number} 0 R")
    pages = len(document)
    document.close()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode(), *objects]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(_pdf_object(number, body))
    start = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    out.write(b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets))
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    with open(target, "wb") as file:
        file.write(out.getvalue())
    return count, pages


def _pdf_left(path, keys):
    document = _pdf_open(path)
    texts = _pdf_texts(document)
    document.close()
    texts.append(open(path, "rb").read().decode("latin-1"))
    return sum(1 for text in texts for *_s, key, _v in find_in(text) if key in keys)


# --------------------------------------------------------------------------------------------------------------------

def matches(path, kind):
    if kind == "pdf":
        document = _pdf_open(path)
        texts = _pdf_texts(document)
        document.close()
    else:
        texts, _doms = _office_texts(_office_parts(path))
    return _ordered(texts)


def main(arguments):
    if len(arguments) < 3 or arguments[0] not in ("find", "apply"):
        sys.exit(9)
    if arguments[0] == "find":
        found = matches(arguments[1], arguments[2])
        print(json.dumps({"matches": [{"kind": m["kind"], "value": m["value"]} for m in found]}))
        return
    source, target, kind = arguments[1], arguments[2], arguments[3]
    chosen = {int(n) for n in arguments[4].split(",") if n.isdigit()} if len(arguments) > 4 else set()
    found = matches(arguments[5] if len(arguments) > 5 else source, kind)  # numbered as the owner saw them
    keys = {m["key"] for n, m in enumerate(found) if n in chosen}
    if kind == "pdf":
        count, pages = _apply_pdf(source, target, keys)
        left = _pdf_left(target, keys)
    else:
        count, pages = _apply_office(source, target, keys), 0
        left = _office_left(target, keys)
    print(json.dumps({"chosen": len(keys), "blacked": count, "left": left, "pictures": pages, "found": len(found)}))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception:  # nothing from the file is printed, only that it could not be read
        sys.exit(2)
