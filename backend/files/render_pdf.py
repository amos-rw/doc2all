"""Draws the pages of a PDF as PNG pictures. A program of its own: the server never opens a PDF itself.

Started only through core/tools.py, which gives it a time limit, a memory limit, a clean environment and a throwaway
folder. It uses PDFium (pypdfium2), without its form and script support: nothing inside the PDF runs, and PDFium
fetches nothing from outside. It imports nothing from Django and reads no settings.

    python -I render_pdf.py check  <file.pdf> <most pages>
    python -I render_pdf.py render <file.pdf> <most pages> <out folder> <dots per inch> <most pixels per page> <most bytes in all>

The exit code says what happened; the server turns it into words. Nothing from the file is printed.
"""
import struct
import sys
import zlib
from pathlib import Path

OK, DAMAGED, LOCKED, TOO_LONG, NO_PAGES, TOO_LARGE, WRONG_USE = 0, 2, 3, 4, 5, 6, 9


def _open(path):
    import pypdfium2 as pdfium

    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as error:
        sys.exit(LOCKED if "password" in str(error).lower() else DAMAGED)


def _png(width, height, rows):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    raw = b"".join(b"\x00" + row for row in rows)  # filter 0 on every row
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def render(document, folder, dpi, most_pixels, most_bytes):
    folder.mkdir(parents=True, exist_ok=True)
    written = 0
    for number in range(len(document)):
        page = document[number]
        width, height = page.get_size()  # in points, 72 to the inch
        scale = dpi / 72
        if width * height * scale * scale > most_pixels:  # a giant page is drawn smaller, never larger than the limit
            scale = (most_pixels / (width * height)) ** 0.5 * 0.995  # room for rounding up to whole pixels
        bitmap = page.render(scale=scale, rev_byteorder=True, may_draw_forms=False)  # RGB, 3 bytes a pixel
        w, h, stride = bitmap.width, bitmap.height, bitmap.stride
        if w < 1 or h < 1:
            sys.exit(DAMAGED)
        buffer = bytes(bitmap.buffer)
        rows = (buffer[y * stride: y * stride + w * 3] for y in range(h))
        picture = _png(w, h, rows)
        written += len(picture)
        if written > most_bytes:  # pages that do not pack small (noise) would fill the disk
            sys.exit(TOO_LARGE)
        (folder / f"page-{number + 1:03d}.png").write_bytes(picture)
        bitmap.close()
        page.close()


def main(arguments):
    if len(arguments) < 3 or arguments[0] not in ("check", "render"):
        sys.exit(WRONG_USE)
    document = _open(arguments[1])
    pages = len(document)
    if pages < 1:
        sys.exit(NO_PAGES)
    if pages > int(arguments[2]):
        sys.exit(TOO_LONG)
    for number in range(pages):  # the stated count is not enough: every page must really be there
        document[number].close()
    if arguments[0] == "render":
        render(document, Path(arguments[3]), int(arguments[4]), int(arguments[5]), int(arguments[6]))
    print(pages)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception:  # anything the file does to PDFium ends here, with no details printed
        sys.exit(DAMAGED)
