"""Security tests of upload and convert. Each class names the abuse cases (AC) it tries, from report section 3.6."""
import io
import os
import re
import struct
import sys
import time
import zipfile
import zlib
from datetime import timedelta
from pathlib import Path
from unittest import mock, skipUnless
from xml.dom import minidom

from django.test import Client, SimpleTestCase, override_settings
from django.utils import timezone
from pypdf import PdfReader

from accounts.testing import sign_in
from core import audit, tools
from core.models import AuditLine

from . import attacks, neutralize, timer, work
from .models import Job, StoredFile
from .tests import SAMPLES, FilesCase

HAS_OFFICE = tools.find("libreoffice") is not None


class LookInsideTests(FilesCase):
    """AC-03 a file that is not what its name says, AC-05 a bomb."""

    def refused(self, content, words, name="a.docx"):
        response = self.upload(name, content)
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(words, response.json()["message"])
        self.assertEqual(StoredFile.objects.count(), 0)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_the_samples_are_accepted(self):
        for name in ("sample-letter.docx", "sample-slides.pptx"):
            self.assertIn("id", self.sample(name))

    def test_another_kind_of_document_with_a_word_name(self):
        self.refused(attacks.odt_renamed(), "something else")

    def test_a_powerpoint_with_a_word_name(self):
        self.refused((SAMPLES / "sample-slides.pptx").read_bytes(), "something else")

    def test_a_large_bomb(self):
        self.refused(attacks.docx_bomb(600), "grows far too much")

    def test_a_small_file_that_grows_more_than_100_times(self):
        self.refused(attacks.docx_bomb(20), "grows far too much")

    @override_settings(MAX_EXPANDED_BYTES=1000)
    def test_the_total_size_limit(self):
        self.refused((SAMPLES / "sample-letter.docx").read_bytes(), "grows far too much")

    def test_too_many_parts(self):
        extra = {f"word/extra{i}.txt": b"x" for i in range(2001)}
        self.refused(attacks.rebuild("sample-letter.docx", add=extra), "too many parts")

    def test_xml_that_declares_its_own_entities(self):
        for coding in ("utf-8", "utf-16"):
            with self.subTest(coding):
                evil = f'<?xml version="1.0" encoding="{coding}"?><!DOCTYPE a [<!ENTITY b "bbbb">]><a>&b;</a>'.encode(coding)
                self.refused(attacks.rebuild("sample-letter.docx", add={"word/extra.xml": evil}), "does not open")

    def test_a_damaged_package(self):
        self.refused(b"PK\x03\x04" + bytes(range(256)) * 4, "damaged")

    @override_settings(MAX_PAGES=1)
    def test_too_many_slides(self):
        self.refused((SAMPLES / "sample-slides.pptx").read_bytes(), "slides", "a.pptx")


class SafeCopyTests(SimpleTestCase):
    """AC-06: the copy that is opened holds no macros and nothing that can reach outside."""

    def copy_of(self, content, kind="docx"):
        target = io.BytesIO()
        removed = neutralize.safe_copy(io.BytesIO(content), target, kind)
        return removed, zipfile.ZipFile(target)

    def targets(self, package):
        for name in package.namelist():
            if name.endswith(".rels"):
                for relation in minidom.parseString(package.read(name)).getElementsByTagName("Relationship"):
                    yield relation.getAttribute("Type").rsplit("/", 1)[-1], relation.getAttribute("Target")

    def test_outside_links_are_blocked(self):
        for kind, content in (("docx", attacks.docx_with_outside_picture("http://example.invalid/a.png")),
                              ("docx", attacks.docx_with_outside_picture("file:///C:/secret.png")),
                              ("docx", attacks.docx_with_outside_picture("\\\\server\\share\\a.png")),
                              ("docx", attacks.docx_with_outside_template("http://example.invalid/t.dotx")),
                              ("pptx", attacks.pptx_with_outside_picture("http://example.invalid/a.png"))):
            removed, package = self.copy_of(content, kind)
            self.assertEqual(removed["outside_link"], 1)
            joined = " ".join(target for _kind, target in self.targets(package))
            for word in ("example.invalid", "secret", "server"):
                self.assertNotIn(word, joined)

    def test_a_link_the_reader_may_click_stays(self):
        content = attacks.rebuild("sample-letter.docx", {"word/_rels/document.xml.rels": attacks._add_relationship(
            attacks._relationship("rIdWeb", "hyperlink", "https://example.com/"))})
        removed, package = self.copy_of(content)
        self.assertEqual(removed["outside_link"], 0)
        self.assertIn(("hyperlink", "https://example.com/"), list(self.targets(package)))

    def test_macros_are_left_out(self):
        content = attacks.rebuild("sample-letter.docx", add={"word/vbaProject.bin": b"macro", "word/activeX/a.bin": b"x"})
        removed, package = self.copy_of(content)
        self.assertEqual(removed["macro"], 2)
        self.assertFalse([n for n in package.namelist() if "vba" in n.lower() or "activex" in n.lower()])

    def test_fetching_fields_are_emptied_also_when_cut_into_pieces(self):
        for instruction in ('INCLUDETEXT "C:/secret.txt"', "includepicture http://example.invalid/a.png", "DDEAUTO cmd x"):
            for split in (False, True):
                with self.subTest(instruction, split=split):
                    removed, package = self.copy_of(attacks.docx_with_field(instruction, split))
                    self.assertEqual(removed["outside_field"], 1)
                    body = package.read("word/document.xml").decode()
                    self.assertNotIn("secret", body)
                    self.assertNotIn("example.invalid", body)
                    self.assertIn("saved text", body)

    def test_an_ordinary_file_is_not_changed(self):
        content = (SAMPLES / "sample-letter.docx").read_bytes()
        removed, package = self.copy_of(content)
        self.assertEqual(set(removed.values()), {0})
        with zipfile.ZipFile(io.BytesIO(content)) as original:
            self.assertTrue(all(package.read(n) == original.read(n) for n in original.namelist()))


@skipUnless(HAS_OFFICE, "LibreOffice is not installed")
class OutsideReachTests(FilesCase):
    """AC-06: opening a trick file reaches nothing outside it."""

    def converted(self, name, content):
        job = self.convert(self.upload(name, content).json()["id"]).json()["id"]
        report = self.client.get(f"/api/jobs/{job}/report").json()
        self.assertEqual(report["outcome"], "converted", report)
        pdf = b"".join(self.client.get(f"/api/files/{report['resultId']}/download").streaming_content)
        return report, PdfReader(io.BytesIO(pdf))

    def test_nothing_is_fetched_and_the_report_says_so(self):
        with attacks.listener() as (address, seen):
            for name, content in (("a.docx", attacks.docx_with_outside_picture(address + "/picture.png")),
                                  ("b.docx", attacks.docx_with_outside_template(address + "/template.dotx")),
                                  ("c.pptx", attacks.pptx_with_outside_picture(address + "/slide.png"))):
                report, _pdf = self.converted(name, content)
                self.assertIn("Outside links blocked: 1", [f["title"] for f in report["findings"]])
        self.assertEqual(seen, [])

    def test_libreoffice_alone_also_fetches_nothing(self):
        """The second wall: even without our safe copy, the settings stop it."""
        with attacks.listener() as (address, seen):
            (self.folder / "a.docx").write_bytes(attacks.docx_with_outside_picture(address + "/picture.png"))
            tools.office_convert(self.folder / "a.docx", "pdf", self.folder)
        self.assertEqual(seen, [])

    def test_files_on_the_server_do_not_reach_the_pdf(self):
        secret = self.folder.parent / f"{self.folder.name}-secret.txt"
        secret.write_text("CANARY-5521", encoding="ascii")
        self.addCleanup(secret.unlink)
        _report, pdf = self.converted("a.docx", attacks.docx_with_field(f"INCLUDETEXT {secret.as_posix()}"))
        self.assertNotIn("CANARY", "".join(page.extract_text() for page in pdf.pages))

    @override_settings(MAX_PAGES=2)
    def test_a_document_over_the_page_limit_gives_nothing(self):
        job = self.convert(self.upload("long.docx", attacks.docx_with_pages(3)).json()["id"]).json()["id"]
        report = self.client.get(f"/api/jobs/{job}/report").json()
        self.assertEqual((report["outcome"], report["resultId"]), ("failed", None))
        self.assertIn("longer than 100 pages", report["findings"][0]["title"])


class PdfTests(FilesCase):
    """PDF to images. AC-03 and AC-05 at upload; AC-05 and AC-06 while the pages are drawn."""

    def refused(self, content, words):
        response = self.upload("a.pdf", content)
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(words, response.json()["message"])
        self.assertEqual(StoredFile.objects.count(), 0)
        self.assertEqual(list(self.folder.iterdir()), [])

    def images(self, content):
        """Converts; returns (report, list of (page name, width, height))."""
        job = self.convert(self.upload("a.pdf", content).json()["id"]).json()["id"]
        report = self.client.get(f"/api/jobs/{job}/report").json()
        if report["outcome"] != "converted":
            return report, []
        download = self.client.get(f"/api/files/{report['resultId']}/download")
        self.assertEqual(download["Content-Type"], "application/zip")
        self.assertIn("a-pages.zip", download["Content-Disposition"])
        pages = []
        with zipfile.ZipFile(io.BytesIO(b"".join(download.streaming_content))) as box:
            for name in box.namelist():
                picture = box.read(name)
                self.assertTrue(picture.startswith(b"\x89PNG"))
                pages.append((name, int.from_bytes(picture[16:20], "big"), int.from_bytes(picture[20:24], "big")))
        return report, pages

    def test_a_pdf_becomes_one_picture_per_page(self):
        report, pages = self.images(attacks.pdf_pages(3))
        self.assertEqual([name for name, _w, _h in pages], ["page-001.png", "page-002.png", "page-003.png"])
        self.assertAlmostEqual(pages[0][1], 1275, delta=1)  # a US letter page at 150 dots per inch
        self.assertAlmostEqual(pages[0][2], 1650, delta=1)
        titles = [f["title"] for f in report["findings"]]
        self.assertIn("Pages saved as images: 3", titles)
        self.assertIn("Only what shows on the page was kept", titles)

    def test_locked_damaged_empty_and_looping_are_refused_at_upload(self):
        for label, content, words in (("locked", attacks.pdf_locked(), "locked with a password"),
                                      ("damaged", attacks.pdf_damaged(), "damaged"),
                                      ("no pages", attacks.pdf_without_pages(), "damaged"),
                                      ("pages that loop", attacks.pdf_page_tree_that_loops(), "damaged")):
            with self.subTest(label):
                self.refused(content, words)

    def test_over_100_pages_is_refused_at_upload(self):
        self.refused(attacks.pdf_pages(101), "more than 100 pages")

    def test_scripts_links_programs_and_outside_pictures_reach_nothing(self):
        with attacks.listener() as (address, seen):
            report, pages = self.images(attacks.pdf_reaching_out(address))
            time.sleep(1)  # anything late would still arrive
        self.assertEqual(report["outcome"], "converted")
        self.assertEqual(len(pages), 1)
        self.assertEqual(seen, [])

    def test_a_giant_page_is_drawn_smaller(self):
        _report, pages = self.images(attacks.pdf_giant_page())
        _name, width, height = pages[0]
        self.assertLessEqual(width * height, tools.PDF_MOST_PIXELS)

    def test_a_picture_bomb_stays_within_the_limits(self):
        started = time.monotonic()
        report, pages = self.images(attacks.pdf_picture_bomb())
        self.assertIn(report["outcome"], ("converted", "failed"))  # either way, the server is not harmed
        self.assertLess(time.monotonic() - started, 60)

    def test_pictures_too_large_in_all_give_nothing(self):
        with mock.patch.object(tools, "PDF_MOST_BYTES", 50_000):
            report, _pages = self.images(attacks.pdf_pages(20))
        self.assertEqual((report["outcome"], report["resultId"]), ("failed", None))
        self.assertIn("too large", report["findings"][0]["title"])

    def test_the_pdf_is_never_opened_by_the_server_itself(self):
        """Only the separate program opens it: PDFium is never loaded into the server."""
        self.images(attacks.pdf_pages())
        self.assertNotIn("pypdfium2", sys.modules)


SECRETS = re.compile(rb"[A-Z]+-SECRET")


class CleanTests(FilesCase):
    """SR-15 cleaning, AC-06 and AC-12: what runs by itself always goes; the user chooses the rest; nothing found is saved."""

    def check(self, name, content):
        file = self.upload(name, content).json()
        return file, self.client.get(f"/api/files/{file['id']}/check")

    def cleaned(self, name, content, keep=(), actions=("clean",)):
        file = self.upload(name, content).json()
        self.assertIn("id", file, file)
        job = self.client.post("/api/jobs", {"fileId": file["id"], "actions": list(actions), "keep": list(keep)}, content_type="application/json").json()
        self.assertIn("id", job, job)
        job = job["id"]
        report = self.client.get(f"/api/jobs/{job}/report").json()
        if not report["resultId"]:
            return report, None, b""
        download = self.client.get(f"/api/files/{report['resultId']}/download")
        body = b"".join(download.streaming_content)
        if body.startswith(b"PK"):
            with zipfile.ZipFile(io.BytesIO(body)) as package:
                body = b"".join(package.read(n) for n in package.namelist())
        return report, download, body

    def titles(self, report):
        return [f["title"] for f in report["findings"]]

    def test_the_check_lists_counts_and_never_the_values(self):
        _file, response = self.check("a.docx", attacks.docx_full_of_hidden_things())
        self.assertEqual(response.status_code, 200, response.content)
        groups = {g["key"]: g for g in response.json()["groups"]}
        self.assertEqual(list(groups), ["active", "attached", "author", "history", "comments", "hidden", "previews"])
        self.assertEqual(groups["active"]["rule"], "always")
        self.assertEqual(groups["active"]["detail"], "1 macro or control, 1 outside link")
        self.assertEqual(groups["attached"]["rule"], "keepable")
        self.assertFalse(groups["comments"]["remove"])  # comments are kept unless the user says otherwise
        self.assertNotRegex(response.content, SECRETS)
        self.assertNotIn(b"Person", response.content)
        self.assertEqual(Job.objects.count(), 0)  # nothing found is saved
        self.assertTrue(AuditLine.objects.filter(action="Check file").exists())

    def test_a_plain_file_shows_only_the_dangerous_group(self):
        _file, response = self.check("a.docx", (SAMPLES / "sample-letter.docx").read_bytes())
        self.assertEqual(response.json()["groups"], [{"key": "active", "rule": "always", "title": "Runs by itself or reaches outside",
                                                      "detail": "None found", "remove": True}])

    def test_everything_removed_and_what_shows_is_untouched(self):
        report, download, body = self.cleaned("letter.docx", attacks.docx_full_of_hidden_things())
        self.assertEqual(report["outcome"], "clear", report)
        self.assertIn("letter-clean.docx", download["Content-Disposition"])
        self.assertNotRegex(body, SECRETS)
        for shown in (b"SHOWN-TEXT", b"INSERTED-TEXT", b"COMMENTED-TEXT", attacks.CODE_AS_TEXT.replace('"', "&quot;").encode()):
            self.assertIn(shown, body)  # tracked insertions are accepted; code written as text is never changed
        titles = self.titles(report)
        for line in ("Macros left out: 1", "Outside links blocked: 1", "Attached files and objects removed: 1", "Names and other stored details removed: 5",
                     "Tracked changes removed: 2", "Comments removed: 1", "Hidden text removed: 1", "Preview pictures removed: 1", "Scanned again"):
            self.assertIn(line, titles)

    def test_asking_to_keep_what_runs_by_itself_changes_nothing(self):
        report, _download, body = self.cleaned("a.docx", attacks.docx_full_of_hidden_things(), keep=["active", "comments"])
        self.assertNotIn(b"MACRO-SECRET", body)
        self.assertNotIn(b"example.invalid", body)
        self.assertIn(b"COMMENT-SECRET", body)  # what the user may keep, stays
        self.assertIn("Comments kept: 1", self.titles(report))
        self.assertEqual(report["outcome"], "clear")

    def test_a_macro_under_another_name_is_found_and_removed(self):
        _file, response = self.check("a.docx", attacks.docx_macro_under_another_name())
        self.assertEqual(response.json()["groups"][0]["detail"], "1 macro or control")
        report, _download, body = self.cleaned("a.docx", attacks.docx_macro_under_another_name())
        self.assertNotIn(b"MACRO-SECRET", body)
        self.assertIn("Macros left out: 1", self.titles(report))

    def test_parts_that_nothing_uses_are_always_removed(self):
        report, _download, body = self.cleaned("a.docx", attacks.docx_with_unused_part(), keep=["attached", "author", "history", "comments", "hidden", "previews"])
        self.assertNotIn(b"UNUSED-SECRET", body)
        self.assertIn("Unknown or unused parts removed: 2", self.titles(report))

    def test_text_hidden_by_a_style_is_found(self):
        style = '<w:style w:type="character" w:styleId="Quiet"><w:name w:val="Quiet"/><w:rPr><w:vanish/></w:rPr></w:style>'
        content = attacks.rebuild("sample-letter.docx", {
            "word/styles.xml": lambda xml: xml.replace("</w:styles>", style + "</w:styles>"),
            "word/document.xml": lambda xml: xml.replace("<w:body>", '<w:body><w:p><w:r><w:rPr><w:rStyle w:val="Quiet"/></w:rPr><w:t>STYLED-SECRET</w:t></w:r></w:p>')})
        report, _download, body = self.cleaned("a.docx", content)
        self.assertNotIn(b"STYLED-SECRET", body)
        self.assertIn("Hidden text removed: 1", self.titles(report))

    def test_keeping_attached_objects_is_never_all_clear(self):
        report, _download, body = self.cleaned("a.docx", attacks.docx_full_of_hidden_things(), keep=["attached"])
        self.assertIn(b"ATTACHED-SECRET", body)
        self.assertEqual(report["outcome"], "kept")
        kept = next(f for f in report["findings"] if f["title"].startswith("Attached files and objects kept"))
        self.assertFalse(kept["ok"])

    def test_powerpoint_hidden_slides_notes_comments_and_objects(self):
        report, _download, body = self.cleaned("slides.pptx", attacks.pptx_full_of_hidden_things())
        self.assertEqual(report["outcome"], "clear", report)
        self.assertNotRegex(body, SECRETS)
        for line in ("Hidden slides removed: 1", "Speaker notes removed: 1", "Comments removed: 1", "Attached files and objects removed: 1"):
            self.assertIn(line, self.titles(report))

    @skipUnless(HAS_OFFICE, "LibreOffice is not installed")
    def test_clean_then_convert_makes_the_pdf_from_the_clean_copy(self):
        report, download, _body = self.cleaned("a.docx", attacks.docx_full_of_hidden_things(), actions=["convert", "clean"])
        self.assertEqual(report["outcome"], "clear", report)
        self.assertEqual(report["actions"], ["clean", "convert"])
        self.assertIn("a.pdf", download["Content-Disposition"])
        pdf = PdfReader(io.BytesIO(b"".join(self.client.get(f"/api/files/{report['resultId']}/download").streaming_content)))
        text = "".join(page.extract_text() for page in pdf.pages)
        self.assertIn("SHOWN-TEXT", text)
        self.assertNotRegex(text.encode(), SECRETS)
        self.assertNotIn("AUTHOR-SECRET", str(pdf.metadata))
        self.assertEqual(self.client.get("/api/history").json()["items"][0]["did"], "Clean, convert")

    def test_when_something_is_still_there_nothing_is_given_back(self):
        found = dict.fromkeys(work.GROUP_OF, 0)
        result = {"before": {**found, "macro": 1}, "after": {**found, "macro": 1}, "blocked": {}}
        with mock.patch.object(tools, "clean_file", return_value=result):
            report, _download, _body = self.cleaned("a.docx", (SAMPLES / "sample-letter.docx").read_bytes())
        self.assertEqual((report["outcome"], report["resultId"]), ("alert", None))
        self.assertIn("Scanned again: something is still there", self.titles(report))

    def test_broken_xml_inside_is_refused_without_details(self):
        broken = attacks.rebuild("sample-letter.docx", {"word/document.xml": lambda xml: xml.replace("</w:body>", "<w:p>SECRET-TEXT</w:body>")})
        _file, response = self.check("a.docx", broken)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(b"SECRET-TEXT", response.content)
        report, _download, _body = self.cleaned("b.docx", broken)
        self.assertEqual((report["outcome"], report["findings"][0]["title"]), ("failed", "This file could not be cleaned"))

    def test_bad_requests(self):
        file = self.upload("a.docx", (SAMPLES / "sample-letter.docx").read_bytes()).json()
        for keep in ("attached", [1, 2], ["x"] * 21):
            response = self.client.post("/api/jobs", {"fileId": file["id"], "actions": ["clean"], "keep": keep}, content_type="application/json")
            self.assertEqual(response.status_code, 400, keep)
        self.assertEqual(self.client.get("/api/files/unknown/check").status_code, 404)

    @override_settings(CHECKS_PER_HOUR=2)
    def test_checks_in_an_hour(self):
        file = self.upload("a.docx", (SAMPLES / "sample-letter.docx").read_bytes()).json()
        codes = [self.client.get(f"/api/files/{file['id']}/check").status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])


class PictureCleanTests(FilesCase):
    """SR-15 for pictures: hidden data always goes, camera details are the user's choice, the picture never changes."""

    cleaned = CleanTests.cleaned
    check = CleanTests.check
    titles = CleanTests.titles

    def test_the_check_says_what_is_there_and_never_the_values(self):
        for name, content in (("a.jpg", attacks.jpeg_full_of_details()), ("a.png", attacks.png_full_of_details())):
            with self.subTest(name):
                _file, response = self.check(name, content)
                groups = response.json()["groups"]
                self.assertEqual([g["key"] for g in groups], ["active", "author"])
                self.assertEqual(groups[0]["detail"], "1 unknown block, data after the end of the picture")
                self.assertIn("with a location", groups[1]["detail"])
                self.assertNotRegex(response.content, SECRETS)

    def test_everything_hidden_goes_and_the_picture_is_the_same(self):
        report, download, body = self.cleaned("photo.jpg", attacks.jpeg_full_of_details())
        self.assertEqual(report["outcome"], "clear", report)
        self.assertEqual(download["Content-Type"], "image/jpeg")
        self.assertIn("photo-clean.jpg", download["Content-Disposition"])
        self.assertEqual(body, (SAMPLES / "sample-photo.jpg").read_bytes())  # byte for byte the picture it was
        titles = self.titles(report)
        for line in ("Camera, date, place and notes removed: 4", "Unknown or unused parts removed: 1", "Data hidden after the picture removed", "Scanned again"):
            self.assertIn(line, titles)

    def test_details_stay_only_when_kept_and_hidden_data_goes_anyway(self):
        report, _download, body = self.cleaned("a.png", attacks.png_full_of_details(), keep=["author", "active"])
        self.assertIn(b"CAMERA-SECRET", body)
        self.assertNotIn(b"UNKNOWN-SECRET", body)
        self.assertNotIn(b"HIDDEN-FILE-SECRET", body)
        self.assertIn("Camera, date, place and notes kept: 3", self.titles(report))

    def test_padding_inside_blocks_that_are_kept(self):
        for name, content in (("a.jpg", attacks.jpeg_with_padded_header()), ("a.png", attacks.png_with_padded_block())):
            with self.subTest(name):
                report, _download, body = self.cleaned(name, content, keep=["author"])
                self.assertNotIn(b"PADDED-SECRET", body)
                self.assertIn("Unknown or unused parts removed: 1", self.titles(report))

    def test_damaged_pictures_are_not_cleaned(self):
        plain = (SAMPLES / "sample-photo.jpg").read_bytes()
        for name, content in (("cut.jpg", plain[:5000]), ("wrong-length.jpg", plain[:4] + b"\xff\xff" + plain[6:]),
                              ("bad-check.png", attacks.red_square()[:-5] + b"xxxxx"), ("no-end.png", attacks.red_square()[:-12])):
            with self.subTest(name):
                report, _download, _body = self.cleaned(name, content)
                self.assertEqual((report["outcome"], report["findings"][0]["title"]), ("failed", "This file could not be cleaned"))

    def test_a_huge_picture_is_never_unpacked(self):
        """A PNG that says it is 100,000 by 100,000 pixels: only its blocks are read, so it is quick and small."""
        header = struct.pack(">IIBBBBB", 100_000, 100_000, 8, 2, 0, 0, 0)
        data = zlib.compress(bytes(50_000_000), 9)
        content = (b"\x89PNG\r\n\x1a\n" + attacks._png_chunk(b"IHDR", header) + attacks._png_chunk(b"IDAT", data) + attacks._png_chunk(b"IEND", b""))
        started = time.monotonic()
        report, _download, body = self.cleaned("big.png", content)
        self.assertEqual(report["outcome"], "clear")
        self.assertEqual(len(body), len(content))
        self.assertLess(time.monotonic() - started, 20)


class PdfCleanTests(FilesCase):
    """SR-15 for PDF: scripts, outside actions and earlier versions always go; the user chooses the rest."""

    cleaned = CleanTests.cleaned
    check = CleanTests.check
    titles = CleanTests.titles
    ALL = ()

    def pdf(self, body):
        return PdfReader(io.BytesIO(body))

    def test_the_check_lists_counts_only(self):
        _file, response = self.check("a.pdf", attacks.pdf_full_of_hidden_things())
        groups = {g["key"]: g for g in response.json()["groups"]}
        self.assertEqual(list(groups), ["active", "attached", "author", "comments", "previews"])
        self.assertEqual(groups["active"]["detail"], "4 scripts or automatic actions, 1 outside action")
        self.assertNotRegex(response.content, SECRETS)

    def test_everything_removed_the_page_and_its_web_link_stay(self):
        report, download, body = self.cleaned("a.pdf", attacks.pdf_full_of_hidden_things(), keep=[])
        self.assertEqual(report["outcome"], "clear", report)
        self.assertEqual(download["Content-Type"], "application/pdf")
        self.assertNotRegex(body, SECRETS)
        pdf = self.pdf(body)
        self.assertIn("A made-up page", pdf.pages[0].extract_text())
        self.assertIsNone(pdf.metadata)
        self.assertEqual([a.get_object()["/A"]["/URI"] for a in pdf.pages[0]["/Annots"]], ["https://example.org/"])
        for line in ("Scripts and automatic actions removed: 4", "Outside links blocked: 1", "Attached files and objects removed: 2",
                     "Names and other stored details removed: 3", "Comments removed: 1", "Preview pictures removed: 1", "Scanned again"):
            self.assertIn(line, self.titles(report))

    def test_scripts_go_even_when_asked_to_keep_them(self):
        report, _download, body = self.cleaned("a.pdf", attacks.pdf_full_of_hidden_things(), keep=["active", "attached", "author", "comments", "previews"])
        for gone in (b"SCRIPT-SECRET", b"XFA-SECRET", b"cmd.exe"):
            self.assertNotIn(gone, body)
        self.assertIn(b"ATTACHED-SECRET", body)
        self.assertEqual(report["outcome"], "kept")

    def test_an_earlier_version_at_the_end_of_the_file_is_removed(self):
        report, _download, body = self.cleaned("a.pdf", attacks.pdf_with_earlier_version())
        self.assertNotIn(b"OLD-SECRET", body)
        self.assertIn("Earlier versions removed: 1", self.titles(report))

    def test_a_script_in_a_bookmark_is_removed(self):
        content = attacks.pdf_pages(catalog_extra="/Outlines 6 0 R ", more=[
            "<< /Type /Outlines /First 7 0 R /Last 7 0 R /Count 1 >>",
            "<< /Title (Chapter) /Parent 6 0 R /First 8 0 R /Last 8 0 R /A << /S /GoTo /D [3 0 R /Fit] >> >>",
            "<< /Title (Inside) /Parent 7 0 R /Next 7 0 R /A << /S /JavaScript /JS (app.alert('BOOKMARK-SECRET')) >> >>"])  # also a loop
        report, _download, body = self.cleaned("a.pdf", content)
        self.assertNotIn(b"/JavaScript", body)
        self.assertIn("Scripts and automatic actions removed: 1", self.titles(report))

    def test_hidden_layers_are_never_all_clear(self):
        layer = attacks.pdf_pages(catalog_extra="/OCProperties << /OCGs [6 0 R] /D << /OFF [6 0 R] >> >> ", more=["<< /Type /OCG /Name (Layer) >>"])
        report, _download, _body = self.cleaned("a.pdf", layer)
        self.assertEqual(report["outcome"], "kept")
        self.assertIn("Hidden layers found: 1", self.titles(report))

    def test_clean_then_images_draws_the_clean_copy(self):
        report, download, _body = self.cleaned("a.pdf", attacks.pdf_full_of_hidden_things(), actions=["convert", "clean"])
        self.assertEqual((report["outcome"], report["actions"]), ("clear", ["clean", "convert"]))
        self.assertIn("a-pages.zip", download["Content-Disposition"])
        self.assertIn("Pages saved as images: 1", self.titles(report))


class ScanTests(FilesCase):
    """Scan to text (SR-17): read on our server only, the reading copy is cleaned first, sizes are checked before
    anything draws the file, and scan is done on its own."""

    cleaned = CleanTests.cleaned
    titles = CleanTests.titles

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import tempfile
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            cls.page = attacks.png_page_with_text(folder)

    def test_a_picture_is_read_and_its_hidden_blocks_are_not(self):
        report, download, body = self.cleaned("page.png", self.page, actions=["scan"])
        self.assertEqual(report["outcome"], "read", report)
        self.assertEqual(download["Content-Type"], "text/plain; charset=utf-8")
        self.assertIn("page-text.txt", download["Content-Disposition"])
        self.assertIn(b"made-up page", body)
        self.assertNotIn(b"SECRET", body)
        self.assertIn("Only the picture was read", self.titles(report))

    def test_a_pdf_is_drawn_by_the_separate_program_then_read(self):
        report, _download, body = self.cleaned("a.pdf", attacks.pdf_pages(count=2), actions=["scan"])
        self.assertEqual(report["outcome"], "read", report)
        self.assertEqual(body.count(b"made-up page"), 2)
        self.assertIn(b"--- Page 2 ---", body)
        self.assertIn("Pages read on our server: 2", self.titles(report))

    def test_a_picture_too_large_to_read_is_refused_before_it_is_drawn(self):
        started = time.monotonic()
        with mock.patch.object(tools, "read_text") as reader:
            report, _download, _body = self.cleaned("big.png", attacks.png_too_large_to_read(), actions=["scan"])
        reader.assert_not_called()
        self.assertEqual(report["outcome"], "failed")
        self.assertIn("This picture is too large to read", self.titles(report))
        self.assertLess(time.monotonic() - started, 30)

    def test_a_long_pdf_is_refused_before_its_pages_are_drawn(self):
        report, _download, _body = self.cleaned("long.pdf", attacks.pdf_pages(count=21), actions=["scan"])
        self.assertEqual(report["outcome"], "failed")
        self.assertIn("This document is longer than 20 pages", self.titles(report))

    def test_scan_is_done_on_its_own_and_never_outside(self):
        file = self.upload("page.png", self.page).json()
        for body, code in (({"actions": ["scan", "clean"]}, "scan_alone"), ({"actions": ["scan"], "outsideOcr": True}, "not_available")):
            answer = self.client.post("/api/jobs", {"fileId": file["id"], **body}, content_type="application/json")
            self.assertEqual((answer.status_code, answer.json()["error"]), (400, code))
        self.assertFalse(Job.objects.exists())


class BlackoutTests(FilesCase):
    """SR-16 and AC-12: the chosen details are removed from the file, not covered; the values are never saved."""

    cleaned = CleanTests.cleaned
    titles = CleanTests.titles
    CHOSEN = (attacks.MADE_UP_ID, attacks.MADE_UP_PHONE, attacks.MADE_UP_EMAIL)

    def found(self, name, content):
        file = self.upload(name, content).json()
        return file, self.client.get(f"/api/files/{file['id']}/matches")

    def blacked(self, name, content, chosen=("m1", "m2", "m3"), actions=("blackout",)):
        file = self.upload(name, content).json()
        self.client.get(f"/api/files/{file['id']}/matches")
        job = self.client.post("/api/jobs", {"fileId": file["id"], "actions": list(actions), "blackout": list(chosen)}, content_type="application/json").json()
        self.assertIn("id", job, job)
        report = self.client.get(f"/api/jobs/{job['id']}/report").json()
        if not report["resultId"]:
            return report, b""
        body = b"".join(self.client.get(f"/api/files/{report['resultId']}/download").streaming_content)
        if body.startswith(b"PK"):
            with zipfile.ZipFile(io.BytesIO(body)) as package:
                body = b"".join(package.read(n) for n in package.namelist())
        return report, body

    def assert_never_stored(self):
        stored = [repr(list(model.objects.values())) for model in (Job, StoredFile, AuditLine)]
        for value in (*self.CHOSEN, attacks.MADE_UP_OTHER_PHONE):
            self.assertFalse(any(value in s for s in stored), value)

    def test_the_details_are_found_and_shown_to_the_owner_only_in_the_answer(self):
        _file, answer = self.found("letter.docx", attacks.docx_with_personal_details())
        self.assertEqual([(m["id"], m["kind"], m["value"]) for m in answer.json()["matches"]],
                         [("m1", "ids", attacks.MADE_UP_ID), ("m2", "phones", attacks.MADE_UP_PHONE),
                          ("m3", "emails", attacks.MADE_UP_EMAIL), ("m4", "phones", attacks.MADE_UP_OTHER_PHONE)])
        self.assertEqual(answer["Cache-Control"], "no-store")
        self.assert_never_stored()

    def test_word_details_are_removed_even_when_split_in_a_link_and_in_the_details(self):
        report, body = self.blacked("letter.docx", attacks.docx_with_personal_details())
        self.assertEqual(report["outcome"], "blacked", report)
        for value in (*self.CHOSEN, "0012345", "made.up@"):
            self.assertNotIn(value.encode(), body)
        self.assertIn(attacks.MADE_UP_OTHER_PHONE.encode(), body)  # the owner kept it
        for line in ("Details blacked out: 5", "Details you kept: 1", "Searched again"):
            self.assertIn(line, self.titles(report))
        self.assert_never_stored()

    def test_a_pdf_keeps_no_text_under_the_black(self):
        report, body = self.blacked("letter.pdf", attacks.pdf_with_personal_details())
        self.assertEqual(report["outcome"], "blacked", report)
        pdf = PdfReader(io.BytesIO(body))
        self.assertEqual(pdf.pages[0].extract_text().strip(), "")
        for value in self.CHOSEN:
            self.assertNotIn(value.encode(), body)
        self.assertIn("Pages turned into pictures: 1", self.titles(report))

    def test_with_clean_the_numbers_still_point_at_what_the_owner_saw(self):
        report, body = self.blacked("letter.docx", attacks.docx_with_personal_details(), chosen=["m4"], actions=["blackout", "clean"])
        self.assertEqual((report["outcome"], report["actions"]), ("clear", ["clean", "blackout"]))
        self.assertNotIn(attacks.MADE_UP_OTHER_PHONE.encode(), body)
        self.assertIn(b"1 1990 ", body)  # only what was chosen goes

    def test_a_detail_that_cannot_be_reached_gives_nothing_back(self):
        hidden = attacks.rebuild("sample-letter.docx",  # the phone is in the text, and in an embedded part no text reader opens
                                 {"word/document.xml": lambda xml: xml.replace("<w:body>", f"<w:body><w:p><w:r><w:t>{attacks.MADE_UP_PHONE}</w:t></w:r></w:p>")},
                                 add={"word/embeddings/sheet.bin": f"Phone {attacks.MADE_UP_PHONE}".encode()})
        report, body = self.blacked("letter.docx", hidden, chosen=["m1"])
        self.assertEqual(report["outcome"], "alert", report)
        self.assertEqual(body, b"")
        self.assertIn("Searched again: a detail is still there", self.titles(report))

    def test_a_long_text_does_not_hold_the_finder(self):
        """Finding 1: 50 KB of letters with no @ held the email pattern for 55 seconds. Now 1 MB takes about one."""
        sys.path.insert(0, str(Path(__file__).parent))
        try:
            import blackout
        finally:
            sys.path.pop(0)
        for text in ("a" * 1_000_000, "a@" + "a." * 500_000, "a@" * 500_000):
            started = time.monotonic()
            blackout.find_in(text)
            self.assertLess(time.monotonic() - started, 10)

    def test_bad_choices_are_refused(self):
        file = self.upload("letter.docx", attacks.docx_with_personal_details()).json()
        for chosen in ("m1", ["../m1"], ["m0"], [1], ["m1"] * 201):
            answer = self.client.post("/api/jobs", {"fileId": file["id"], "actions": ["blackout"], "blackout": chosen}, content_type="application/json")
            self.assertEqual((answer.status_code, answer.json()["error"]), (400, "bad_blackout"), chosen)
        picture = self.upload("photo.png", attacks.red_square()).json()
        self.assertEqual(self.client.get(f"/api/files/{picture['id']}/matches").status_code, 400)


class ProgramLimitTests(SimpleTestCase):
    """AC-05 and AC-06: a program that runs too long, takes too much, or looks for secrets."""

    def python(self, code):
        return tools.run([sys.executable, "-c", code])

    def test_it_is_not_given_the_server_secrets(self):
        with mock.patch.dict(os.environ, {"DJANGO_SECRET_KEY": "very-secret", "AUDIT_KEY": "very-secret"}):
            code, output = self.python("import os; print(sorted(os.environ.items()))")
        self.assertEqual(code, 0, output)
        self.assertNotIn("very-secret", output)

    @override_settings(CONVERTER_TIMEOUT=2)
    def test_time_limit(self):
        started = time.monotonic()
        with self.assertRaisesMessage(tools.ToolError, "too long"):
            self.python("import time; time.sleep(30)")
        self.assertLess(time.monotonic() - started, 15)

    @override_settings(CONVERTER_MEMORY_MB=200)
    def test_memory_limit(self):
        code, output = self.python("b = bytearray(400 * 1024 * 1024); print('took it')")
        self.assertNotEqual(code, 0)
        self.assertNotIn("took it", output)

    def test_a_crowd_of_processes_is_stopped(self):
        code, output = self.python(
            "import subprocess, sys\n"
            "started = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)']) for _ in range(20)]\n"
            "print('started them all')")
        self.assertNotIn("started them all", output)

    def test_an_administrator_account_opens_nothing(self):
        with mock.patch.object(tools, "running_as_administrator", return_value=True), self.assertRaisesMessage(tools.ToolError, "administrator"):
            self.python("print()")


class LimitTests(FilesCase):
    """AC-09: many uploads, many jobs, a huge request."""

    @override_settings(UPLOADS_PER_HOUR=3)
    def test_uploads_in_an_hour(self):
        codes = [self.upload("a.pdf", attacks.pdf_pages()).status_code for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])

    def test_a_huge_request_is_refused_before_it_is_read(self):
        response = self.upload("huge.pdf", b"%PDF" + bytes(21 * 1024 * 1024))
        self.assertEqual((response.status_code, response.json()["error"]), (413, "too_big"))
        self.assertEqual(StoredFile.objects.count(), 0)

    def test_one_job_for_a_file_and_only_a_few_at_once(self):
        files = [self.sample("sample-letter.docx")["id"] for _ in range(6)]
        for file_id in files[:5]:
            Job.objects.create(file_id=file_id, actions=["convert"], status=Job.RUNNING)
        again = self.convert(files[0])
        another = self.convert(files[5])
        self.assertEqual((again.status_code, another.status_code), (429, 429))
        self.assertIn("already", again.json()["message"])
        self.assertIn("busy", another.json()["message"])


class FormTokenTests(FilesCase):
    """Another website must not be able to act through the user's browser."""

    def post(self, client, **headers):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return client.post("/api/files", {"file": SimpleUploadedFile("a.pdf", attacks.pdf_pages())}, **headers)

    def test_without_the_token_nothing_changes(self):
        stranger = Client(enforce_csrf_checks=True)
        self.assertEqual(self.post(stranger).json()["error"], "token")
        self.assertEqual(stranger.delete("/api/files/anything").status_code, 403)
        self.assertEqual(stranger.delete("/api/history/anything").status_code, 403)
        self.assertEqual(stranger.post("/api/jobs", {}, content_type="application/json").status_code, 403)
        self.assertEqual(StoredFile.objects.count(), 0)

    def test_our_page_with_its_token_is_accepted_another_site_is_not(self):
        browser = Client(enforce_csrf_checks=True)
        sign_in(browser, self.user)
        token = browser.get("/api/session").json()["formToken"]
        ours = self.post(browser, HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN="http://testserver")
        theirs = self.post(browser, HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN="https://stranger.example")
        self.assertEqual((ours.status_code, theirs.status_code), (200, 403))

    def test_the_token_cookie_is_hidden_from_scripts(self):
        cookie = Client().get("/api/session").cookies["csrftoken"]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")


class HeaderTests(FilesCase):
    """SR-21: a download is saved, never run in the page."""

    def test_download_headers(self):
        file = self.upload("a.pdf", attacks.pdf_pages()).json()
        response = self.client.get(f"/api/files/{file['id']}/download")
        self.assertTrue(response["Content-Disposition"].startswith("attachment"))
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", response["Content-Security-Policy"])
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        response.close()


class AuditTests(FilesCase):
    """AC-11 and SR-19, SR-20."""

    def do_things(self):
        file = self.upload("private-diary.pdf", attacks.pdf_pages()).json()
        self.upload("virus.pdf", b"MZ")
        self.client.get(f"/api/files/{file['id']}/download").close()
        self.client.delete(f"/api/files/{file['id']}")
        return file["id"]

    def test_actions_are_recorded_with_ids_and_no_names(self):
        file_id = self.do_things()
        lines = list(AuditLine.objects.order_by("pk").values_list("action", "result", "target_id"))
        self.assertEqual(lines, [("Upload", "OK", file_id), ("Upload", "Refused", ""), ("Download", "OK", file_id), ("Delete file", "OK", file_id)])
        everything = str(list(AuditLine.objects.values()))
        for private in ("diary", "virus", ".pdf"):
            self.assertNotIn(private, everything)

    def test_the_application_cannot_change_or_delete_a_line(self):
        self.do_things()
        line = AuditLine.objects.first()
        line.result = "changed"
        with self.assertRaises(TypeError):
            line.save()
        with self.assertRaises(TypeError):
            line.delete()

    def test_a_line_changed_or_removed_in_the_database_shows(self):
        self.do_things()
        self.assertEqual(audit.broken_lines(), [])
        second, third = AuditLine.objects.order_by("pk")[1:3]
        AuditLine.objects.filter(pk=second.pk).update(result="OK")  # as someone with the database could
        self.assertEqual(audit.broken_lines(), [third.pk])
        AuditLine.objects.filter(pk=second.pk).update(result="Refused")
        AuditLine.objects.filter(pk=second.pk)._raw_delete("default")
        self.assertEqual(audit.broken_lines(), [third.pk])


class TimerTests(FilesCase):
    """AC-11: files go after 24 hours although nobody uses the app."""

    def test_the_timer_deletes_expired_content(self):
        file = self.upload("a.pdf", attacks.pdf_pages()).json()
        StoredFile.objects.update(delete_after=timezone.now() - timedelta(seconds=1))
        timer.tidy()
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertIsNotNone(StoredFile.objects.get().deleted_at)
        self.assertTrue(AuditLine.objects.filter(action="Delete after 24 hours", target_id=file["id"]).exists())

    def test_left_over_content_goes_and_nothing_else(self):
        old = time.time() - 7200
        forgotten, young, not_ours = self.folder / ("a" * 32), self.folder / ("b" * 32), self.folder / "keep-me.txt"
        for path in (forgotten, young, not_ours):
            path.write_bytes(b"x")
        os.utime(forgotten, (old, old))
        os.utime(not_ours, (old, old))
        timer.tidy()
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), sorted([young.name, not_ours.name]))
