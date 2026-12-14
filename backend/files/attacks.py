"""Builds harmless trick files for the security tests. They only reach a listener and files that the tests make."""
import io
import struct
import threading
import zipfile
import zlib
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "public"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"


def red_square(side=64):
    """A small PNG picture."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    rows = b"".join(b"\x00" + b"\xff\x00\x00" * side for _ in range(side))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


@contextmanager
def listener():
    """A tiny web server on this computer. Yields (address, list of requests it received)."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            body = red_square()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()

        do_OPTIONS = do_PROPFIND = do_HEAD

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()


def rebuild(sample, change=None, add=None):
    """A copy of a sample file with some parts changed (name -> function of its text) or added."""
    out = io.BytesIO()
    with zipfile.ZipFile(SAMPLES / sample) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        names = set(source.namelist())
        for name in source.namelist():
            data = source.read(name)
            if change and name in change:
                data = change[name](data.decode("utf-8")).encode("utf-8")
            target.writestr(name, data)
        for name, data in (add or {}).items():
            if name not in names:
                target.writestr(name, data)
    return out.getvalue()


def _relationship(rel_id, kind, target):
    return f'<Relationship Id="{rel_id}" Type="{R}/{kind}" Target="{target}" TargetMode="External"/>'


def _add_relationship(line):
    return lambda xml: xml.replace("</Relationships>", line + "</Relationships>")


def _in_body(paragraph):
    return lambda xml: xml.replace("<w:body>", "<w:body>" + paragraph)


def docx_with_outside_picture(target):
    paragraph = (
        f'<w:p><w:r><w:drawing><wp:inline xmlns:wp="{WP}" distT="0" distB="0" distL="0" distR="0"><wp:extent cx="1905000" cy="1905000"/>'
        f'<wp:docPr id="7" name="p"/><a:graphic xmlns:a="{A}"><a:graphicData uri="{PIC}"><pic:pic xmlns:pic="{PIC}">'
        f'<pic:nvPicPr><pic:cNvPr id="7" name="p"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip xmlns:r="{R}" r:link="rIdOut"/>'
        '<a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1905000" cy="1905000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
    )
    return rebuild("sample-letter.docx", {"word/document.xml": _in_body(paragraph), "word/_rels/document.xml.rels": _add_relationship(_relationship("rIdOut", "image", target))})


def pptx_with_outside_picture(target):
    picture = (
        '<p:pic><p:nvPicPr><p:cNvPr id="99" name="x"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:link="rIdOut"/>'
        '<a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1905000" cy="1905000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
    )
    return rebuild("sample-slides.pptx", {
        "ppt/slides/slide1.xml": lambda xml: xml.replace("</p:spTree>", picture + "</p:spTree>"),
        "ppt/slides/_rels/slide1.xml.rels": _add_relationship(_relationship("rIdOut", "image", target)),
    })


def docx_with_outside_template(target):
    relations = (
        '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + _relationship("rIdT", "attachedTemplate", target) + "</Relationships>"
    )
    return rebuild("sample-letter.docx",
                   {"word/settings.xml": lambda xml: xml.replace("</w:settings>", f'<w:attachedTemplate xmlns:r="{R}" r:id="rIdT"/></w:settings>')},
                   {"word/_rels/settings.xml.rels": relations})


def docx_with_field(instruction, split=False):
    """A field such as INCLUDETEXT that tells the program to fetch something."""
    def escape(text):
        return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")

    if not split:
        paragraph = f'<w:p><w:fldSimple w:instr=" {escape(instruction)} "><w:r><w:t>saved text</w:t></w:r></w:fldSimple></w:p>'
    else:  # the instruction cut into small pieces, to slip past a simple search
        pieces = "".join(f'<w:r><w:instrText xml:space="preserve">{escape(instruction[i:i + 3])}</w:instrText></w:r>'
                         for i in range(0, len(instruction), 3))
        paragraph = ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r>' + pieces
                     + '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>saved text</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')
    return rebuild("sample-letter.docx", {"word/document.xml": _in_body(paragraph)})


def odt_renamed():
    """A different kind of document (OpenDocument, which can carry macros) given a Word name."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        target.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        target.writestr("content.xml", '<?xml version="1.0"?><office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body><office:text><text:p>not a Word file</text:p>'
                        "</office:text></office:body></office:document-content>")
        target.writestr("META-INF/manifest.xml", '<?xml version="1.0"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
                        '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>'
                        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/></manifest:manifest>')
    return out.getvalue()


def docx_bomb(expanded_mb=600):
    """A small Word file that grows to a huge size when opened."""
    out = io.BytesIO()
    with zipfile.ZipFile(SAMPLES / "sample-letter.docx") as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name in source.namelist():
            target.writestr(name, source.read(name))
        with target.open("word/media/filler.bin", "w", force_zip64=True) as entry:
            block = bytes(1024 * 1024)
            for _ in range(expanded_mb):
                entry.write(block)
    return out.getvalue()


def docx_with_pages(count):
    breaks = '<w:p><w:r><w:t>page</w:t></w:r><w:r><w:br w:type="page"/></w:r></w:p>' * (count - 1)
    return rebuild("sample-letter.docx", {"word/document.xml": _in_body(breaks)})


# ---- PDF trick files. Written by hand so each one is exactly what the test says, and nothing more. ----

def _pdf(objects, trailer_extra=""):
    """A PDF from object bodies; object 1 must be the catalog."""
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    places = []
    for number, body in enumerate(objects, start=1):
        places.append(len(out))
        body = body.encode("latin-1") if isinstance(body, str) else body
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{place:010d} 00000 n \n".encode() for place in places)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R {trailer_extra}>>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _stream(data, extra=""):
    data = data.encode("latin-1") if isinstance(data, str) else data
    return f"<< /Length {len(data)} {extra}>>\nstream\n".encode() + data + b"\nendstream"


_TEXT = "BT /F1 24 Tf 72 720 Td (A made-up page for testing Doc2All) Tj ET"
_FONT = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"


def pdf_pages(count=1, size=(612, 792), content=_TEXT, pictures="", page_extra="", catalog_extra="", more=(), trailer_extra=""):
    """A plain PDF with `count` pages. `more` are extra objects, numbered from 4 + count * 2."""
    kids = " ".join(f"{4 + i * 2} 0 R" for i in range(count))
    objects = [f"<< /Type /Catalog /Pages 2 0 R {catalog_extra}>>", f"<< /Type /Pages /Kids [{kids}] /Count {count} >>", _FONT]
    for i in range(count):
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size[0]} {size[1]}] /Contents {5 + i * 2} 0 R "
                       f"/Resources << /Font << /F1 3 0 R >> /XObject << {pictures} >> >> {page_extra}>>")
        objects.append(_stream(content))
    return _pdf([*objects, *more], trailer_extra)


def pdf_reaching_out(address):
    """Asks, when opened, to run scripts that call an address, to open the address, to start a program, to open
    another file at the address, and to draw a picture kept at the address. Objects 6 to 12 follow the one page."""
    script = f"app.launchURL('{address}/script', true); this.submitForm('{address}/form'); this.getURL('{address}/geturl');"
    picture = _stream(b"", f"/Type /XObject /Subtype /Image /Width 8 /Height 8 /ColorSpace /DeviceRGB /BitsPerComponent 8 "
                           f"/F << /FS /URL /F ({address}/picture.png) >> ")
    return pdf_pages(
        content=_TEXT + " q 100 0 0 100 72 500 cm /Im1 Do Q",
        pictures="/Im1 10 0 R",
        catalog_extra="/OpenAction 6 0 R /AcroForm << /Fields [] /NeedAppearances true >> /Names << /JavaScript 8 0 R >> ",
        page_extra="/AA << /O 7 0 R >> /Annots [9 0 R] ",
        more=[
            f"<< /S /JavaScript /JS ({script}) /Next [11 0 R 12 0 R] >>",              # 6: run on opening
            f"<< /S /URI /URI ({address}/page-open) >>",                               # 7: page opened
            "<< /Names [(a) 6 0 R] >>",                                                 # 8: document scripts
            "<< /Type /Annot /Subtype /Link /Rect [0 0 612 792] /A 7 0 R >>",           # 9: a link over the page
            picture,                                                                    # 10: picture kept outside
            "<< /S /Launch /F (cmd.exe) /Win << /F (cmd.exe) /P (/c echo hello) >> >>", # 11: start a program
            f"<< /S /GoToR /F << /FS /URL /F ({address}/other.pdf) >> /D [0 /Fit] >>",  # 12: open another file
        ])


def pdf_locked():
    """Locked with a password (any password: we never ask for one)."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_pages())))
    writer.encrypt(user_password="secret", owner_password="owner", algorithm="RC4-128")  # made-up test password
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def pdf_damaged():
    return b"%PDF-1.7\n" + bytes(range(256)) * 40


def pdf_without_pages():
    return _pdf(["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [] /Count 0 >>"])


def pdf_page_tree_that_loops():
    """The list of pages contains itself, which a careless reader follows for ever."""
    return _pdf(["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [2 0 R 3 0 R] /Count 2 >>",
                 "<< /Type /Pages /Parent 2 0 R /Kids [2 0 R] /Count 1 >>"])


def pdf_giant_page():
    """A page of 5 by 5 metres (the largest a PDF allows): at 150 dots per inch it would take 2.7 GB of memory."""
    return pdf_pages(size=(14400, 14400))


def pdf_picture_bomb(side=20000):
    """A small file whose one picture, unpacked, is 20000 by 20000 pixels: 1.2 GB, more than a program may use."""
    row = bytes(side * 3)
    packer = zlib.compressobj(9)
    data = b"".join(packer.compress(row) for _ in range(side)) + packer.flush()
    picture = _stream(data, f"/Type /XObject /Subtype /Image /Width {side} /Height {side} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode ")
    return pdf_pages(content="q 612 0 0 792 0 0 cm /Im1 Do Q", pictures="/Im1 6 0 R", more=[picture])


# ---- Files full of hidden things, for cleaning. Every name and word in them is made up. ----

W_MAIN = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CODE_AS_TEXT = 'Sub AutoOpen(): Shell "cmd /c echo hi" End Sub'  # code written as text: cleaning must leave it alone
_CT = "application/vnd.openxmlformats-officedocument"


def _override(part, content_type):
    return lambda xml: xml.replace("</Types>", f'<Override PartName="/{part}" ContentType="{content_type}"/></Types>')


def _both(*changes):
    def run(xml):
        for change in changes:
            xml = change(xml)
        return xml
    return run


def docx_full_of_hidden_things(template_address="http://example.invalid/t.dotm"):
    """A Word file with one of every kind of hidden content that cleaning knows."""
    body = (
        '<w:p><w:commentRangeStart w:id="0"/><w:r><w:t>COMMENTED-TEXT</w:t></w:r><w:commentRangeEnd w:id="0"/>'
        '<w:r><w:commentReference w:id="0"/></w:r></w:p>'
        '<w:p><w:ins w:id="1" w:author="B. Person" w:date="2026-01-01T00:00:00Z"><w:r><w:t>INSERTED-TEXT</w:t></w:r></w:ins>'
        '<w:del w:id="2" w:author="B. Person" w:date="2026-01-01T00:00:00Z"><w:r><w:delText>DELETED-SECRET</w:delText></w:r></w:del></w:p>'
        '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>HIDDEN-SECRET</w:t></w:r><w:r><w:t>SHOWN-TEXT</w:t></w:r></w:p>'
        f'<w:p><w:r><w:t xml:space="preserve">{CODE_AS_TEXT.replace(chr(34), "&quot;")}</w:t></w:r></w:p>'
        '<w:p><w:r><w:object><o:OLEObject Type="Embed" ProgID="Excel.Sheet.12" ShapeID="s1" DrawAspect="Content" ObjectID="o1" r:id="rIdOle"/></w:object></w:r></w:p>'
    )
    comments = (f'<?xml version="1.0" encoding="UTF-8"?><w:comments xmlns:w="{W_MAIN}"><w:comment w:id="0" w:author="C. Person" w:initials="CP">'
                '<w:p><w:r><w:t>COMMENT-SECRET</w:t></w:r></w:p></w:comment></w:comments>')
    custom = ('<?xml version="1.0" encoding="UTF-8"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
              'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" '
              'pid="2" name="Client"><vt:lpwstr>CUSTOM-SECRET</vt:lpwstr></property></Properties>')
    rel = lambda rid, kind, target, extra="": f'<Relationship Id="{rid}" Type="{R}/{kind}" Target="{target}"{extra}/>'
    return rebuild("sample-letter.docx", {
        "word/document.xml": _in_body(body),
        "word/_rels/document.xml.rels": _add_relationship(
            rel("rIdCom", "comments", "comments.xml") + rel("rIdOle", "oleObject", "embeddings/oleObject1.bin")
            + '<Relationship Id="rIdVba" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="vbaProject.bin"/>'),
        "word/settings.xml": lambda xml: xml.replace("</w:settings>", f'<w:attachedTemplate xmlns:r="{R}" r:id="rIdT"/>'
                                                     '<w:docVars><w:docVar w:name="client" w:val="DOCVAR-SECRET"/></w:docVars></w:settings>'),
        "docProps/core.xml": lambda xml: xml.replace("<dc:creator></dc:creator>", "<dc:creator>AUTHOR-SECRET</dc:creator>")
                                            .replace("<cp:lastModifiedBy></cp:lastModifiedBy>", "<cp:lastModifiedBy>EDITOR-SECRET</cp:lastModifiedBy>"),
        "docProps/app.xml": lambda xml: xml.replace("</Properties>", "<Company>COMPANY-SECRET</Company></Properties>"),
        "_rels/.rels": _add_relationship(
            '<Relationship Id="rIdThumb" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="docProps/thumbnail.png"/>'
            + rel("rIdCustom", "custom-properties", "docProps/custom.xml")),
        "[Content_Types].xml": _both(
            lambda xml: xml.replace(f"{_CT}.wordprocessingml.document.main+xml", "application/vnd.ms-word.document.macroEnabled.main+xml"),
            lambda xml: xml.replace("<Default Extension=\"png\"", '<Default Extension="bin" ContentType="application/vnd.openxmlformats-officedocument.oleObject"/><Default Extension="png"'),
            _override("word/comments.xml", f"{_CT}.wordprocessingml.comments+xml"),
            _override("docProps/custom.xml", f"{_CT}.custom-properties+xml"),
            _override("word/vbaProject.bin", "application/vnd.ms-office.vbaProject")),
    }, {
        "word/comments.xml": comments,
        "word/embeddings/oleObject1.bin": b"ATTACHED-SECRET" * 10,
        "word/vbaProject.bin": b"MACRO-SECRET" * 10,
        "word/_rels/settings.xml.rels": ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                         + _relationship("rIdT", "attachedTemplate", template_address) + "</Relationships>"),
        "docProps/thumbnail.png": red_square(16),
        "docProps/custom.xml": custom,
    })


def pptx_full_of_hidden_things():
    """A PowerPoint file with a hidden slide, speaker notes, a comment, an attached object and a preview."""
    notes = ('<?xml version="1.0" encoding="UTF-8"?><p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
             'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/>'
             '<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="n"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
             '<p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>NOTES-SECRET</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>')
    comments = ('<?xml version="1.0" encoding="UTF-8"?><p:cmLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                '<p:cm authorId="0" dt="2026-01-01T00:00:00" idx="1"><p:pos x="10" y="10"/><p:text>COMMENT-SECRET</p:text></p:cm></p:cmLst>')
    authors = ('<?xml version="1.0" encoding="UTF-8"?><p:cmAuthorLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
               '<p:cmAuthor id="0" name="C. Person" initials="CP" lastIdx="1" clrIdx="0"/></p:cmAuthorLst>')
    frame = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="50" name="obj"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
             '<p:xfrm><a:off x="0" y="0"/><a:ext cx="100" cy="100"/></p:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">'
             '<p:oleObj progId="Excel.Sheet.12" r:id="rIdOle"><p:embed/></p:oleObj></a:graphicData></a:graphic></p:graphicFrame>')
    rel = lambda rid, kind, target: f'<Relationship Id="{rid}" Type="{R}/{kind}" Target="{target}"/>'
    return rebuild("sample-slides.pptx", {
        "ppt/slides/slide2.xml": lambda xml: xml.replace("<p:sld ", '<p:sld show="0" ', 1),
        "ppt/slides/slide1.xml": lambda xml: xml.replace("</p:spTree>", frame + "</p:spTree>"),
        "ppt/slides/_rels/slide1.xml.rels": _add_relationship(rel("rIdN", "notesSlide", "../notesSlides/notesSlide1.xml")
                                                               + rel("rIdC", "comments", "../comments/comment1.xml")
                                                               + rel("rIdOle", "package", "../embeddings/Sheet1.xlsx")),
        "ppt/_rels/presentation.xml.rels": _add_relationship(rel("rIdA", "commentAuthors", "commentAuthors.xml")),
        "docProps/core.xml": lambda xml: xml.replace("<dc:creator></dc:creator>", "<dc:creator>AUTHOR-SECRET</dc:creator>"),
        "_rels/.rels": _add_relationship('<Relationship Id="rIdThumb" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail" Target="docProps/thumbnail.png"/>'),
        "[Content_Types].xml": _both(
            _override("ppt/notesSlides/notesSlide1.xml", f"{_CT}.presentationml.notesSlide+xml"),
            _override("ppt/comments/comment1.xml", f"{_CT}.presentationml.comments+xml"),
            _override("ppt/commentAuthors.xml", f"{_CT}.presentationml.commentAuthors+xml"),
            _override("ppt/embeddings/Sheet1.xlsx", f"{_CT}.spreadsheetml.sheet")),
    }, {
        "ppt/notesSlides/notesSlide1.xml": notes,
        "ppt/comments/comment1.xml": comments,
        "ppt/commentAuthors.xml": authors,
        "ppt/embeddings/Sheet1.xlsx": b"ATTACHED-SECRET" * 10,
        "docProps/thumbnail.png": red_square(16),
    })


def docx_macro_under_another_name():
    """A macro stored as if it were a picture. Only its link type says what it is."""
    return rebuild("sample-letter.docx", {
        "word/_rels/document.xml.rels": _add_relationship(
            '<Relationship Id="rIdVba" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="media/picture.png"/>'),
    }, {"word/media/picture.png": b"MACRO-SECRET" * 10})


def docx_with_unused_part():
    """A part that nothing points to: Word never shows it, but it travels with the file."""
    return rebuild("sample-letter.docx", add={"word/notes-for-me.xml": '<?xml version="1.0"?><n>UNUSED-SECRET</n>', "extra/data.bin": b"UNUSED-SECRET"})


# ---- Pictures with hidden details. Every value is made up. ----

def _tiff_with_location():
    """EXIF data: a camera name and a GPS block (latitude "N")."""
    camera = b"CAMERA-SECRET\x00"
    ifd0 = struct.pack(">H", 2) + struct.pack(">HHII", 0x010F, 2, len(camera), 38) + struct.pack(">HHII", 0x8825, 4, 1, 52) + struct.pack(">I", 0)
    gps = struct.pack(">H", 1) + struct.pack(">HHI", 0x0001, 2, 2) + b"N\x00\x00\x00" + struct.pack(">I", 0)
    return b"MM\x00\x2a" + struct.pack(">I", 8) + ifd0 + camera + gps


def _jpeg_segment(marker, payload):
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


HIDDEN_FILE = b"PK\x03\x04" + b"HIDDEN-FILE-SECRET" * 20  # looks like the start of a zip after the end of the picture


def jpeg_full_of_details():
    plain = (SAMPLES / "sample-photo.jpg").read_bytes()
    extra = (_jpeg_segment(0xE1, b"Exif\x00\x00" + _tiff_with_location())
             + _jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta>XMP-SECRET</x:xmpmeta>")
             + _jpeg_segment(0xED, b"Photoshop 3.0\x00IPTC-SECRET")
             + _jpeg_segment(0xFE, b"COMMENT-SECRET")
             + _jpeg_segment(0xE9, b"UNKNOWN-SECRET"))
    return plain[:2] + extra + plain[2:] + HIDDEN_FILE


def _png_chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def png_full_of_details():
    plain = red_square(32)
    after_header = 8 + 25  # signature and IHDR
    extra = (_png_chunk(b"tEXt", b"Author\x00TEXT-SECRET") + _png_chunk(b"eXIf", _tiff_with_location())
             + _png_chunk(b"tIME", b"\x07\xea\x01\x01\x00\x00\x00") + _png_chunk(b"prVw", b"UNKNOWN-SECRET"))
    return plain[:after_header] + extra + plain[after_header:] + HIDDEN_FILE


def jpeg_with_padded_header():
    """The JFIF block, which is always kept, padded with extra bytes after its 14 bytes."""
    plain = (SAMPLES / "sample-photo.jpg").read_bytes()
    length = struct.unpack(">H", plain[4:6])[0]
    payload = plain[6:4 + length] + b"PADDED-SECRET"
    return plain[:2] + _jpeg_segment(0xE0, payload) + plain[4 + length:]


def png_with_padded_block():
    """A block of fixed size (pixel size, 9 bytes) made longer to carry text."""
    plain = red_square(32)
    return plain[:33] + _png_chunk(b"pHYs", struct.pack(">IIB", 2835, 2835, 1) + b"PADDED-SECRET") + plain[33:]


def pdf_full_of_hidden_things():
    """A PDF with one of every kind of hidden content that cleaning knows. Objects 6 to 19 follow the one page."""
    return pdf_pages(
        catalog_extra="/OpenAction 6 0 R /Names << /JavaScript 8 0 R /EmbeddedFiles 13 0 R >> /Metadata 14 0 R /AcroForm << /Fields [] /XFA 19 0 R >> ",
        page_extra="/AA << /O 7 0 R >> /Annots [9 0 R 10 0 R 11 0 R 12 0 R] /Thumb 15 0 R ",
        trailer_extra="/Info 16 0 R ",
        more=[
            "<< /S /JavaScript /JS (app.alert('SCRIPT-SECRET')) >>",                                        # 6
            "<< /S /JavaScript /JS (app.alert('PAGE-SCRIPT-SECRET')) >>",                                   # 7
            "<< /Names [(a) 6 0 R] >>",                                                                      # 8
            "<< /Type /Annot /Subtype /Link /Rect [0 0 10 10] /A << /S /Launch /F (cmd.exe) >> >>",          # 9
            "<< /Type /Annot /Subtype /Text /Rect [20 20 40 40] /T (COMMENT-AUTHOR-SECRET) /Contents (COMMENT-SECRET) >>",  # 10
            "<< /Type /Annot /Subtype /FileAttachment /Rect [50 50 60 60] /FS 17 0 R >>",                   # 11
            "<< /Type /Annot /Subtype /Link /Rect [70 70 90 90] /A << /S /URI /URI (https://example.org/) >> >>",  # 12
            "<< /Names [(notes.txt) 17 0 R] >>",                                                             # 13
            _stream("<x:xmpmeta>XMP-SECRET</x:xmpmeta>", "/Type /Metadata /Subtype /XML "),                  # 14
            _stream(b"THUMB-SECRET".ljust(48, b"\x00"), "/Width 4 /Height 4 /ColorSpace /DeviceRGB /BitsPerComponent 8 "),  # 15
            "<< /Author (AUTHOR-SECRET) /Title (TITLE-SECRET) >>",                                          # 16
            "<< /Type /Filespec /F (notes.txt) /EF << /F 18 0 R >> >>",                                     # 17
            _stream("ATTACHED-SECRET", "/Type /EmbeddedFile "),                                              # 18
            _stream("<xdp>XFA-SECRET</xdp>"),                                                                # 19
        ])


def pdf_with_earlier_version():
    """The page first said OLD-SECRET; a later version, added at the end, changed it. Readers show the new one."""
    base = pdf_pages(content="BT /F1 24 Tf 72 720 Td (OLD-SECRET) Tj ET")
    previous = int(base.rsplit(b"startxref", 1)[1].split()[0])
    update = b"5 0 obj\n" + _stream(_TEXT) + b"\nendobj\n"
    xref = len(base) + len(update)
    section = (f"xref\n0 1\n0000000000 65535 f \n5 1\n{len(base):010d} 00000 n \n"
               f"trailer\n<< /Size 6 /Root 1 0 R /Prev {previous} >>\nstartxref\n{xref}\n%%EOF\n").encode()
    return base + update + section


def png_page_with_text(folder):
    """A made-up page drawn as a PNG picture, with a text block (DETAILS-SECRET) added before its end."""
    from core import tools
    pdf = Path(folder) / "page.pdf"
    pdf.write_bytes(pdf_pages())
    tools.pdf_pages(pdf, folder, render=True, dpi=200)
    picture = (Path(folder) / "pages" / "page-001.png").read_bytes()
    return picture[:-12] + _png_chunk(b"tEXt", b"Comment\x00DETAILS-SECRET") + picture[-12:]


def png_too_large_to_read(side=30000):
    """A small file whose header says it is side x side pixels: a reader that draws it would need gigabytes."""
    header = struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(b"IDAT", zlib.compress(b"\x00" * 1000)) + _png_chunk(b"IEND", b"")


# Black out: made-up personal details. None of them belongs to anyone.
MADE_UP_ID = "1 1990 8 0012345 0 12"
MADE_UP_PHONE = "+250 788 000 111"
MADE_UP_EMAIL = "made.up@example.org"
MADE_UP_OTHER_PHONE = "0788 000 222"


def docx_with_personal_details():
    """The ID split over three pieces of formatting, the email also in a link and in the document details, a phone
    in the visible text, and a second phone the owner may keep."""
    def run(text, bold=False):
        return f'<w:r>{"<w:rPr><w:b/></w:rPr>" if bold else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'
    body = (
        "<w:p>" + run("ID: 1 1990 ") + run("8 00123", bold=True) + run("45 0 12, end.") + "</w:p>"
        f'<w:p>{run("Phone: " + MADE_UP_PHONE)}</w:p>'
        f'<w:p><w:hyperlink xmlns:r="{R}" r:id="rIdMail">{run("Write to " + MADE_UP_EMAIL)}</w:hyperlink></w:p>'
        f'<w:p>{run("Office: " + MADE_UP_OTHER_PHONE)}</w:p>'
    )
    mail = f'<Relationship Id="rIdMail" Type="{R}/hyperlink" Target="mailto:{MADE_UP_EMAIL}" TargetMode="External"/>'
    return rebuild("sample-letter.docx", {
        "word/document.xml": _in_body(body),
        "word/_rels/document.xml.rels": _add_relationship(mail),
        "docProps/core.xml": lambda xml: xml.replace("<dc:description></dc:description>", f"<dc:description>{MADE_UP_EMAIL}</dc:description>"),
    })


def pdf_with_personal_details():
    lines = [f"ID: {MADE_UP_ID}", f"Phone: {MADE_UP_PHONE}", f"Email: {MADE_UP_EMAIL}", f"Office: {MADE_UP_OTHER_PHONE}"]
    content = " ".join(f"BT /F1 14 Tf 72 {700 - 30 * i} Td ({line}) Tj ET" for i, line in enumerate(lines))
    return pdf_pages(content=content)
