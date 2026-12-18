"""Getting in, a forgotten password, my account, notices and the administrator pages
(docs/design/server-interfaces.md). Answers look like docs/design/api-examples.md."""
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.middleware.csrf import get_token
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from core import audit, limits
from core.csrf import FormToken
from core.errors import Problem
from core.models import AuditLine
from files import storage
from files.models import Job, StoredFile

from . import auth, codes, mail, notices, passkeys
from .models import KnownDevice, Notice, OneTimeCode, Session, User

OPEN = [FormToken]
HALF = [FormToken, auth.PasswordDone]
CONFIRMED = [FormToken, auth.Confirmed]
ADMIN = [FormToken, auth.Administrator]
FAILS_BEFORE_LOCK = 5  # SR-02: 5 failed sign-ins in 10 minutes lock the account for 15 minutes
FAIL_WINDOW, LOCKED_FOR = timedelta(minutes=10), timedelta(minutes=15)
NETWORK_FAILS = 20  # one network address trying many accounts is refused too
DUMMY_HASH = make_password("doc2all-no-such-account")  # a wrong email takes as long as a wrong password


def _ms(moment):
    return int(moment.timestamp() * 1000) if moment else None


def _data(request):
    return request.data if isinstance(request.data, dict) else {}


def _email(value):
    email = str(value or "").strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise Problem(400, "bad_email", "Enter an email address.")
    return email


def _password(value):
    password = value if isinstance(value, str) else ""
    if len(password) < 12:  # SR-01
        raise Problem(400, "weak_password", "Use 12 or more characters.")
    if len(password) > 200:
        raise Problem(400, "weak_password", "Use 200 characters or fewer.")
    return make_password(password)  # Argon2id


def _mask(email):
    name, domain = email.split("@", 1)
    return f"{name[0]}***@{domain}"


def _session(request):
    return auth.current(request._request if hasattr(request, "_request") else request)


def session_info(request):
    session = _session(request)
    token = get_token(request._request if hasattr(request, "_request") else request)
    if session is None or session.user is None or session.stage not in (Session.PASSWORD, Session.SIGNED_IN):
        return {"state": "signed_out", "formToken": token}
    user = session.user
    signed_in = session.stage == Session.SIGNED_IN
    return {"state": "signed_in" if signed_in else "password_done", "formToken": token, "email": user.email, "emailMasked": _mask(user.email),
            "role": user.role if signed_in else None, "methods": {"passkey": user.passkeys.exists(), "emailCode": user.email_code_step,
                                                                        "chainKey": hasattr(user, "chain_key")}}


def _remember_device(request, user):
    """True when this browser is new for this user. Only a hash of the cookie's random value is kept (SR-29)."""
    value_hash = auth.digest(auth.device_value(request._request))
    device, made = KnownDevice.objects.get_or_create(user=user, device_hash=value_hash, defaults={"device_name": auth.device_name(request)})
    if not made:
        device.last_seen_at = timezone.now()
        device.save(update_fields=["last_seen_at"])
    return made


def _complete(request, user):
    """Both steps done: a new session key, and a notice when the device is new."""
    had_devices = user.devices.exists()
    session = auth.begin(request._request, user, Session.SIGNED_IN)
    session.second_step_at = timezone.now()
    session.save(update_fields=["second_step_at"])
    if _remember_device(request, user) and had_devices:
        notices.security(user, "new_device")
    audit.record("Sign-in", target=user.id, actor=user.id)
    return Response(session_info(request))


# ---------- getting in ----------

@api_view(["GET"])
@permission_classes(OPEN)
def session(request):
    return Response(session_info(request))


@api_view(["POST"])
@permission_classes(OPEN)
def register(request):
    data = _data(request)
    email, password_hash = _email(data.get("email")), _password(data.get("password"))
    session = auth.anonymous(request._request)
    user = User.objects.filter(email=email).first()
    if user and user.email_confirmed_at:  # the same answer; its owner is told instead (SR-26)
        codes.issue(request, session, OneTimeCode.REGISTER, email, send=False)
        mail.already_registered(email)
    else:
        user = user or User.objects.create(email=email, password_hash="!")  # "!" never matches: no password until confirmed
        codes.issue(request, session, OneTimeCode.REGISTER, email, user=user, password_hash=password_hash)
    return Response({"next": "code"})


@api_view(["POST"])
@permission_classes(OPEN)
def register_confirm(request):
    data = _data(request)
    email = _email(data.get("email"))
    session = _session(request)
    if session is None:
        raise Problem(400, "bad_code", "That code is not right.")
    row = codes.use(session, OneTimeCode.REGISTER, data.get("code"))
    user = row.user
    if user.email != email:
        raise Problem(400, "bad_code", "That code is not right.")
    user.email_confirmed_at = timezone.now()
    user.password_hash = row.password_hash  # the password given in this browser, with this code
    user.password_changed_at = timezone.now()
    user.save(update_fields=["email_confirmed_at", "password_hash", "password_changed_at"])
    _remember_device(request, user)
    auth.end(request._request)
    audit.record("Create account", target=user.id, actor=user.id)
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes(OPEN)
def sign_in(request):
    data = _data(request)
    email = str(data.get("email") or "").strip().lower()[:254]
    who = f"email:{email}"
    lock = limits.recent("signin_lock", request, LOCKED_FOR, who).order_by("-at").first()
    if lock:
        wait = int((lock.at + LOCKED_FOR - timezone.now()).total_seconds()) + 1
        raise Problem(429, "locked", "Too many tries. Try again in 15 minutes.", extra={"retryAfterSeconds": wait})
    if limits.recent("signin_net", request, FAIL_WINDOW).count() >= NETWORK_FAILS:
        raise Problem(429, "too_many", "Too many tries. Try again later.")
    password = data.get("password") if isinstance(data.get("password"), str) else ""
    user = User.objects.filter(email=email, email_confirmed_at__isnull=False).first()
    right = check_password(password[:200], user.password_hash) if user else (check_password(password[:200], DUMMY_HASH) and False)
    if not right:
        limits.add("signin_fail", request, who)
        limits.add("signin_net", request)
        if user:
            audit.record("Sign-in", "Refused", user.id, actor=user.id)
        if limits.recent("signin_fail", request, FAIL_WINDOW, who).count() >= FAILS_BEFORE_LOCK:
            limits.add("signin_lock", request, who)
            limits.recent("signin_fail", request, FAIL_WINDOW, who).delete()
            raise Problem(429, "locked", "Too many tries. Try again in 15 minutes.", extra={"retryAfterSeconds": int(LOCKED_FOR.total_seconds())})
        raise Problem(400, "wrong", "Email or password is not right.")
    limits.recent("signin_fail", request, FAIL_WINDOW, who).delete()
    auth.begin(request._request, user, Session.PASSWORD)  # no access yet: the second step is still needed (SR-27)
    return Response(session_info(request))


@api_view(["POST"])
@permission_classes(HALF)
def passkey_options(request):
    """Used to sign in, and again to confirm a change when already signed in."""
    session = request.auth
    purpose = "confirm" if session.stage == Session.SIGNED_IN else "signin"
    return Response({"challenge": passkeys.sign_in_options(session, session.user, purpose)})


@api_view(["POST"])
@permission_classes(HALF)
def sign_in_passkey(request):
    session = request.auth
    if session.stage == Session.SIGNED_IN:
        return Response(session_info(request))
    passkeys.check(session, session.user, "signin", _data(request).get("answer"))
    return _complete(request, session.user)


@api_view(["POST"])
@permission_classes(HALF)
def send_code(request):
    """Used to sign in, and again to confirm a change when already signed in."""
    session = request.auth
    user = session.user
    if not user.email_code_step:
        raise Problem(400, "codes_off", "Email codes are switched off. Use your passkey.")
    codes.issue(request, session, OneTimeCode.SECOND, user.email, user=user)
    return Response({"sentTo": _mask(user.email)})


@api_view(["POST"])
@permission_classes(HALF)
def sign_in_code(request):
    session = request.auth
    if session.stage == Session.SIGNED_IN:
        return Response(session_info(request))
    if not session.user.email_code_step:
        raise Problem(400, "codes_off", "Email codes are switched off. Use your passkey.")
    codes.use(session, OneTimeCode.SECOND, _data(request).get("code"))
    return _complete(request, session.user)


@api_view(["POST"])
@permission_classes(HALF)
def sign_out(request):
    audit.record("Sign-out", target=request.auth.user_id, actor=request.auth.user_id)
    auth.end(request._request)
    return Response(session_info(request))


# ---------- forgot password ----------

def _reset_session(request):
    session = _session(request)
    if session is None or session.stage != Session.RESET:
        raise Problem(403, "not_proven", "Start the reset again.")
    return session


@api_view(["POST"])
@permission_classes(OPEN)
def forgot_password(request):
    email = _email(_data(request).get("email"))
    user = User.objects.filter(email=email, email_confirmed_at__isnull=False).first()
    session = auth.begin(request._request, user, Session.RESET)  # a reset opens nothing else (SR-26)
    codes.issue(request, session, OneTimeCode.RESET, email, user=user)  # no account: the same answer, nothing sent
    return Response({"next": "code"})


@api_view(["POST"])
@permission_classes(OPEN)
def reset_code(request):
    data = _data(request)
    email = _email(data.get("email"))
    session = _reset_session(request)
    row = codes.use(session, OneTimeCode.RESET, data.get("code"))
    if row.user.email != email:
        raise Problem(400, "bad_code", "That code is not right.")
    session.reset_code_done = True
    session.save(update_fields=["reset_code_done"])
    needed = row.user.passkeys.exists()  # someone in the mailbox still cannot take the account (SR-26)
    return Response({"passkeyNeeded": needed, "challenge": passkeys.sign_in_options(session, row.user, "reset") if needed else None})


@api_view(["POST"])
@permission_classes(OPEN)
def reset_passkey(request):
    session = _reset_session(request)
    if not session.reset_code_done:
        raise Problem(403, "code_first", "Enter the emailed code first.")
    passkeys.check(session, session.user, "reset", _data(request).get("answer"))
    session.reset_passkey_done = True
    session.save(update_fields=["reset_passkey_done"])
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes(OPEN)
def reset_password(request):
    session = _reset_session(request)
    user = session.user
    if user is None or not session.reset_code_done or (user.passkeys.exists() and not session.reset_passkey_done):
        raise Problem(403, "not_proven", "Start the reset again.")
    user.password_hash = _password(_data(request).get("password"))
    user.password_changed_at = timezone.now()
    user.save(update_fields=["password_hash", "password_changed_at"])
    user.sessions.all().delete()  # every session ends (SR-26)
    auth.end(request._request)
    limits.recent("signin_lock", request, LOCKED_FOR, f"email:{user.email}").delete()
    notices.security(user, "password_changed")
    audit.record("Password reset", target=user.id, actor=user.id)
    return Response({"ok": True})


# ---------- my account ----------

@api_view(["GET", "DELETE"])
def me_or_delete(request):
    """GET /api/me reads my account; DELETE /api/me deletes it, and needs the second step again."""
    if request.method == "DELETE":
        auth.Confirmed().has_permission(request, None)
        return _delete_account(request)
    return _me(request)


def _me(request):
    user, here = request.user, request.auth
    sessions = user.sessions.filter(stage=Session.SIGNED_IN).order_by("-last_seen_at")
    return Response({
        "email": user.email,
        "settings": {"fileNotices": user.file_notices, "finishSound": user.finish_sound},
        "emailCode": user.email_code_step,
        "passwordChangedAt": _ms(user.password_changed_at),
        "passkeys": [{"id": k.id, "name": k.name, "addedAt": _ms(k.added_at)} for k in user.passkeys.order_by("added_at")],
        "sessions": [{"id": s.id, "device": s.device_name or "Browser", "lastSeenAt": _ms(s.last_seen_at), "current": s.pk == here.pk} for s in sessions],
    })


@api_view(["PATCH"])
def change_settings(request):
    user, data = request.user, _data(request)
    for key, field in (("fileNotices", "file_notices"), ("finishSound", "finish_sound")):  # only these two (SR-29)
        if isinstance(data.get(key), bool):
            setattr(user, field, data[key])
    user.save(update_fields=["file_notices", "finish_sound"])
    return Response({"fileNotices": user.file_notices, "finishSound": user.finish_sound})


@api_view(["DELETE"])
def sign_out_device(request, session_id):
    other = request.user.sessions.filter(pk=session_id, stage=Session.SIGNED_IN).first()
    if other is None:
        raise Problem(404, "not_found", "Not found.")
    if other.pk == request.auth.pk:
        raise Problem(400, "current", "Use Sign out for this device.")
    other.delete()
    audit.record("Sign out device", target=request.user.id, actor=request.user.id)
    return Response({"ok": True})


@api_view(["POST"])
def confirm(request):
    """The second step again. It counts for 5 minutes (SR-27)."""
    session, user, data = request.auth, request.user, _data(request)
    if data.get("method") == "passkey":
        passkeys.check(session, user, "confirm", data.get("answer"))
    else:
        if not user.email_code_step:
            raise Problem(400, "codes_off", "Email codes are switched off. Use your passkey.")
        codes.use(session, OneTimeCode.SECOND, data.get("code"))
    session.confirmed_at = timezone.now()
    session.save(update_fields=["confirmed_at"])
    return Response({"confirmedUntil": _ms(session.confirmed_at + auth.CONFIRMED_FOR)})


@api_view(["PUT"])
@permission_classes(CONFIRMED)
def change_password(request):
    user = request.user
    user.password_hash = _password(_data(request).get("password"))
    user.password_changed_at = timezone.now()
    user.save(update_fields=["password_hash", "password_changed_at"])
    user.sessions.exclude(pk=request.auth.pk).delete()
    notices.security(user, "password_changed")
    audit.record("Password changed", target=user.id, actor=user.id)
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes(CONFIRMED)
def change_email(request):
    new = _email(_data(request).get("email"))
    taken = User.objects.filter(email=new).exists()  # the same answer; that code can never be right
    codes.issue(request, request.auth, OneTimeCode.EMAIL, new, user=None if taken else request.user, new_email=new)
    return Response({"next": "code"})


@api_view(["POST"])
@permission_classes(CONFIRMED)
def confirm_email(request):
    user = request.user
    row = codes.use(request.auth, OneTimeCode.EMAIL, _data(request).get("code"))
    if row.user_id != user.id or User.objects.filter(email=row.new_email).exists():
        raise Problem(400, "bad_code", "That code is not right.")
    old = user.email
    user.email = row.new_email
    user.save(update_fields=["email"])
    notices.security(user, "email_changed", email_to=old)  # the old address is told (SR-29)
    audit.record("Email changed", target=user.id, actor=user.id)
    return Response({"email": user.email})


@api_view(["POST"])
@permission_classes(CONFIRMED)
def new_passkey_options(request):
    return Response({"challenge": passkeys.new_options(request.auth, request.user)})


@api_view(["POST"])
@permission_classes(CONFIRMED)
def add_passkey(request):
    data = _data(request)
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(data.get("name") or "")).strip()[:40]
    if not name:
        raise Problem(400, "no_name", "Give the passkey a name.")
    key = passkeys.add(request.auth, request.user, data.get("answer"), name)
    notices.security(request.user, "passkey_added", name=name)
    audit.record("Passkey added", target=key.id, actor=request.user.id)
    return Response({"id": key.id, "name": key.name, "addedAt": _ms(key.added_at)})


@api_view(["DELETE"])
@permission_classes(CONFIRMED)
def remove_passkey(request, passkey_id):
    user = request.user
    key = user.passkeys.filter(pk=passkey_id).first()
    if key is None:
        raise Problem(404, "not_found", "Not found.")
    if not user.email_code_step and user.passkeys.count() <= 2:  # SR-28: never lose the last way in
        raise Problem(400, "keep_two", "Email codes are off, so two passkeys must stay. Switch email codes on first.")
    key.delete()
    notices.security(user, "passkey_removed", name=key.name)
    audit.record("Passkey removed", target=passkey_id, actor=user.id)
    return Response({"ok": True})


@api_view(["PUT"])
@permission_classes(CONFIRMED)
def set_email_code(request):
    user = request.user
    allowed = _data(request).get("allowed") is True
    if not allowed and user.passkeys.count() < 2:
        raise Problem(400, "need_two_passkeys", "Add a second passkey before you switch email codes off.")
    user.email_code_step = allowed
    user.save(update_fields=["email_code_step"])
    notices.security(user, "codes_on" if allowed else "codes_off")
    audit.record("Email codes changed", target=user.id, actor=user.id)
    return Response({"emailCode": allowed})


def _delete_account(request):
    """Files, passkeys and sessions go at once. The audit log keeps the random id only (SR-18)."""
    user = request.user
    audit.record("Delete account", target=user.id, actor=user.id)
    for upload in StoredFile.objects.filter(owner=user, job__isnull=True):
        storage.remove_with_results(upload)
    StoredFile.objects.filter(owner=user).delete()
    address = user.email
    user.delete()
    auth.end(request._request)
    mail.account_deleted(address)
    return Response({"ok": True})


# ---------- notices ----------

@api_view(["GET"])
def notice_list(request):
    user = request.user
    found = Notice.objects.filter(user=user).select_related("file").order_by("-created_at")[:100]
    items = [notices.shown(n, _ms) for n in found if n.kind in notices.SECURITY or user.file_notices]
    return Response({"items": items})


@api_view(["POST"])
def notices_read(request):
    Notice.objects.filter(user=request.user, read_at__isnull=True).update(read_at=timezone.now())
    return Response({"ok": True})


def _my_notice(request, notice_id):
    notice = Notice.objects.filter(pk=notice_id, user=request.user).first()
    if notice is None:
        raise Problem(404, "not_found", "Not found.")
    return notice


@api_view(["POST"])
@permission_classes(CONFIRMED)
def notice_mine(request, notice_id):
    """Asks for the second step: a person at an open computer cannot hide a security notice (SR-27)."""
    notice = _my_notice(request, notice_id)
    now = timezone.now()
    Notice.objects.filter(pk=notice.pk).update(pinned=False, answer="mine", answered_at=now, read_at=notice.read_at or now)
    return Response({"ok": True})


@api_view(["POST"])
def notice_not_mine(request, notice_id):
    notice = _my_notice(request, notice_id)
    now = timezone.now()
    Notice.objects.filter(pk=notice.pk).update(pinned=False, answer="not_mine", answered_at=now, read_at=notice.read_at or now)
    request.user.sessions.exclude(pk=request.auth.pk).delete()
    audit.record("Secure account", target=request.user.id, actor=request.user.id)
    return Response({"next": "change_password"})


# ---------- administrator ----------

@api_view(["GET"])
@permission_classes(ADMIN)
def admin_audit(request):
    lines = AuditLine.objects.order_by("-pk")[:500]
    return Response({"lines": [{"id": str(line.pk), "at": _ms(line.at), "userId": line.actor_id, "action": line.action,
                                "targetId": line.target_id, "result": line.result} for line in lines]})


@api_view(["GET"])
@permission_classes(ADMIN)
def admin_records(request):
    """Ids, times and results only: never a file name or content (SR-06)."""
    users = [{"id": u.id, "role": u.role, "createdAt": _ms(u.created_at),
              "files": StoredFile.objects.filter(owner=u, job__isnull=True, deleted_at__isnull=True).count(),
              "jobs": Job.objects.filter(owner=u).count()} for u in User.objects.filter(email_confirmed_at__isnull=False).order_by("created_at")]
    jobs = [{"id": j.id, "userId": j.owner_id or "", "action": ", ".join(j.actions), "result": getattr(getattr(j, "report", None), "result", j.status),
             "at": _ms(j.started_at)} for j in Job.objects.select_related("report").order_by("-started_at")[:200]]
    return Response({"users": users, "jobs": jobs})
