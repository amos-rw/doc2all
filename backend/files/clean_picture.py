"""Looks for hidden details in a PNG or JPG picture, and cleans them (SR-15). A program of its own.

Started only through core/tools.py, with a time limit, a memory limit, a clean environment and a throwaway folder.
The picture is never decoded: it is read as a list of blocks, and the blocks that draw the picture are copied byte for
byte, so what shows does not change at all. It prints counts, never the details themselves.

    python -I clean_picture.py look  <file> <png|jpg>
    python -I clean_picture.py clean <file> <out file> <png|jpg> <groups to remove, comma separated>

The groups:
  active   blocks we do not know, and anything after the end of the picture (a whole file can hide there). Always removed
  author   camera, date, place and notes: EXIF (with its small preview), XMP, IPTC, comments, text blocks. The user chooses
"""
import json
import struct
import sys
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Blocks that draw the picture or set its colours and size: always kept.
PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT", b"bKGD", b"pHYs",
            b"hIST", b"sPLT", b"cICP", b"mDCV", b"cLLI", b"acTL", b"fcTL", b"fdAT"}
PNG_DETAILS = {b"tEXt", b"zTXt", b"iTXt", b"tIME", b"eXIf", b"caBX"}
# Blocks whose size is fixed: a longer one carries something else, so it goes (the header must be right).
PNG_SIZE = {b"IHDR": 13, b"IEND": 0, b"pHYs": 9, b"gAMA": 4, b"cHRM": 32, b"sRGB": 1, b"cICP": 4, b"cLLI": 8, b"mDCV": 24,
            b"acTL": 8, b"fcTL": 26}
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"
EXIF, XMP, XMP_MORE = b"Exif\x00", b"http://ns.adobe.com/xap/1.0/\x00", b"http://ns.adobe.com/xmp/extension/\x00"
GPS_TAG = 0x8825


class Damaged(Exception):
    pass


def _has_location(tiff):
    """Whether EXIF data points to a GPS block. Reads only the first list of tags."""
    try:
        order = {b"II": "<", b"MM": ">"}[tiff[:2]]
        start = struct.unpack(order + "I", tiff[4:8])[0]
        count = struct.unpack(order + "H", tiff[start:start + 2])[0]
        for i in range(min(count, 1000)):
            at = start + 2 + 12 * i
            if struct.unpack(order + "H", tiff[at:at + 2])[0] == GPS_TAG:
                return True
    except (KeyError, struct.error):
        pass
    return False


def png_blocks(data):
    """[(kind, bytes)] and what follows the end. kind: keep, details or unknown."""
    if not data.startswith(PNG_SIGNATURE):
        raise Damaged
    blocks, at, location = [], len(PNG_SIGNATURE), False
    while True:
        if at + 12 > len(data):
            raise Damaged
        length, name = struct.unpack(">I", data[at:at + 4])[0], data[at + 4:at + 8]
        end = at + 12 + length
        if end > len(data) or not name.isalpha() or (not blocks and name != b"IHDR"):
            raise Damaged
        if zlib.crc32(data[at + 4:end - 4]) != struct.unpack(">I", data[end - 4:end])[0]:
            raise Damaged
        if name in PNG_SIZE and length != PNG_SIZE[name]:
            if name == b"IHDR":
                raise Damaged
            blocks.append(("unknown", b""))  # counted, and left out
            if name == b"IEND":
                blocks.append(("keep", PNG_END))
                return blocks, data[end:], location
            at = end
            continue
        if name in PNG_KEEP:
            kind = "keep"
        elif name in PNG_DETAILS:
            kind = "details"
            location = location or (name == b"eXIf" and _has_location(data[at + 8:end - 4]))
        elif name[:1].isupper():
            raise Damaged  # a block the picture needs, which we do not know
        else:
            kind = "unknown"
        blocks.append((kind, data[at:end]))
        at = end
        if name == b"IEND":
            return blocks, data[at:], location


def _jpeg_kind(marker, payload):
    if marker == 0xFE:
        return "details"  # a comment
    if not 0xE0 <= marker <= 0xEF:
        return "keep"  # tables, frame, scan: they draw the picture
    number = marker - 0xE0
    if number == 0 and payload.startswith(b"JFIF\x00"):
        return "keep"
    if number == 0 and payload.startswith(b"JFXX\x00"):
        return "details"  # a small preview
    if number == 1 and payload.startswith((EXIF, XMP, XMP_MORE)):
        return "details"
    if number == 2 and payload.startswith(b"ICC_PROFILE\x00"):
        return "keep"  # the colours
    if number == 13 and payload.startswith(b"Photoshop 3.0\x00"):
        return "details"  # IPTC: names, places, captions
    if number == 14 and payload.startswith(b"Adobe"):
        return "keep"  # how to read the colours
    return "unknown"


def jpeg_blocks(data):
    if not data.startswith(b"\xff\xd8"):
        raise Damaged
    blocks, at, location, scanned = [("keep", b"\xff\xd8")], 2, False, False
    while True:
        if at + 2 > len(data) or data[at] != 0xFF:
            raise Damaged
        while at + 2 <= len(data) and data[at + 1] == 0xFF:  # fill bytes
            at += 1
        if at + 2 > len(data):
            raise Damaged
        marker = data[at + 1]
        if marker == 0xD9:
            if not scanned:
                raise Damaged
            blocks.append(("keep", b"\xff\xd9"))
            return blocks, data[at + 2:], location
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            blocks.append(("keep", data[at:at + 2]))
            at += 2
            continue
        if at + 4 > len(data):
            raise Damaged
        length = struct.unpack(">H", data[at + 2:at + 4])[0]
        end = at + 2 + length
        if length < 2 or end > len(data):
            raise Damaged
        payload = data[at + 4:end]
        if marker == 0xDA:  # start of the picture data, which runs to the next real marker
            scanned, look = True, end
            while True:
                found = data.find(b"\xff", look)
                if found < 0 or found + 1 >= len(data):
                    raise Damaged
                after = data[found + 1]
                if after == 0x00 or 0xD0 <= after <= 0xD7:
                    look = found + 2
                elif after == 0xFF:
                    look = found + 1
                else:
                    break
            blocks.append(("keep", data[at:found]))
            at = found
            continue
        kind = _jpeg_kind(marker, payload)
        if kind == "details" and payload.startswith(EXIF):
            location = location or _has_location(payload[6:])
        if marker == 0xE0 and kind == "keep":  # JFIF: 14 bytes, then perhaps a small preview, then nothing
            if len(payload) < 14:
                raise Damaged
            with_preview = 14 + payload[12] * payload[13] * 3
            if len(payload) > with_preview:
                blocks.append(("unknown", b""))  # padding: counted, and left out
            plain = _segment(0xE0, payload[:12] + b"\x00\x00")
            blocks.append(("preview", (plain, _segment(0xE0, payload[:with_preview]))) if with_preview > 14 else ("keep", plain))
        elif marker == 0xEE and kind == "keep" and len(payload) != 12:  # Adobe: always 12 bytes
            if len(payload) < 12:
                raise Damaged
            blocks += [("unknown", b""), ("keep", _segment(0xEE, payload[:12]))]
        else:
            blocks.append((kind, data[at:end]))
        at = end


def _segment(marker, payload):
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def read(path, kind):
    data = open(path, "rb").read()
    blocks, trailing, location = (png_blocks if kind == "png" else jpeg_blocks)(data)
    return data, blocks, trailing, location


SIZE_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _pixels(blocks, kind):
    """Width times height, from the header: how much memory a program that draws it would need."""
    for k, content in blocks:
        if k != "keep" or isinstance(content, tuple):
            continue
        if kind == "png" and content[4:8] == b"IHDR":
            width, height = struct.unpack(">II", content[8:16])
            return width * height
        if kind == "jpg" and len(content) >= 9 and content[1] in SIZE_MARKERS:
            height, width = struct.unpack(">HH", content[5:9])
            return width * height
    return 0


def look(path, kind):
    _data, blocks, trailing, location = read(path, kind)
    return {"unused": sum(1 for k, _b in blocks if k == "unknown"), "trailing": int(bool(trailing)),
            "photo_details": sum(1 for k, _b in blocks if k in ("details", "preview")), "location": int(location),
            "pixels": _pixels(blocks, kind)}


def clean(path, target, kind, remove):
    _data, blocks, _trailing, _location = read(path, kind)
    details = "author" not in remove
    parts = []
    for k, content in blocks:
        if k == "keep" or (k == "details" and details):
            parts.append(content)
        elif k == "preview":  # (without the preview, with it)
            parts.append(content[1] if details else content[0])
    with open(target, "wb") as out:
        out.write(PNG_SIGNATURE if kind == "png" else b"")
        out.write(b"".join(parts))


def main(arguments):
    if len(arguments) < 3 or arguments[0] not in ("look", "clean"):
        sys.exit(9)
    if arguments[0] == "look":
        print(json.dumps({"found": look(arguments[1], arguments[2])}))
        return
    source, target, kind = arguments[1], arguments[2], arguments[3]
    remove = set(arguments[4].split(",")) if len(arguments) > 4 and arguments[4] else set()
    before = look(source, kind)
    clean(source, target, kind, remove)
    print(json.dumps({"before": before, "after": look(target, kind), "blocked": {}}))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception:  # Damaged, or anything else the file does: nothing from it is printed
        sys.exit(2)
