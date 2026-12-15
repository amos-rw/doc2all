"""The 21 threats of Usman and Niaz, "Building Secure Web-Applications Using Threat Model" (IJITCS, 2018), section
IV.D, tried against Doc2All. Each test names the paper's threat number (T-01 ... T-21) in its class. Threats that need
accounts (brute force, dictionary, session hijacking and replay) are planned for step 5 and listed in
docs/threat-model/threat-model.json with that status; they have no test here yet.

All file content is made up (backend/files/attacks.py)."""
import re
import subprocess
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings

from accounts.testing import sign_in
from core import tools
from core.models import AuditLine

from . import attacks
from .models import Job, StoredFile
from .tests import FilesCase

ROOT = Path(settings.BASE_DIR).parent
INJECTIONS = ["' OR '1'='1", "1; DROP TABLE files_storedfile;--", '" OR ""="', "1 UNION SELECT * FROM core_auditline"]
PATH_TRICKS = ["..%2F..%2Fconfig%2Fsettings.py", "..%5C..%5Cdb.sqlite3", "%2e%2e%2f%2e%2e%2f", "%00", "CON", "a" * 300]
ID_ROUTES = ["/api/files/{}", "/api/files/{}/download", "/api/files/{}/check", "/api/files/{}/matches", "/api/jobs/{}",
             "/api/jobs/{}/report"]


class CrossSiteScriptingTests(FilesCase):
    """T-01 Cross-site scripting: a file name or content that is markup must never run in a page."""

    def test_a_file_name_with_markup_comes_back_as_data_only(self):
        name = '<img src=x onerror=alert(1)>.pdf'
        answer = self.upload(name, attacks.pdf_pages())
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer["Content-Type"], "application/json")
        self.assertEqual(answer.json()["name"], "_img src=x onerror=alert(1)_.pdf")  # shown as text by React, never as markup
        job = self.convert(answer.json()["id"]).json()["id"]
        report = self.client.get(f"/api/jobs/{job}/report")
        self.assertEqual(report["Content-Type"], "application/json")
        download = self.client.get(f"/api/files/{report.json()['resultId']}/download")
        header = download["Content-Disposition"]
        self.assertRegex(header, r'^attachment; filename="[A-Za-z0-9 ._()-]+"; filename\*=utf-8\'\'[A-Za-z0-9%._~-]+$')
        download.close()

    def test_names_lose_the_characters_no_file_system_accepts(self):
        for name, shown in (('<b>"x"<b>|?.pdf', '_b__x__b___.pdf'), ("report:final*.pdf", "report_final_.pdf"), ("ordinaire é.pdf", "ordinaire é.pdf")):
            self.assertEqual(self.upload(name, attacks.pdf_pages()).json()["name"], shown)

    def test_a_result_is_never_shown_as_a_page(self):
        """A text result that holds markup is a download, sandboxed, never a web page of our site."""
        answer = self.upload("page.png", attacks.red_square()).json()
        job = self.client.post("/api/jobs", {"fileId": answer["id"], "actions": ["clean"]}, content_type="application/json").json()["id"]
        result = self.client.get(f"/api/jobs/{job}/report").json()["resultId"]
        download = self.client.get(f"/api/files/{result}/download")
        self.assertTrue(download["Content-Disposition"].startswith("attachment"))
        self.assertEqual(download["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", download["Content-Security-Policy"])
        download.close()

    def test_the_pages_are_not_built_from_user_text(self):
        """No screen inserts text as markup: React escapes everything, and nothing uses dangerouslySetInnerHTML."""
        found = [str(p) for p in (ROOT / "frontend" / "src").rglob("*.jsx") if "dangerouslySetInnerHTML" in p.read_text(encoding="utf-8")]
        self.assertEqual(found, [])


class InjectionTests(FilesCase):
    """T-02 SQL injection: ids go only through the ORM as parameters, so injected text is just an unknown id."""

    def test_injected_ids_are_unknown_ids(self):
        self.upload("a.pdf", attacks.pdf_pages())
        for payload in INJECTIONS:
            for route in ID_ROUTES:
                answer = self.client.get(route.format(payload))
                self.assertIn(answer.status_code, (400, 404, 405), (route, payload))  # 405: that address only deletes
        self.assertEqual(StoredFile.objects.count(), 1)

    def test_injected_job_fields_are_refused(self):
        file = self.upload("a.pdf", attacks.pdf_pages()).json()
        for body in ({"fileId": INJECTIONS[0], "actions": ["convert"]}, {"fileId": file["id"], "actions": [INJECTIONS[1]]}):
            answer = self.client.post("/api/jobs", body, content_type="application/json")
            self.assertIn(answer.status_code, (400, 404), body)
        answer = self.client.post("/api/jobs", {"fileId": file["id"], "actions": ["clean"], "keep": [INJECTIONS[3]]}, content_type="application/json")
        self.assertEqual(Job.objects.get(pk=answer.json()["id"]).keep, [])  # an unknown group is dropped, never stored

    def test_no_raw_sql_in_the_code(self):
        code = [p for p in (ROOT / "backend").rglob("*.py") if ".venv" not in p.parts and "test" not in p.name]
        raw = [str(p) for p in code if re.search(r"\.raw\(|\.extra\(|cursor\(\)", p.read_text(encoding="utf-8"))]
        self.assertEqual(raw, [])


class CanonicalizationTests(FilesCase):
    """T-03 Canonicalization: other spellings of a path never reach a file, and a name never becomes a path."""

    def test_path_spellings_in_ids_reach_nothing(self):
        for trick in PATH_TRICKS:
            for route in ID_ROUTES:
                answer = self.client.get(route.format(trick))
                self.assertIn(answer.status_code, (400, 404, 405), (route, trick))
                self.assertNotIn(b"SECRET_KEY", answer.content)

    def test_names_that_are_paths_or_devices_are_stored_under_a_random_name(self):
        for name in ("..\\..\\x.pdf", "../../x.pdf", "CON.pdf", "x\x00.exe.pdf", "%2e%2e%2fx.pdf", "a" * 250 + ".pdf"):
            answer = self.upload(name, attacks.pdf_pages())
            self.assertIn(answer.status_code, (200, 400), name)
        stored = [p.name for p in self.folder.rglob("*") if p.is_file()]
        self.assertTrue(stored)
        self.assertTrue(all(re.fullmatch(r"[A-Za-z0-9_-]{20,}(\.[a-z]+)?", n) for n in stored), stored)


class ManipulationTests(FilesCase):
    """T-04 Query string manipulation and T-05 Form field manipulation: what the server decides cannot be set by the
    browser."""

    def test_extra_query_parameters_change_nothing(self):
        file = self.upload("a.pdf", attacks.pdf_pages()).json()
        plain = self.client.get("/api/history").json()
        for query in ("?owner=someone", "?all=1", "?status=done", "?limit=-1"):
            self.assertEqual(self.client.get("/api/history" + query).json(), plain)
        self.assertEqual(self.client.get(f"/api/files/{file['id']}/check?kind=docx").status_code, 200)

    def test_fields_the_server_decides_are_ignored(self):
        answer = self.client.post("/api/files", {"file": SimpleUploadedFile("a.pdf", attacks.pdf_pages()), "kind": "docx",
                                                 "size": "1", "allowed": "convert,clean,blackout,scan"})
        self.assertEqual((answer.json()["kind"], answer.json()["allowed"]), ("pdf", ["convert", "clean", "scan", "blackout"]))
        job = self.client.post("/api/jobs", {"fileId": answer.json()["id"], "actions": ["clean"], "outcome": "clear", "status": "done",
                                             "keep": ["active"], "result": "x"}, content_type="application/json").json()["id"]
        saved = Job.objects.get(pk=job)
        self.assertEqual(saved.keep, [])  # "active" can never be kept (SR-15)
        self.assertNotEqual(saved.report.result if hasattr(saved, "report") else None, "x")

    def test_wrong_types_are_refused_not_crashing(self):
        file = self.upload("a.pdf", attacks.pdf_pages()).json()
        for body in ([], "text", {"fileId": 5, "actions": "convert"}, {"fileId": file["id"], "actions": [{"a": 1}]},
                     {"fileId": file["id"], "actions": ["clean"], "keep": {"a": 1}}, {"fileId": None}):
            answer = self.client.post("/api/jobs", body, content_type="application/json")
            self.assertIn(answer.status_code, (400, 404), body)


class EavesdroppingTests(FilesCase):
    """T-06 Network eavesdropping and T-16 Session hijacking (in part): outside development, HTTPS only and cookies
    that travel only over HTTPS. The settings are read the way a deployment starts them."""

    def deployed(self):
        program = ("import os,json;os.environ['DJANGO_SECRET_KEY']='x'*50;os.environ['AUDIT_KEY']='y'*50;import django;from django.conf import settings;"
                   "os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings');django.setup();"
                   "print(json.dumps({k: getattr(settings,k,None) for k in ['DEBUG','SECURE_SSL_REDIRECT','SECURE_HSTS_SECONDS',"
                   "'SESSION_COOKIE_SECURE','CSRF_COOKIE_SECURE','CSRF_COOKIE_HTTPONLY','X_FRAME_OPTIONS']}))")
        import json
        import sys
        output = subprocess.run([sys.executable, "-c", program], cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=60)
        return json.loads(output.stdout.strip().splitlines()[-1])

    def test_deployed_settings_use_https_only(self):
        deployed = self.deployed()
        self.assertEqual(deployed, {"DEBUG": False, "SECURE_SSL_REDIRECT": True, "SECURE_HSTS_SECONDS": 31536000,
                                    "SESSION_COOKIE_SECURE": True, "CSRF_COOKIE_SECURE": True, "CSRF_COOKIE_HTTPONLY": True,
                                    "X_FRAME_OPTIONS": "DENY"})


class DisclosureTests(FilesCase):
    """T-09 Disclosure of confidential data, T-15 Information disclosure and T-18 Revealing system details: answers
    hold no paths, stack traces, versions or document content."""

    TELLTALES = (b"Traceback", b"File \"", b"\\Users\\", b"/home/", b"django", b"Django", b"sqlite", b"SECRET")

    def test_refusals_are_plain(self):
        answers = [self.client.get("/api/files/unknown"), self.client.get("/api/nothing-here"), self.client.put("/api/files"),
                   self.upload("a.pdf", b"MZ fake"), self.client.post("/api/jobs", "{", content_type="application/json")]
        for answer in answers:
            self.assertIn(answer.status_code, (400, 404, 405))
            for telltale in self.TELLTALES:
                self.assertNotIn(telltale, answer.content, answer.content[:200])

    @override_settings(DEBUG=False)
    def test_an_unexpected_error_says_nothing_inside(self):
        client = Client(raise_request_exception=False)
        sign_in(client, self.user)
        with mock.patch("files.views.gate.check", side_effect=RuntimeError("C:\\Users\\secret\\path SECRET")):
            answer = client.post("/api/files", {"file": SimpleUploadedFile("a.pdf", attacks.pdf_pages())})
        self.assertEqual(answer.status_code, 500)
        for telltale in self.TELLTALES:
            self.assertNotIn(telltale, answer.content)

    def test_no_server_banner(self):
        answer = self.client.get("/api/history")
        self.assertNotIn("X-Powered-By", answer.headers)


class SecretsTests(FilesCase):
    """T-11 Retrieval of clear text configuration secrets: no key or password in the repository; they come from the
    environment."""

    PATTERNS = re.compile(rb"-----BEGIN (RSA |EC )?PRIVATE KEY|SECRET_KEY\s*=\s*['\"][^'\"]{20,}|AKIA[0-9A-Z]{16}|"
                          rb"password\s*=\s*['\"][^'\"]{6,}['\"]|ghp_[A-Za-z0-9]{30,}")

    def test_no_secrets_in_tracked_files(self):
        listed = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, timeout=60).stdout.split()
        found = []
        for name in listed:
            path = ROOT / name
            if path.suffix.lower() in (".png", ".jpg", ".pdf", ".docx", ".pptx", ".zip", ".ico") or not path.is_file():
                continue
            lines = [line for line in path.read_bytes().splitlines() if b"made-up test password" not in line]
            if any(self.PATTERNS.search(line) for line in lines):
                found.append(name)
        self.assertEqual(found, [])

    def test_ignored_files_hold_the_local_secrets(self):
        for name in (".env", "backend/audit.key", "backend/db.sqlite3", "backend/private_files/x.pdf", "START_HERE.md"):
            checked = subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT, timeout=60)
            self.assertEqual(checked.returncode, 0, name)


class TraceTests(FilesCase):
    """T-10 Data tampering, T-20 Repudiation and T-21 Exploiting without a trace: refused attempts are recorded
    too, with ids only."""

    def test_a_refused_upload_and_a_refused_check_leave_a_line(self):
        before = AuditLine.objects.count()
        self.upload("a.pdf", b"MZ fake")
        file = self.upload("b.docx", (attacks.SAMPLES / "sample-letter.docx").read_bytes()).json()
        with mock.patch("files.views.tools.clean_file", side_effect=tools.ToolError("x")):
            self.client.get(f"/api/files/{file['id']}/check")
        lines = list(AuditLine.objects.order_by("id")[before:].values_list("action", "result"))
        self.assertIn(("Upload", "Refused"), lines)
        self.assertIn(("Check file", "Failed"), lines)
