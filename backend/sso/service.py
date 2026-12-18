"""The sign-in service: gives out codes, checks signatures, and writes on the chain who was let in.

The private key stays with the user. The paper's service keeps a copy of every private key and compares two encrypted
codes; here the service sees a public key and a signature only, so a stolen database signs nobody in.
"""
import hashlib
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from accounts import notices
from accounts.models import Session
from core import audit, limits
from core.errors import Problem

from .chain import DOC2ALL, SIGN_IN, ChainDown, ChainRefused, Node
from .models import ChainKey, ChainRequest

LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no I, O, 0 or 1: they look alike
CODE_LASTS = timedelta(minutes=2)
CODES_PER_HOUR, WRONG_PER_HOUR, TICKETS_PER_HOUR = 20, 20, 60
GRANT_LASTS = 120  # seconds Doc2All accepts what was just written for it
BAD = "The code is wrong or too old, or it was signed with another key. Ask for a new code."


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def message(purpose, code):
    """What the key signs. It names the site and the purpose, so a signature given for one cannot serve another."""
    return f"{settings.SSO_NAME} {purpose} {code}"


def _down():
    return Problem(503, "chain_down", "The blockchain is not answering. Try again later, or sign in another way.")


def ask(request, session, user, purpose, name=""):
    """A new code for this browser. Older ones of this browser stop working."""
    limits.count("chain_code", request, CODES_PER_HOUR, who=f"user:{user.id}")
    try:
        Node(SIGN_IN).call("getinfo")  # say it now, not after the user has signed
    except ChainDown:
        raise _down() from None
    code = "".join(secrets.choice(LETTERS) for _ in range(8))
    session.chain_requests.all().delete()
    ChainRequest.objects.create(session=session, user=user, purpose=purpose, name=name, code_hash=audit.keyed_hash(f"chain:{code}"),
                                expires_at=timezone.now() + CODE_LASTS)
    return {"code": f"{code[:4]}-{code[4:]}", "seconds": int(CODE_LASTS.total_seconds())}


def _refuse(request, user=None):
    limits.add("chain_wrong", request)
    if user:
        audit.record("Blockchain key", "Refused", user.id, actor=user.id)
    raise Problem(400, "bad_signature", BAD)


def _is_active(node, address):
    written = node.items("users", address)
    return bool(written) and written[-1].get("status") == "active"


def answer(request, code, public_key, signature):
    """The user's key answered. Carries no cookie: the signature is the only proof, and it is enough for one code."""
    if limits.recent("chain_wrong", request, timedelta(hours=1)).count() >= WRONG_PER_HOUR:
        raise Problem(429, "too_many", "Too many tries. Try again later.")
    code = re.sub(r"[\s-]", "", code).upper() if isinstance(code, str) and len(code) <= 20 else ""
    waiting = ChainRequest.objects.select_related("user").filter(code_hash=audit.keyed_hash(f"chain:{code}"), answered_at__isnull=True,
                                                                 expires_at__gt=timezone.now()).first()
    shaped = (isinstance(public_key, str) and re.fullmatch(r"0[23][0-9a-f]{64}", public_key)
              and isinstance(signature, str) and re.fullmatch(r"[A-Za-z0-9+/]{87}=", signature))
    if waiting is None or not shaped:
        _refuse(request)
    node, user = Node(SIGN_IN), waiting.user
    try:
        address = node.call("validateaddress", public_key).get("address", "")
        if not address or node.call("verifymessage", address, signature, message(waiting.purpose, code)) is not True:
            _refuse(request, user)
        if waiting.purpose == ChainRequest.SIGN_IN:
            key = ChainKey.objects.filter(user=user).first()
            if key is None or key.address != address or not _is_active(node, address):
                _refuse(request, user)
        # Claimed in one step: of two answers at the same moment, one wins.
        sid = secrets.token_hex(16)
        if ChainRequest.objects.filter(pk=waiting.pk, answered_at__isnull=True).update(answered_at=timezone.now(), sid=sid) != 1:
            _refuse(request, user)
        if waiting.purpose == ChainRequest.LINK:
            _link(node, user, address, waiting.name)
            waiting.delete()
            return
        _grant(node, [sid], address, settings.SSO_NAME, sid)
    except ChainDown:
        raise _down() from None
    except ChainRefused:
        _refuse(request, user)
    ChainKey.objects.filter(user=user).update(last_used_at=timezone.now())


def _link(node, user, address, name):
    if node.items("users", address):  # an address serves one account, once: a removed one never comes back
        raise Problem(400, "key_used", "This key was used before. Make a new one.")
    try:
        with transaction.atomic():
            ChainKey.objects.create(user=user, address=address, name=name)
    except IntegrityError:
        raise Problem(400, "has_key", "This account already has a blockchain key. Remove it first.") from None
    try:
        node.write("users", address, {"status": "active"})
    except (ChainDown, ChainRefused):
        ChainKey.objects.filter(user=user, address=address).delete()
        raise
    notices.security(user, "chain_key_added", name=name)
    audit.record("Blockchain key added", target=user.id, actor=user.id)


def _grant(node, keys, address, site, sid):
    node.write("sessions", keys, {"type": "grant", "address": address, "site": site, "sid": sid, "at": int(timezone.now().timestamp())})


def granted(node, key, site, within):
    """Reads this website's own node: the fresh entry under `key` for this site, or None. An ended visit gives None."""
    now = timezone.now().timestamp()
    found = [i for i in node.items("sessions", key) if i.get("type") == "grant" and i.get("site") == site and -5 <= now - i.get("at", 0) <= within]
    if not found or any(i.get("type") == "end" for i in node.items("sessions", found[0]["sid"])):
        return None
    return found[0]


def let_in(session):
    """Has the key signed, and does Doc2All's own node show it? Returns the visit's id, or None while waiting."""
    waiting = session.chain_requests.filter(purpose=ChainRequest.SIGN_IN).first()
    if waiting is None or (waiting.answered_at is None and waiting.expires_at <= timezone.now()):
        raise Problem(400, "expired", "The code is too old. Ask for a new one.")
    if waiting.answered_at is None:
        return None
    key = ChainKey.objects.filter(user=waiting.user).first()
    try:
        entry = granted(Node(DOC2ALL), waiting.sid, settings.SSO_NAME, GRANT_LASTS)
    except ChainDown:
        raise _down() from None
    if entry is None or key is None or entry["address"] != key.address:
        if timezone.now() - waiting.answered_at > timedelta(seconds=30):
            raise Problem(400, "expired", "The blockchain did not confirm it. Ask for a new code.")
        return None
    if ChainRequest.objects.filter(pk=waiting.pk).delete()[0] != 1:  # used once
        raise Problem(400, "expired", "The code is too old. Ask for a new one.")
    return waiting.sid


def ticket(request, session, user, site):
    """One entrance to another website, without signing in again. The chain gets only the ticket's hash."""
    key = ChainKey.objects.filter(user=user).first()
    if not session.chain_sid or key is None:
        raise Problem(403, "chain_needed", "Sign in with your blockchain key to open other websites.")
    limits.count("chain_ticket", request, TICKETS_PER_HOUR, who=f"user:{user.id}")
    value, node = secrets.token_urlsafe(32), Node(SIGN_IN)
    try:
        if not _is_active(node, key.address):
            raise Problem(403, "chain_needed", "This blockchain key was removed.")
        _grant(node, [fingerprint(value), session.chain_sid], key.address, site, session.chain_sid)
    except (ChainDown, ChainRefused):
        raise _down() from None
    audit.record("Open another website", target=site, actor=user.id)
    return value


def _write_or_note(stream, key, data, actor):
    """An end that could not be written is noted: the other website then lets go by itself after 15 minutes."""
    try:
        Node(SIGN_IN).write(stream, key, data)
    except (ChainDown, ChainRefused):
        audit.record("Blockchain end", "Not written", actor, actor=actor)


@receiver(post_delete, sender=Session)
def _visit_ended(instance, **_):
    """However a session ends (sign-out, idle, new password, deleted account), the other websites let go too."""
    if instance.chain_sid:
        _write_or_note("sessions", instance.chain_sid, {"type": "end"}, instance.user_id or "")


@receiver(post_delete, sender=ChainKey)
def _key_removed(instance, **_):
    """A removed key opens nothing more, and the visits it opened on other websites end."""
    actor = instance.user_id or ""
    _write_or_note("users", instance.address, {"status": "removed"}, actor)
    for session in Session.objects.filter(user_id=instance.user_id).exclude(chain_sid=""):
        _write_or_note("sessions", session.chain_sid, {"type": "end"}, actor)
        Session.objects.filter(pk=session.pk).update(chain_sid="")
