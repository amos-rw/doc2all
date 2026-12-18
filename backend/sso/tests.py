"""The blockchain sign-in, on a real chain of three nodes and with the real second website. Everything here is made up.

These tests need MultiChain (see docs/development.md). Without it they are skipped, and say so."""
import http.client
import http.cookies
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from accounts.testing import PASSWORD, make_user, sign_in
from core import tools
from core.models import AuditLine

from . import service
from .chain import DOC2ALL, SHOP, SIGN_IN, ChainDown, ChainRefused, Network, Node
from .models import ChainKey, ChainRequest
from .soft_key import SoftKey

PORT, SHOP_PORT = 7910, 18030  # not the ones of the running app
SHOP_PROGRAM = Path(__file__).resolve().parent.parent.parent / "second_site" / "app.py"
STATE = "made-up-state-value-for-tests"
world = {}


def setUpModule():
    if not tools.find("multichaind"):
        raise unittest.SkipTest("MultiChain is not installed")
    folder = Path(tempfile.mkdtemp(prefix="doc2all-chain-"))
    world["folder"] = folder
    unittest.addModuleCleanup(shutil.rmtree, folder, ignore_errors=True)
    world["network"] = Network(folder, PORT).start()
    unittest.addModuleCleanup(world["network"].stop)
    env = {**os.environ, "CHAIN_DIR": str(folder), "CHAIN_PORT": str(PORT), "SHOP_DATA": str(folder / "shop")}
    shop = subprocess.Popen([sys.executable, str(SHOP_PROGRAM), f"127.0.0.1:{SHOP_PORT}"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    unittest.addModuleCleanup(shop.wait)
    unittest.addModuleCleanup(shop.kill)
    end = time.monotonic() + 30
    while True:
        try:
            Shopper().get("/")
            return
        except OSError:
            if time.monotonic() > end or shop.poll() is not None:
                raise
            time.sleep(0.1)


class Shopper:
    """A browser in the second website."""

    def __init__(self):
        self.cookies = {}

    def ask(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", SHOP_PORT, timeout=20)
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        for line in response.headers.get_all("Set-Cookie") or []:
            for name, morsel in http.cookies.SimpleCookie(line).items():
                self.cookies[name] = morsel.value
        response.page = response.read().decode()
        connection.close()
        return response

    def get(self, path):
        return self.ask("GET", path)

    def begin(self):
        """Presses "Sign in with Doc2All". Returns the state the shop expects back."""
        return parse_qs(urlparse(self.get("/sign-in").headers["Location"]).query)["state"][0]


class ChainCase(TestCase):
    def setUp(self):
        overrides = override_settings(CHAIN_DIR=world["folder"], CHAIN_PORT=PORT, SSO_SITES={"shop": f"http://127.0.0.1:{SHOP_PORT}/signed-in"})
        overrides.enable()
        self.addCleanup(overrides.disable)
        self.user = make_user()
        self.node = Node(SIGN_IN)
        self.key = SoftKey()

    def post(self, path, body=None, client=None):
        return (client or self.client).post(path, json.dumps(body or {}), content_type="application/json")

    def answer(self, code, purpose="sign-in", key=None, text=None):
        key = key or self.key
        plain = code.replace("-", "")
        return self.post("/api/chain/answer", {"code": code, "publicKey": key.public, "signature": key.sign(self.node, text or service.message(purpose, plain))}, Client())

    def link(self, user=None, key=None):
        browser = Client()
        sign_in(browser, user or self.user, confirmed=True)
        code = self.post("/api/me/chain-key/link", {"name": "Laptop"}, browser).json()["code"]
        response = self.answer(code, "link", key)
        self.assertEqual(response.status_code, 200, response.content)
        return ChainKey.objects.get(user=user or self.user)

    def code(self, client=None, email="owner@example.com"):
        self.assertEqual(self.post("/api/sign-in", {"email": email, "password": PASSWORD}, client).json()["state"], "password_done")
        return self.post("/api/sign-in/chain/start", client=client).json()["code"]

    def finish(self, client=None, within=10):
        end = time.monotonic() + within
        while True:
            response = self.post("/api/sign-in/chain/finish", client=client)
            if response.status_code != 200 or response.json()["state"] != "waiting" or time.monotonic() > end:
                return response
            time.sleep(0.05)

    def sign_in_with_key(self, client=None):
        self.assertEqual(self.answer(self.code(client)).status_code, 200)
        response = self.finish(client)
        self.assertEqual(response.json()["state"], "signed_in")
        return response

    def ticket(self, state=STATE, client=None):
        return self.post("/api/sso/ticket", {"site": "shop", "state": state}, client)

    def enter_shop(self):
        shopper = Shopper()
        url = urlparse(self.ticket(shopper.begin()).json()["url"])
        return shopper, shopper.get(f"{url.path}?{url.query}"), f"{url.path}?{url.query}"


class KeyTests(ChainCase):
    def test_linking_a_key_needs_the_second_step_again_and_tells_the_user(self):
        sign_in(self.client, self.user)
        self.assertEqual(self.post("/api/me/chain-key/link", {"name": "Laptop"}).status_code, 403)
        key = self.link()
        self.assertEqual(self.node.items("users", key.address), [{"status": "active"}])
        self.assertIn("A blockchain key was added: Laptop", mail.outbox[-1].subject)

    def test_one_key_serves_one_account_only_once(self):
        key = self.link()
        other = make_user("other@example.com")
        browser = Client()
        sign_in(browser, other, confirmed=True)
        code = self.post("/api/me/chain-key/link", {"name": "Copy"}, browser).json()["code"]
        self.assertEqual(self.answer(code, "link").json()["error"], "key_used")
        key.delete()  # removed for good: it does not come back either
        code = self.post("/api/me/chain-key/link", {"name": "Copy"}, browser).json()["code"]
        self.assertEqual(self.answer(code, "link").json()["error"], "key_used")

    def test_a_removed_key_opens_nothing(self):
        self.link()
        code = self.code()
        browser = Client()
        sign_in(browser, self.user, confirmed=True)
        self.assertEqual(browser.delete("/api/me/chain-key").json(), {"key": None})
        self.assertEqual(self.answer(code).status_code, 400)


class SignInTests(ChainCase):
    def test_password_then_key_signs_in(self):
        key = self.link()
        code = self.code()
        self.assertEqual(self.client.get("/api/me").status_code, 401)  # the password alone gives nothing
        self.assertEqual(self.post("/api/sign-in/chain/finish").json(), {"state": "waiting"})
        self.assertEqual(self.answer(code).status_code, 200)
        self.assertEqual(self.finish().json()["state"], "signed_in")
        self.assertEqual(self.client.get("/api/me").status_code, 200)
        sid = self.user.sessions.exclude(chain_sid="").get().chain_sid
        entry = Node(DOC2ALL).items("sessions", sid)[0]
        self.assertEqual((entry["address"], entry["site"]), (key.address, "doc2all"))

    def test_another_key_is_refused(self):
        self.link()
        code = self.code()
        self.assertEqual(self.answer(code, key=SoftKey()).status_code, 400)
        self.assertEqual(self.post("/api/sign-in/chain/finish").json(), {"state": "waiting"})
        self.assertTrue(AuditLine.objects.filter(action="Blockchain key", result="Refused", actor_id=self.user.id).exists())

    def test_another_users_key_is_refused(self):
        self.link()
        theirs = SoftKey()
        self.link(make_user("other@example.com"), theirs)
        self.assertEqual(self.answer(self.code(), key=theirs).status_code, 400)

    def test_an_answer_works_once(self):
        self.link()
        code = self.code()
        body = {"code": code, "publicKey": self.key.public, "signature": self.key.sign(self.node, service.message("sign-in", code.replace("-", "")))}
        self.assertEqual(self.post("/api/chain/answer", body, Client()).status_code, 200)
        self.assertEqual(self.post("/api/chain/answer", body, Client()).status_code, 400)
        self.assertEqual(self.finish().json()["state"], "signed_in")
        self.assertFalse(ChainRequest.objects.exists())

    def test_a_signature_for_one_purpose_or_code_is_no_use_for_another(self):
        self.link()
        code = self.code()
        plain = code.replace("-", "")
        for text in (f"doc2all link {plain}", f"other-site sign-in {plain}", "doc2all sign-in ABCDEFGH", plain):
            self.assertEqual(self.answer(code, text=text).status_code, 400, text)

    def test_an_old_code_is_refused(self):
        self.link()
        code = self.code()
        ChainRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.answer(code).status_code, 400)
        self.assertEqual(self.post("/api/sign-in/chain/finish").json()["error"], "expired")

    def test_the_answer_opens_only_the_browser_that_asked(self):
        self.link()
        stranger = Client()
        self.post("/api/sign-in", {"email": "owner@example.com", "password": PASSWORD}, stranger)
        self.assertEqual(self.answer(self.code()).status_code, 200)
        self.assertEqual(self.post("/api/sign-in/chain/finish", client=stranger).status_code, 400)
        self.assertEqual(self.finish().json()["state"], "signed_in")

    def test_a_key_without_the_password_gives_nothing(self):
        self.link()
        self.assertEqual(self.post("/api/sign-in/chain/start", client=Client()).status_code, 401)

    def test_guessing_codes_is_stopped(self):
        for _ in range(service.WRONG_PER_HOUR):
            self.assertEqual(self.post("/api/chain/answer", {"code": "AAAA-AAAA"}, Client()).status_code, 400)
        self.assertEqual(self.post("/api/chain/answer", {"code": "AAAA-AAAA"}, Client()).status_code, 429)

    def test_odd_answers_are_refused_without_an_error(self):
        self.link()
        code = self.code()
        for body in ({}, {"code": 5}, {"code": code, "publicKey": [1], "signature": {}}, {"code": code, "publicKey": self.key.public, "signature": "A" * 87 + "="}):
            self.assertEqual(self.post("/api/chain/answer", body, Client()).status_code, 400)

    def test_without_the_chain_this_way_is_closed_and_the_others_still_work(self):
        self.link()
        self.post("/api/sign-in", {"email": "owner@example.com", "password": PASSWORD})
        with override_settings(CHAIN_PORT=PORT + 500):  # nothing answers there
            self.assertEqual(self.post("/api/sign-in/chain/start").status_code, 503)
            self.post("/api/sign-in/code/send")
            code = re.search(r"code: (\d{6})", mail.outbox[-1].subject).group(1)
            self.assertEqual(self.post("/api/sign-in/code", {"code": code}).json()["state"], "signed_in")


class ChainTests(ChainCase):
    def test_nothing_personal_is_written_on_the_chain(self):
        self.link()
        self.sign_in_with_key()
        self.enter_shop()
        for stream in ("users", "sessions"):
            words = json.dumps(self.node.call("liststreamitems", stream, True, 1000)).lower()
            for secret in (self.user.email, "owner", "laptop", self.user.id.lower(), PASSWORD, "argon2", self.user.password_hash.lower()):
                self.assertNotIn(secret, words)

    def test_only_the_sign_in_service_can_write(self):
        forged = {"json": {"type": "grant", "address": "x", "site": "shop", "sid": "0" * 32, "at": int(time.time())}}
        for reader in (DOC2ALL, SHOP):
            for stream in ("users", "sessions"):
                with self.assertRaisesRegex(ChainRefused, "permission"):
                    Node(reader).call("publish", stream, "k", forged)

    def test_any_node_can_read_the_users_stream(self):
        """The paper keeps passwords in this stream and says one server alone can read it. Any node can subscribe."""
        key = self.link()
        Node(SHOP).call("subscribe", "users")
        self.addCleanup(Node(SHOP).call, "unsubscribe", "users")
        end = time.monotonic() + 20
        while not Node(SHOP).items("users", key.address) and time.monotonic() < end:  # on its way to that node
            time.sleep(0.05)
        self.assertEqual(Node(SHOP).items("users", key.address), [{"status": "active"}])

    def test_an_entry_by_another_writer_is_ignored(self):
        other = self.node.call("getnewaddress")  # even with permission, it is not the address that the readers trust
        self.node.call("grant", other, "send")
        self.node.call("grant", other, "sessions.write")
        self.node.call("publishfrom", other, "sessions", "forged", {"json": {"type": "grant", "address": "x", "site": "doc2all", "sid": "forged", "at": int(time.time())}})
        self.assertEqual(len(self.node.call("liststreamkeyitems", "sessions", "forged")), 1)
        self.assertIsNone(service.granted(self.node, "forged", "doc2all", 120))
        self.link()
        self.sign_in_with_key()  # and the service still writes from the trusted address


class SecondWebsiteTests(ChainCase):
    def setUp(self):
        super().setUp()
        self.address = self.link().address
        self.sign_in_with_key()

    def test_one_sign_in_opens_both_websites(self):
        shopper, entered, _ = self.enter_shop()
        self.assertEqual(entered.status, 302)
        page = shopper.get("/").page
        self.assertIn("Welcome", page)
        self.assertIn(self.address, page)
        self.assertNotIn(self.user.email, page)

    def test_a_ticket_works_once_even_in_another_browser(self):
        shopper, _, path = self.enter_shop()
        thief = Shopper()
        thief.cookies["shop_state"] = parse_qs(urlparse(path).query)["state"][0]
        refused = thief.get(path)
        self.assertEqual(refused.status, 403)
        self.assertIn("used before", refused.page)

    def test_a_sign_in_that_started_elsewhere_is_refused(self):
        url = urlparse(self.ticket().json()["url"])
        self.assertIn("did not start in this browser", Shopper().get(f"{url.path}?{url.query}").page)

    def test_a_made_up_ticket_is_refused(self):
        shopper = Shopper()
        state = shopper.begin()
        self.assertIn("does not know this ticket", shopper.get(f"/signed-in?ticket=made-up&state={state}").page)

    def test_an_old_ticket_and_one_for_another_site_are_refused(self):
        sid = self.user.sessions.exclude(chain_sid="").get().chain_sid
        for site, at, words in (("shop", time.time() - 90, "too old"), ("doc2all", time.time(), "another website")):
            entry = {"type": "grant", "address": self.address, "site": site, "sid": sid, "at": int(at)}
            self.node.write("sessions", [service.fingerprint(f"ticket-{site}-{sid}"), sid], entry)
            shopper = Shopper()
            state = shopper.begin()
            self.assertIn(words, shopper.get(f"/signed-in?ticket=ticket-{site}-{sid}&state={state}").page)

    def _shop_ends(self, shopper, end):
        self.assertIn("Welcome", shopper.get("/").page)
        end()
        stop = time.monotonic() + 10
        while "Welcome" in shopper.get("/").page:
            self.assertLess(time.monotonic(), stop, "the shop kept the visit open")
            time.sleep(0.05)

    def test_signing_out_of_one_ends_the_other(self):
        self._shop_ends(self.enter_shop()[0], lambda: self.post("/api/sign-out"))

    def test_removing_the_key_ends_the_visit_in_the_shop(self):
        self._shop_ends(self.enter_shop()[0], lambda: ChainKey.objects.get(user=self.user).delete())
        self.assertEqual(self.ticket().status_code, 403)

    def test_tickets_need_a_key_sign_in_and_a_known_site(self):
        other = Client()
        self.assertEqual(self.ticket(client=other).status_code, 401)
        sign_in(other, self.user)  # with a passkey or an emailed code
        self.assertEqual(self.ticket(client=other).json()["error"], "chain_needed")
        for body in ({"site": "http://evil.example", "state": STATE}, {"site": "shop", "state": "x&ticket=1"}, {"site": ["shop"], "state": STATE}):
            self.assertEqual(self.post("/api/sso/ticket", body).json()["error"], "bad_site")
        self.assertTrue(self.ticket().json()["url"].startswith(settings.SSO_SITES["shop"] + "?"))

    def test_every_call_that_uses_the_cookie_needs_the_form_token(self):
        strict = Client(enforce_csrf_checks=True)
        sign_in(strict, self.user, confirmed=True)
        for path in ("/api/sign-in/chain/start", "/api/sign-in/chain/finish", "/api/me/chain-key/link", "/api/sso/ticket"):
            self.assertEqual(self.post(path, {"site": "shop", "state": STATE}, strict).json()["error"], "token", path)
        self.assertEqual(strict.delete("/api/me/chain-key").json()["error"], "token")


class TamperTests(unittest.TestCase):
    """On a chain of its own, because this one is damaged on purpose."""

    def test_a_changed_record_is_noticed(self):
        folder = Path(tempfile.mkdtemp(prefix="doc2all-tamper-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        network = Network(folder, PORT + 300)
        self.addCleanup(network.stop)
        network.start()
        writer, shop = network.nodes[SIGN_IN], network.nodes[SHOP]
        writer.call("publish", "sessions", "visit", {"text": "made-up-original"})
        end = time.monotonic() + 60
        while True:
            item = shop.call("liststreamkeyitems", "sessions", "visit")
            if item and item[0]["confirmations"] > 0:
                break
            self.assertLess(time.monotonic(), end, "never put in a block")
            time.sleep(0.2)
        self.assertIs(shop.call("verifychain", 3, 0, timeout=60), True)
        network.stop(SHOP)
        changed = 0
        for path in (shop.folder / "doc2all" / "blocks").glob("blk*.dat"):
            raw = path.read_bytes()
            if b"made-up-original" in raw:
                path.write_bytes(raw.replace(b"made-up-original", b"made-up-changed!"))
                changed += 1
        self.assertEqual(changed, 1)
        with self.assertRaises(ChainDown):  # the changed copy no longer matches its block, so the node refuses to start
            network.open(SHOP, within=30)
        self.assertIn("Corrupted block database", (shop.folder / "node.log").read_text(encoding="utf-8", errors="replace"))
        self.assertEqual(writer.call("liststreamkeyitems", "sessions", "visit")[0]["data"], {"text": "made-up-original"})  # the other copies stay right
