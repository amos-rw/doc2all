"""Sessions and "who may ask" (docs/design/server-interfaces.md).

The session key is a random value in an HTTP-only cookie. The database keeps only its hash, so a copy of the database
cannot be used to sign in. A new key is given at every step of signing in (SR-03, SR-27).
"""
import hashlib
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.middleware.csrf import rotate_token
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission

from core.errors import Problem

from .models import Session

SESSION_COOKIE = "doc2all_session"
DEVICE_COOKIE = "doc2all_device"
IDLE = timedelta(minutes=30)  # SR-03
CONFIRMED_FOR = timedelta(minutes=5)  # SR-27


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def device_name(request):
    """A short, plain name for Settings, from the browser's own description. Never trusted for anything else."""
    agent = request.META.get("HTTP_USER_AGENT", "")
    browser = next((name for key, name in (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if key in agent), "Browser")
    system = next((name for key, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Mac OS", "Mac"), ("Linux", "Linux")) if key in agent), "")
    return re.sub(r"[^A-Za-z ]", "", f"{browser} on {system}" if system else browser)[:40]


def current(request):
    """The live session of this browser, or None. A session idle for 30 minutes is ended here."""
    if hasattr(request, "_doc2all_session"):
        return request._doc2all_session
    found = None
    key = request.COOKIES.get(SESSION_COOKIE, "")
    if 20 <= len(key) <= 100:
        found = Session.objects.select_related("user").filter(key_hash=digest(key)).first()
        if found and timezone.now() - found.last_seen_at > IDLE:
            found.delete()
            found = None
        elif found and timezone.now() - found.last_seen_at > timedelta(seconds=30):
            found.last_seen_at = timezone.now()
            found.save(update_fields=["last_seen_at"])
    request._doc2all_session = found
    return found


def begin(request, user=None, stage=Session.ANON):
    """A new session with a new key, ending the one this browser had (no fixed session ids)."""
    old = current(request)
    if old:
        old.delete()
    key = secrets.token_urlsafe(32)
    session = Session.objects.create(key_hash=digest(key), user=user, stage=stage, device_name=device_name(request))
    request._doc2all_session = session
    request._doc2all_new_key = key
    rotate_token(request)  # a new form token too
    return session


def anonymous(request):
    """This browser's session for signing up or resetting a password, made if there is none."""
    session = current(request)
    if session is None or session.user_id and session.stage != Session.RESET:
        session = begin(request)
    return session


def end(request):
    session = current(request)
    if session:
        session.delete()
    request._doc2all_session = None
    request._doc2all_new_key = ""


def device_value(request):
    """The random value that names this browser, made if it has none (SR-29). Only its hash is ever stored."""
    value = request.COOKIES.get(DEVICE_COOKIE, "")
    if not 20 <= len(value) <= 100:
        value = getattr(request, "_doc2all_new_device", "") or secrets.token_urlsafe(32)
        request._doc2all_new_device = value
    return value


class Cookies:
    """Writes the session and device cookies that a call changed."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        secure = not settings.DEBUG
        key = getattr(request, "_doc2all_new_key", None)
        if key:
            response.set_cookie(SESSION_COOKIE, key, httponly=True, secure=secure, samesite="Strict")
        elif key == "":
            response.delete_cookie(SESSION_COOKIE, samesite="Strict")
        device = getattr(request, "_doc2all_new_device", "")
        if device:
            response.set_cookie(DEVICE_COOKIE, device, max_age=400 * 24 * 3600, httponly=True, secure=secure, samesite="Strict")
        return response


class SessionCookie(BaseAuthentication):
    """request.user is the signed-in user (both steps done), else None. request.auth is the session, at any stage."""

    def authenticate(self, request):
        session = current(request._request)
        if session is None:
            return None
        return (session.user if session.stage == Session.SIGNED_IN else None, session)


def _session(request):
    return request.auth if isinstance(request.auth, Session) else None


class PasswordDone(BasePermission):
    """The password was right; the second step may still be waiting."""

    def has_permission(self, request, view):
        session = _session(request)
        if session is None or session.user_id is None or session.stage not in (Session.PASSWORD, Session.SIGNED_IN):
            raise Problem(401, "sign_in", "Sign in first.")
        return True


class SignedIn(BasePermission):
    """Both steps done. The default for every call that is not marked open (SR-07)."""

    def has_permission(self, request, view):
        if request.user is None:
            raise Problem(401, "sign_in", "Sign in first.")
        return True


class Confirmed(SignedIn):
    """Signed in, and the second step was done again in the last 5 minutes (SR-27)."""

    def has_permission(self, request, view):
        super().has_permission(request, view)
        confirmed = request.auth.confirmed_at
        if confirmed is None or timezone.now() - confirmed > CONFIRMED_FOR:
            raise Problem(403, "confirm", "Do your second step again.")
        return True


class Administrator(SignedIn):
    """Without the role the answer is "not found", as for any other page that is not yours (SR-06)."""

    def has_permission(self, request, view):
        super().has_permission(request, view)
        if request.user.role != request.user.ADMIN:
            raise Problem(404, "not_found", "Not found.")
        return True
