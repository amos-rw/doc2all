"""Accounts, one test (or more) per security requirement and abuse case (docs/02-doc2all-report.md, 3.5 and 3.6).
All emails, passwords and passkeys here are made up."""
import json
import re
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import get_resolver
from django.utils import timezone

from core.models import AuditLine
from files import attacks
from files.models import StoredFile

from .models import KnownDevice, Notice, OneTimeCode, Passkey, Session, User
from .soft_passkey import SoftPasskey
from .testing import PASSWORD, make_user, sign_in

NEW_PASSWORD = "another made-up password"  # made-up test password


def last_code(to=None):
    for message in reversed(mail.outbox):
        if to is None or message.to == [to]:
            found = re.search(r"code: (\d{6})", message.subject)
            if found:
                return found.group(1)
    return None


class AccountCase(TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp(prefix="doc2all-test-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        overrides = override_settings(PRIVATE_FILES_DIR=folder, JOBS_INLINE=True)
        overrides.enable()
        self.addCleanup(overrides.disable)

    def post(self, path, body=None, client=None):
        return (client or self.client).post(path, json.dumps(body or {}), content_type="application/json")

    def put(self, path, body, client=None):
        return (client or self.client).put(path, json.dumps(body), content_type="application/json")

    def password_step(self, email="owner@example.com", password=PASSWORD, client=None):
        return self.post("/api/sign-in", {"email": email, "password": password}, client)

    def full_sign_in(self, email="owner@example.com", client=None):
        self.assertEqual(self.password_step(email, client=client).status_code, 200)
        self.assertEqual(self.post("/api/sign-in/code/send", client=client).status_code, 200)
        return self.post("/api/sign-in/code", {"code": last_code(email)}, client)

    def confirm(self, client=None):
        self.post("/api/sign-in/code/send", client=client)
        return self.post("/api/me/confirm", {"method": "code", "code": last_code()}, client)

    def add_passkey(self, device, name="Laptop", client=None):
        options = self.post("/api/me/passkeys/options", client=client).json()["challenge"]
        return self.post("/api/me/passkeys", {"challenge": options, "answer": device.create(options), "name": name}, client)


class RegisterTests(AccountCase):
    def test_create_confirm_and_the_password_is_only_a_slow_hash(self):  # FR-09, SR-01
        self.assertEqual(self.post("/api/register", {"email": "New@Example.com", "password": NEW_PASSWORD}).json(), {"next": "code"})
        self.assertEqual(self.password_step("new@example.com", NEW_PASSWORD).status_code, 400)  # not before the code
        self.assertEqual(self.post("/api/register/confirm", {"email": "new@example.com", "code": last_code()}).json(), {"ok": True})
        user = User.objects.get(email="new@example.com")
        self.assertTrue(user.password_hash.startswith("argon2$argon2id$"))
        self.assertNotIn(NEW_PASSWORD, user.password_hash)
        self.assertEqual(self.password_step("new@example.com", NEW_PASSWORD).json()["state"], "password_done")

    def test_a_short_password_is_refused(self):  # SR-01
        self.assertEqual(self.post("/api/register", {"email": "a@example.com", "password": "short pass"}).json()["error"], "weak_password")

    def test_a_known_email_gets_the_same_answer_and_its_owner_is_told(self):  # SR-26, AC-15
        make_user("taken@example.com")
        answer = self.post("/api/register", {"email": "taken@example.com", "password": NEW_PASSWORD})
        self.assertEqual(answer.json(), {"next": "code"})
        self.assertIsNone(last_code())
        self.assertIn("already has a Doc2All account", mail.outbox[-1].body)
        for guess in ("000000", "123456"):
            self.assertEqual(self.post("/api/register/confirm", {"email": "taken@example.com", "code": guess}).json()["error"], "bad_code")

    def test_someone_else_registering_the_same_email_cannot_set_the_password(self):
        self.post("/api/register", {"email": "new@example.com", "password": NEW_PASSWORD})
        mine = last_code()
        other = Client()
        self.post("/api/register", {"email": "new@example.com", "password": "the other person's password"}, other)
        self.assertEqual(self.post("/api/register/confirm", {"email": "new@example.com", "code": mine}).status_code, 200)
        self.assertEqual(self.password_step("new@example.com", "the other person's password").status_code, 400)
        self.assertEqual(self.password_step("new@example.com", NEW_PASSWORD).status_code, 200)


class SignInTests(AccountCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_the_password_alone_gives_no_access(self):  # SR-27, AC-14
        self.assertEqual(self.password_step().json()["state"], "password_done")
        self.assertEqual(self.client.get("/api/history").status_code, 401)
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_a_wrong_email_and_a_wrong_password_get_the_same_answer(self):  # SR-02
        wrong_email = self.password_step("nobody@example.com").json()
        wrong_password = self.password_step(password=NEW_PASSWORD).json()
        self.assertEqual(wrong_email, wrong_password)

    def test_five_wrong_tries_lock_the_account_for_15_minutes(self):  # SR-02, AC-07
        answers = [self.password_step(password=f"wrong password {n}").status_code for n in range(5)]
        self.assertEqual(answers, [400, 400, 400, 400, 429])
        locked = self.password_step()  # even the right password
        self.assertEqual(locked.status_code, 429)
        self.assertGreater(locked.json()["retryAfterSeconds"], 800)
        self.assertEqual(AuditLine.objects.filter(action="Sign-in", result="Refused", actor_id=self.user.id).count(), 5)

    def test_the_code_completes_the_sign_in_with_a_new_session_key(self):  # SR-25, SR-27
        self.password_step()
        half_key = self.client.cookies["doc2all_session"].value
        self.assertEqual(self.post("/api/sign-in/code/send").json(), {"sentTo": "o***@example.com"})
        answer = self.post("/api/sign-in/code", {"code": last_code()})
        self.assertEqual(answer.json()["state"], "signed_in")
        self.assertNotEqual(self.client.cookies["doc2all_session"].value, half_key)
        self.assertEqual(self.client.get("/api/history").status_code, 200)
        stale = Client()
        stale.cookies["doc2all_session"] = half_key
        self.assertEqual(stale.get("/api/history").status_code, 401)

    def test_codes_work_once_die_after_five_tries_and_three_an_hour(self):  # SR-25, AC-13
        self.password_step()
        self.post("/api/sign-in/code/send")
        code = last_code()
        wrong = "000000" if code != "000000" else "111111"
        answers = [self.post("/api/sign-in/code", {"code": wrong}).json()["error"] for _ in range(5)]
        self.assertEqual(answers, ["bad_code"] * 4 + ["code_dead"])
        self.assertEqual(self.post("/api/sign-in/code", {"code": code}).json()["error"], "code_dead")
        self.post("/api/sign-in/code/send")
        self.assertEqual(self.post("/api/sign-in/code/send").status_code, 200)  # the third this hour
        self.assertEqual(self.post("/api/sign-in/code/send").json()["error"], "too_many_codes")
        self.assertFalse(OneTimeCode.objects.filter(code_hash__contains=code).exists())  # only keyed hashes are kept

    def test_a_used_code_does_not_work_again(self):  # SR-25
        self.full_sign_in()
        code = last_code()
        self.post("/api/sign-out")
        self.password_step()
        self.assertEqual(self.post("/api/sign-in/code", {"code": code}).json()["error"], "bad_code")

    def test_a_session_ends_after_30_minutes_idle_and_at_sign_out(self):  # SR-03, AC-08
        self.full_sign_in()
        Session.objects.update(last_seen_at=timezone.now() - timedelta(minutes=31))
        self.assertEqual(self.client.get("/api/history").status_code, 401)
        self.full_sign_in()
        key = self.client.cookies["doc2all_session"].value
        self.post("/api/sign-out")
        again = Client()
        again.cookies["doc2all_session"] = key
        self.assertEqual(again.get("/api/history").status_code, 401)

    def test_a_new_device_is_pinned_and_emailed_a_known_one_is_not(self):  # SR-29
        KnownDevice.objects.create(user=self.user, device_hash="an earlier device")
        self.full_sign_in()
        notice = Notice.objects.get(user=self.user)
        self.assertEqual((notice.kind, notice.pinned), ("new_device", True))
        self.assertIn("new device", mail.outbox[-1].subject)
        self.post("/api/sign-out")
        self.full_sign_in()  # the same browser: its device cookie is known now
        self.assertEqual(Notice.objects.filter(user=self.user).count(), 1)


class PasskeyTests(AccountCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.device = SoftPasskey()
        sign_in(self.client, self.user, confirmed=True)
        self.assertEqual(self.add_passkey(self.device).status_code, 200)
        self.client = Client()

    def passkey_step(self, device=None, **fake_site):
        options = self.post("/api/sign-in/passkey/options").json()["challenge"]
        answer = (device or self.device).get(options, **fake_site)
        return self.post("/api/sign-in/passkey", {"challenge": options, "answer": answer}), answer

    def test_only_the_public_key_is_kept_and_the_owner_is_told(self):  # SR-28, SR-29
        key = Passkey.objects.get(user=self.user)
        self.assertEqual(len(bytes(key.public_key)), 77)  # a COSE public key, nothing private
        self.assertTrue(Notice.objects.filter(user=self.user, kind="passkey_added", pinned=True).exists())

    def test_sign_in_with_the_passkey(self):  # FR-11, SR-28
        self.password_step()
        answer, _ = self.passkey_step()
        self.assertEqual(answer.json()["state"], "signed_in")

    def test_an_old_answer_and_another_site_are_refused(self):  # SR-28, AC-16
        self.password_step()
        _, used = self.passkey_step(origin="https://doc2all.example.net")  # a fake site's page
        self.assertEqual(self.client.get("/api/history").status_code, 401)
        _, used = self.passkey_step(rp_id="doc2all.example.net")
        self.assertEqual(self.client.get("/api/history").status_code, 401)
        self.post("/api/sign-in/passkey/options")
        replay = self.post("/api/sign-in/passkey", {"answer": used})  # an answer to an earlier challenge
        self.assertEqual(replay.json()["error"], "passkey_failed")
        self.assertEqual(self.passkey_step(SoftPasskey())[0].json()["error"], "passkey_failed")  # a key that is not this account's

    def test_a_reset_needs_the_passkey_too(self):  # SR-26, AC-15
        self.post("/api/password/forgot", {"email": "owner@example.com"})
        answer = self.post("/api/password/reset/code", {"email": "owner@example.com", "code": last_code()}).json()
        self.assertTrue(answer["passkeyNeeded"])
        self.assertEqual(self.post("/api/password/reset", {"password": NEW_PASSWORD}).json()["error"], "not_proven")
        self.post("/api/password/reset/passkey", {"answer": self.device.get(answer["challenge"])})
        self.assertEqual(self.post("/api/password/reset", {"password": NEW_PASSWORD}).json(), {"ok": True})

    def test_the_last_way_in_cannot_be_removed(self):  # SR-28
        sign_in(self.client, self.user, confirmed=True)
        self.assertEqual(self.put("/api/me/email-code", {"allowed": False}).json()["error"], "need_two_passkeys")
        self.add_passkey(SoftPasskey(), "Phone")
        self.assertEqual(self.put("/api/me/email-code", {"allowed": False}).json(), {"emailCode": False})
        first = Passkey.objects.filter(user=self.user).first()
        self.assertEqual(self.client.delete(f"/api/me/passkeys/{first.id}").json()["error"], "keep_two")


class ResetTests(AccountCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_an_unknown_email_gets_the_same_answer_and_no_code_works(self):  # SR-26, AC-15
        self.assertEqual(self.post("/api/password/forgot", {"email": "nobody@example.com"}).json(), {"next": "code"})
        self.assertEqual(mail.outbox, [])
        answers = [self.post("/api/password/reset/code", {"email": "nobody@example.com", "code": f"{n:06d}"}).json()["error"] for n in range(5)]
        self.assertEqual(answers, ["bad_code"] * 4 + ["code_dead"])  # exactly like a real code

    def test_a_reset_ends_every_session_and_tells_the_user(self):  # SR-26
        elsewhere = Client()
        sign_in(elsewhere, self.user)
        self.post("/api/password/forgot", {"email": "owner@example.com"})
        self.assertEqual(self.post("/api/password/reset/code", {"email": "owner@example.com", "code": last_code()}).json()["passkeyNeeded"], False)
        self.assertEqual(self.post("/api/password/reset", {"password": NEW_PASSWORD}).json(), {"ok": True})
        self.assertEqual(elsewhere.get("/api/history").status_code, 401)
        self.assertIn("password was changed", mail.outbox[-1].subject)
        self.assertEqual(self.password_step(password=NEW_PASSWORD).status_code, 200)

    def test_the_reset_code_opens_nothing_else(self):  # SR-26
        self.post("/api/password/forgot", {"email": "owner@example.com"})
        self.post("/api/password/reset/code", {"email": "owner@example.com", "code": last_code()})
        self.assertEqual(self.client.get("/api/history").status_code, 401)
        self.assertEqual(self.post("/api/sign-in/code/send").status_code, 401)


class ConfirmedChangeTests(AccountCase):
    """AC-18: an open session cannot change how the account signs in, or delete it, without the second step again."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.full_sign_in()

    def test_changes_need_the_second_step_again(self):  # SR-27
        notice = Notice.objects.create(user=self.user, kind="new_device", pinned=True)
        tries = [self.put("/api/me/password", {"password": NEW_PASSWORD}), self.client.delete("/api/me"),
                 self.post("/api/me/passkeys/options"), self.put("/api/me/email-code", {"allowed": True}),
                 self.post("/api/me/email", {"email": "other@example.com"}), self.post(f"/api/notices/{notice.id}/mine")]
        self.assertEqual({t.json()["error"] for t in tries}, {"confirm"})
        self.assertEqual(self.confirm().status_code, 200)
        self.assertEqual(self.put("/api/me/password", {"password": NEW_PASSWORD}).json(), {"ok": True})
        Session.objects.update(confirmed_at=timezone.now() - timedelta(minutes=6))  # it counts 5 minutes
        self.assertEqual(self.client.delete("/api/me").json()["error"], "confirm")

    def test_a_password_change_ends_other_sessions_and_is_pinned(self):  # SR-29
        elsewhere = Client()
        sign_in(elsewhere, self.user)
        self.confirm()
        self.put("/api/me/password", {"password": NEW_PASSWORD})
        self.assertEqual(elsewhere.get("/api/history").status_code, 401)
        self.assertEqual(self.client.get("/api/history").status_code, 200)
        self.assertTrue(Notice.objects.filter(user=self.user, kind="password_changed", pinned=True).exists())

    def test_an_email_change_tells_the_old_address(self):  # SR-29
        self.confirm()
        self.post("/api/me/email", {"email": "new@example.com"})
        self.assertEqual(self.post("/api/me/email/confirm", {"code": last_code("new@example.com")}).json(), {"email": "new@example.com"})
        self.assertEqual(mail.outbox[-1].to, ["owner@example.com"])

    def test_not_mine_ends_the_other_sessions(self):  # SR-29
        elsewhere = Client()
        sign_in(elsewhere, self.user)
        notice = Notice.objects.create(user=self.user, kind="new_device", pinned=True)
        self.assertEqual(self.post(f"/api/notices/{notice.id}/not-mine").json(), {"next": "change_password"})
        self.assertEqual(elsewhere.get("/api/history").status_code, 401)

    def test_deleting_the_account_removes_everything_but_the_anonymous_log(self):  # FR-12, SR-18
        self.client.post("/api/files", {"file": SimpleUploadedFile("letter.pdf", attacks.pdf_pages())})
        self.confirm()
        self.assertEqual(self.client.delete("/api/me").json(), {"ok": True})
        self.assertFalse(User.objects.filter(pk=self.user.id).exists())
        self.assertEqual(StoredFile.objects.count(), 0)
        self.assertTrue(AuditLine.objects.filter(actor_id=self.user.id, action="Delete account").exists())
        self.assertFalse(any("owner@example.com" in str(v) for v in AuditLine.objects.values_list("actor_id", "target_id", "action")))
        self.assertIn("deleted", mail.outbox[-1].subject)


class AccessTests(AccountCase):
    OPEN = {"session", "register", "register/confirm", "sign-in", "password/forgot", "password/reset/code", "password/reset/passkey",
            "password/reset", "dev/health",
            "chain/answer"}  # reads no cookie: the signature is the proof (sso/tests.py)

    def test_every_other_call_needs_a_sign_in(self):  # SR-07, AC-01
        for pattern in [p for group in get_resolver().url_patterns for p in group.url_patterns]:  # every app, also new ones
            route = str(pattern.pattern)
            if route in self.OPEN:
                continue
            path = "/api/" + re.sub(r"<str:\w+>", "x" * 22, route)
            for method in ("get", "post", "put", "patch", "delete"):
                with self.subTest(path=path, method=method):
                    self.assertIn(getattr(self.client, method)(path).status_code, (401, 405))

    def test_another_users_file_is_not_found(self):  # SR-04, AC-02
        owner, other = make_user(), make_user("other@example.com")
        sign_in(self.client, owner)
        file = self.client.post("/api/files", {"file": SimpleUploadedFile("letter.pdf", attacks.pdf_pages())}).json()
        job = self.post("/api/jobs", {"fileId": file["id"], "actions": ["convert"]}).json()["id"]
        stranger = Client()
        sign_in(stranger, other)
        for path in (f"/api/files/{file['id']}/download", f"/api/files/{file['id']}/check", f"/api/jobs/{job}", f"/api/jobs/{job}/report"):
            with self.subTest(path):
                self.assertEqual(stranger.get(path).status_code, 404)
        self.assertEqual(stranger.delete(f"/api/files/{file['id']}").status_code, 404)
        self.assertEqual(stranger.delete(f"/api/history/{job}").status_code, 404)
        self.assertEqual(stranger.get("/api/history").json(), {"items": []})
        self.assertEqual(self.post("/api/jobs", {"fileId": file["id"], "actions": ["convert"]}, stranger).status_code, 404)

    def test_administrator_pages_need_the_role_and_show_no_names(self):  # SR-06, AC-10
        sign_in(self.client, make_user())
        self.client.post("/api/files", {"file": SimpleUploadedFile("private-letter.pdf", attacks.pdf_pages())})
        self.assertEqual(self.client.get("/api/admin/records").status_code, 404)
        admin = Client()
        sign_in(admin, make_user("boss@example.com", role=User.ADMIN))
        for path in ("/api/admin/records", "/api/admin/audit"):
            answer = admin.get(path)
            self.assertEqual(answer.status_code, 200)
            self.assertNotIn("private-letter", answer.content.decode())
            self.assertNotIn("owner@example.com", answer.content.decode())
