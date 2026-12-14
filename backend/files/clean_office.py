"""Looks for hidden content in a Word or PowerPoint file, and cleans it (SR-15). A program of its own.

Started only through core/tools.py, with a time limit, a memory limit, a clean environment and a throwaway folder,
so a heavy or hostile file cannot take the server with it. It never touches the database: it gets a copy, and it
prints counts. It never prints names, comments or any other text from the file.

    python -I clean_office.py look  <file> <docx|pptx>
    python -I clean_office.py clean <file> <out file> <docx|pptx> <groups to remove, comma separated>

The groups (docs/design/security-rules.md, "Cleaning"):
  active    runs by itself or reaches outside: macros, controls, outside links, fetching fields. Always removed
  attached  attached files and objects. Removed unless the user keeps them
  author    who made the file, and other stored details. The user chooses
  history   tracked changes and edit marks. The user chooses (removing them accepts the changes)
  comments  comments and their authors. The user chooses
  hidden    hidden text (Word); hidden slides and speaker notes (PowerPoint). The user chooses
  previews  the small preview picture. The user chooses
Text that shows on the page is never changed, so code written as text stays exactly as it is.
"""
import io
import json
import posixpath
import re
import sys
import zipfile
from pathlib import Path
from xml.dom import minidom
from xml.parsers.expat import ExpatError

if __package__:
    from . import neutralize
else:  # run as its own program: load the file next to this one, nothing else
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import neutralize

R_NS = {"http://schemas.openxmlformats.org/officeDocument/2006/relationships", "http://purl.oclc.org/ooxml/officeDocument/relationships"}
W_NS = set(neutralize.WORD)
MAIN = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml"}
PLAIN_MAIN = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
}
GROUPS = ("active", "attached", "author", "history", "comments", "hidden", "previews")

ACTIVE_PART = re.compile(r"(^|/)(vbaProject\.bin|vbaProjectSignature[^/]*\.bin|vbaData\.xml|customizations\.xml|attachedToolbars\.bin)$|(^|/)activeX/", re.IGNORECASE)
ACTIVE_TYPES = {"vbaProject", "wordVbaData", "keyMapCustomizations", "attachedToolbars", "control", "activeXControlBinary",
                "vbaProjectSignature", "vbaProjectSignatureAgile", "vbaProjectSignatureV3"}  # whatever the part is called
ATTACHED_PART = re.compile(r"(^|/)embeddings/", re.IGNORECASE)
ATTACHED_TYPES = {"oleObject", "package", "aFChunk"}
COMMENT_TYPES = {"comments", "commentsExtended", "commentsIds", "commentsExtensible", "people", "commentAuthors", "authors"}
HISTORY_PART = re.compile(r"^ppt/(revisionInfo\.xml|changesInfos/)", re.IGNORECASE)
PREVIEW_PART = re.compile(r"^docProps/thumbnail\.[a-z]+$", re.IGNORECASE)
CUSTOM_XML = re.compile(r"^customXml/item\d+\.xml$", re.IGNORECASE)
# When a part goes, the parts that belong only to it go too.
OWNED_TYPES = {"notesSlide", "comments", "oleObject", "package", "control", "activeXControlBinary", "customXmlProps"}
# Removing a reference inside one of these removes the whole object around it.
CONTAINERS = {"object", "pict", "graphicFrame", "AlternateContent"}
STOP_AT = {"p", "body", "spTree", "grpSp", "sldIdLst", "tc", "hdr", "ftr", "custShow", "document", "presentation"}
UNWRAP = {"ins", "moveTo"}
DROP = {"del", "moveFrom", "numberingChange", "tblGridChange", "cellIns", "cellDel", "cellMerge"}
DROP_RANGES = re.compile(r"^(moveFrom|moveTo|customXmlIns|customXmlDel|customXmlMoveFrom|customXmlMoveTo)Range(Start|End)$")
OFF = {"0", "false", "off"}


class Unreadable(Exception):
    pass


def _type(relationship):
    return relationship.getAttribute("Type").rstrip("/").rsplit("/", 1)[-1]


def _elements(document, name=None, spaces=None):
    for element in document.getElementsByTagName("*"):
        if (name is None or element.localName == name) and (spaces is None or element.namespaceURI in spaces):
            yield element


def _children(element, name):
    return [c for c in element.childNodes if c.nodeType == c.ELEMENT_NODE and c.localName == name]


def _value(element, name="val"):
    return next((a.value for a in element.attributes.values() if a.localName == name), None)


def _text(element):
    return "".join(n.data for n in element.childNodes if n.nodeType == n.TEXT_NODE).strip()


def _detach(element):
    if element.parentNode is not None:
        element.parentNode.removeChild(element)


class Package:
    """The parts of the file, read once. XML parts are read on first use and written back only when changed."""

    def __init__(self, path):
        try:
            with zipfile.ZipFile(path) as package:
                self.order = [part.filename for part in package.infolist()]
                self.raw = {name: package.read(name) for name in self.order}
        except (zipfile.BadZipFile, OSError, ValueError) as error:
            raise Unreadable from error
        self.parsed, self.changed, self.dropped = {}, set(), {}

    def names(self):
        return [name for name in self.order if name in self.raw]

    def xml(self, name):
        if name not in self.parsed:
            try:
                self.parsed[name] = minidom.parseString(self.raw[name])
            except (ExpatError, ValueError) as error:
                raise Unreadable from error
        return self.parsed[name]

    def touch(self, name):
        self.changed.add(name)

    def relationships(self):
        """(rels part, source part, element, resolved target or None when it is outside)."""
        for name in self.names():
            if not name.lower().endswith(".rels"):
                continue
            folder, base = posixpath.split(name)
            source = posixpath.join(posixpath.dirname(folder), base[: -len(".rels")]) if base != ".rels" else ""
            for element in _elements(self.xml(name), "Relationship"):
                target = element.getAttribute("Target")
                if element.getAttribute("TargetMode").lower() == "external" or neutralize.LEADS_OUTSIDE.match(target):
                    resolved = None
                elif target.startswith("/"):
                    resolved = target.lstrip("/")
                else:
                    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
                yield name, source, element, resolved

    def targets(self, types):
        return {target for _r, _s, element, target in self.relationships() if target and _type(element) in types}

    def remove(self, name):
        """Removes a part, what refers to it, and the parts that belong only to it."""
        if name not in self.raw:
            return
        owned = [t for rels, source, element, t in self.relationships() if source == name and t and _type(element) in OWNED_TYPES]
        del self.raw[name]
        self.parsed.pop(name, None)
        own_rels = posixpath.join(posixpath.dirname(name), "_rels", posixpath.basename(name) + ".rels")
        self.raw.pop(own_rels, None)
        self.parsed.pop(own_rels, None)
        for rels, source, element, target in list(self.relationships()):
            if target == name:
                self.dropped.setdefault(source, set()).add(element.getAttribute("Id"))
                _detach(element)
                self.touch(rels)
        types = self.xml("[Content_Types].xml")
        for override in list(_elements(types, "Override")):
            if override.getAttribute("PartName").lstrip("/").lower() == name.lower():
                _detach(override)
                self.touch("[Content_Types].xml")
        for part in owned:
            self.remove(part)

    def save(self, target):
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
            for name in self.names():
                data = self.parsed[name].toxml(encoding="UTF-8") if name in self.changed else self.raw[name]
                out.writestr(name, data)


# ---- looking ----

def _unused(package):
    """Parts that nothing points to. Office never shows them, but they travel with the file and can carry anything."""
    pointed = {}
    for _rels, source, _element, target in package.relationships():
        if target:
            pointed.setdefault(source.lower(), []).append(target.lower())
    reached, todo = set(), [""]
    while todo:
        for target in pointed.get(todo.pop(), []):
            if target not in reached:
                reached.add(target)
                todo.append(target)
    unused = []
    for name in package.names():
        if name == "[Content_Types].xml":
            continue
        if name.lower().endswith(".rels"):
            folder, base = posixpath.split(name)
            source = posixpath.join(posixpath.dirname(folder), base[: -len(".rels")]) if base != ".rels" else ""
            if source and source.lower() not in reached:
                unused.append(name)  # links of a part that is not there, or not used
        elif name.lower() not in reached:
            unused.append(name)
    return unused


def _word_parts(package):
    return [n for n in package.names() if n.lower().startswith("word/") and n.lower().endswith(".xml")]


def _hidden_styles(package):
    if "word/styles.xml" not in package.raw:
        return set()
    hidden = set()
    for style in _elements(package.xml("word/styles.xml"), "style", W_NS):
        for rpr in _children(style, "rPr"):
            if any(_value(v) not in OFF for v in _children(rpr, "vanish")):
                hidden.add(_value(style, "styleId"))
    return hidden


def _hidden_runs(document, hidden_styles):
    runs = []
    for run in _elements(document, "r", W_NS):
        rpr = (_children(run, "rPr") or [None])[0]
        hidden = rpr is not None and (any(_value(v) not in OFF for v in _children(rpr, "vanish") + _children(rpr, "specVanish"))
                                      or any(_value(s) in hidden_styles for s in _children(rpr, "rStyle")))
        paragraph = run.parentNode
        while paragraph is not None and paragraph.nodeType == paragraph.ELEMENT_NODE and paragraph.localName != "p":
            paragraph = paragraph.parentNode
        if not hidden and paragraph is not None and paragraph.nodeType == paragraph.ELEMENT_NODE:
            for ppr in _children(paragraph, "pPr"):
                hidden = any(_value(s) in hidden_styles for s in _children(ppr, "pStyle"))
        if hidden:
            runs.append(run)
    return runs


def _is_change(element):
    name = element.localName
    return name in UNWRAP or name in DROP or name.endswith("PrChange") or bool(DROP_RANGES.match(name))


def _hidden_slides(package):
    return [n for n in package.names() if re.match(r"ppt/slides/slide\d+\.xml$", n, re.IGNORECASE)
            and _value(package.xml(n).documentElement, "show") in OFF]


def _author_fields(package):
    fields = []
    if "docProps/core.xml" in package.raw:
        fields += [e for e in _elements(package.xml("docProps/core.xml")) if e.localName in ("creator", "lastModifiedBy") and _text(e)]
    if "docProps/app.xml" in package.raw:
        fields += [e for e in _elements(package.xml("docProps/app.xml")) if e.localName in ("Company", "Manager") and _text(e)]
    return fields


def look(package, kind):
    """Counts of what is hidden in the file. Counts only: no names, no text."""
    names = package.names()
    found = dict.fromkeys(("macro", "outside_link", "outside_field", "unused", "attached", "author", "history", "comments",
                           "hidden_text", "hidden_slides", "notes", "previews"), 0)
    by_name = {n for n in names if ACTIVE_PART.search(n) and not n.lower().endswith(".rels")}
    by_type = package.targets(ACTIVE_TYPES) & set(names)
    found["macro"] = (any(re.search(r"(^|/)vbaProject\.bin$", n, re.I) for n in names)
                      + sum(1 for n in names if re.search(r"(^|/)activeX/activeX\d+\.xml$", n, re.I))
                      + any(re.search(r"(^|/)(customizations\.xml|attachedToolbars\.bin)$", n, re.I) for n in names)
                      + len(by_type - by_name))  # stored under another name
    found["unused"] = len(_unused(package))
    for _rels, _source, element, target in package.relationships():
        outside = target is None and element.getAttribute("Target") != neutralize.BLOCKED
        if outside and _type(element) != "hyperlink":
            found["outside_link"] += 1
    attached = package.targets(ATTACHED_TYPES) | {n for n in names if ATTACHED_PART.search(n)}
    found["attached"] = len([n for n in attached if n in package.raw])
    found["author"] = len(_author_fields(package))
    if "docProps/custom.xml" in package.raw:
        found["author"] += len(list(_elements(package.xml("docProps/custom.xml"), "property")))
    found["author"] += sum(1 for n in names if CUSTOM_XML.match(n))
    found["previews"] = len({n for n in names if PREVIEW_PART.match(n)} | (package.targets({"thumbnail"}) & set(names)))
    comment_parts = package.targets(COMMENT_TYPES) & set(names)
    if kind == "docx":
        hidden_styles = _hidden_styles(package)
        for name in _word_parts(package):
            fresh = minidom.parseString(package.raw[name])  # the field check changes what it reads
            counted = {"outside_field": 0}
            neutralize._block_fields(fresh, counted)
            found["outside_field"] += counted["outside_field"]
            document = package.xml(name)
            found["history"] += sum(1 for e in _elements(document, spaces=W_NS) if _is_change(e))
            if name != "word/styles.xml":
                found["hidden_text"] += len(_hidden_runs(document, hidden_styles))
            if name.endswith("/settings.xml"):
                found["author"] += len(list(_elements(document, "docVar", W_NS)))
        found["comments"] = sum(len(list(_elements(package.xml(n), "comment", W_NS))) for n in comment_parts if n.lower().endswith("comments.xml"))
    else:
        found["history"] = sum(1 for n in names if HISTORY_PART.match(n))
        found["comments"] = sum(len(list(_elements(package.xml(n), "cm"))) for n in comment_parts if not n.lower().endswith(("authors.xml", "commentauthors.xml")))
        found["hidden_slides"] = len(_hidden_slides(package))
        found["notes"] = sum(1 for n in names if re.match(r"ppt/notesSlides/notesSlide\d+\.xml$", n, re.IGNORECASE))
    return found


# ---- cleaning ----

def _remove_references(package):
    """Elements that point at a removed part go, with the object around them."""
    for source, ids in package.dropped.items():
        if source not in package.raw or not neutralize.is_xml(source):
            continue
        document = package.xml(source)
        gone_ids = set()
        for element in list(_elements(document)):
            if not any(a.namespaceURI in R_NS and a.value in ids for a in element.attributes.values()):
                continue
            outermost, node = element, element
            while node.parentNode is not None and node.parentNode.nodeType == node.ELEMENT_NODE and node.localName not in STOP_AT:
                node = node.parentNode
                if node.localName in CONTAINERS:
                    outermost = node
            if outermost.localName == "sldId":
                gone_ids.add(outermost.getAttribute("id"))  # the plain id, not r:id
            _detach(outermost)
            package.touch(source)
        for section_slide in list(_elements(document, "sldId")):  # the same slide listed in a section, by number
            if section_slide.getAttribute("id") in gone_ids and not any(a.namespaceURI in R_NS for a in section_slide.attributes.values()):
                _detach(section_slide)


def _plain_main_type(package, kind):
    types = package.xml("[Content_Types].xml")
    for override in _elements(types, "Override"):
        if override.getAttribute("PartName").lstrip("/") == MAIN[kind] and "macroEnabled" in override.getAttribute("ContentType"):
            override.setAttribute("ContentType", PLAIN_MAIN[kind])
            package.touch("[Content_Types].xml")


def _accept_changes(package, name):
    document = package.xml(name)
    for element in list(_elements(document, spaces=W_NS)):
        if element.localName in UNWRAP:
            parent = element.parentNode
            if parent is not None:
                while element.firstChild:
                    parent.insertBefore(element.firstChild, element)
                parent.removeChild(element)
        elif _is_change(element) or element.localName in ("rsids", "trackRevisions"):
            _detach(element)
        for attribute in list(element.attributes.values()):
            if attribute.localName.startswith("rsid") and attribute.namespaceURI in W_NS:
                element.removeAttributeNode(attribute)
    package.touch(name)


def clean(package, kind, remove):
    names = package.names
    for name in [n for n in names() if ACTIVE_PART.search(n)] + sorted(package.targets(ACTIVE_TYPES)):  # always
        package.remove(name)
    _plain_main_type(package, kind)
    if "attached" in remove:
        for name in (package.targets(ATTACHED_TYPES) | {n for n in names() if ATTACHED_PART.search(n)}):
            package.remove(name)
    if "author" in remove:
        for field in _author_fields(package):
            while field.firstChild:
                field.removeChild(field.firstChild)
            package.touch("docProps/core.xml" if field.ownerDocument is package.parsed.get("docProps/core.xml") else "docProps/app.xml")
        for name in ["docProps/custom.xml", *[n for n in names() if CUSTOM_XML.match(n)]]:
            package.remove(name)
        if "word/settings.xml" in package.raw:
            for variables in list(_elements(package.xml("word/settings.xml"), "docVars", W_NS)):
                _detach(variables)
                package.touch("word/settings.xml")
    if "comments" in remove:
        for name in package.targets(COMMENT_TYPES):
            package.remove(name)
        if kind == "docx":
            for name in _word_parts(package):
                document = package.xml(name)
                for element in list(_elements(document, spaces=W_NS)):
                    if element.localName in ("commentRangeStart", "commentRangeEnd", "commentReference"):
                        run = element.parentNode
                        _detach(element)
                        if run is not None and run.localName == "r" and not [c for c in run.childNodes if c.nodeType == c.ELEMENT_NODE and c.localName != "rPr"]:
                            _detach(run)
                        package.touch(name)
    if "history" in remove:
        if kind == "docx":
            for name in _word_parts(package):
                _accept_changes(package, name)
        else:
            for name in [n for n in names() if HISTORY_PART.match(n)]:
                package.remove(name)
    if "hidden" in remove:
        if kind == "docx":
            hidden_styles = _hidden_styles(package)
            for name in _word_parts(package):
                if name == "word/styles.xml":
                    continue
                runs = _hidden_runs(package.xml(name), hidden_styles)
                for run in runs:
                    _detach(run)
                if runs:
                    package.touch(name)
        else:
            for name in _hidden_slides(package):
                package.remove(name)
            for name in [n for n in names() if re.match(r"ppt/notesSlides/notesSlide\d+\.xml$", n, re.IGNORECASE)]:
                package.remove(name)
    if "previews" in remove:
        for name in ({n for n in names() if PREVIEW_PART.match(n)} | package.targets({"thumbnail"})):
            package.remove(name)
    _remove_references(package)
    for name in _unused(package):  # always: removing them changes nothing that shows
        if name in package.raw:
            package.remove(name)
            package.raw.pop(name, None)


def main(arguments):
    if len(arguments) < 3 or arguments[0] not in ("look", "clean"):
        sys.exit(9)
    if arguments[0] == "look":
        print(json.dumps({"found": look(Package(arguments[1]), arguments[2])}))
        return
    source, target, kind = arguments[1], arguments[2], arguments[3]
    remove = set(arguments[4].split(",")) if len(arguments) > 4 and arguments[4] else set()
    before = look(Package(source), kind)
    package = Package(source)
    clean(package, kind, remove)
    middle = io.BytesIO()
    package.save(middle)
    middle.seek(0)
    blocked = neutralize.safe_copy(middle, target, kind)  # outside links and fetching fields: always
    after = look(Package(target), kind)
    print(json.dumps({"before": before, "after": after, "blocked": blocked}))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception:  # nothing from the file is printed, only that it could not be read
        sys.exit(2)
