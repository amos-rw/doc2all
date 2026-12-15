"""One-time codes sent by email (SR-25, SR-26).

Random, 6 digits, valid 10 minutes, usable once, dead after 5 wrong tries, at most 3 an hour to one address.
Only a keyed hash is kept. A code for an address without an account is made and limited the same way but never
sent, so the answers cannot tell anyone which addresses have accounts.
"""
import hmac
import secrets
from datetime import timedelta

from django.utils import timezone

from core import limits
from core.audit import keyed_hash
from core.errors import Problem

from . import mail
from .models import OneTimeCode

VALID_FOR = timedelta(minutes=10)
MOST_TRIES = 5
PER_ADDRESS_PER_HOUR = 3
PER_NETWORK_PER_HOUR = 10  # one computer cannot flood many mailboxes either


def _hash(row_id, code):
    return keyed_hash(f"code:{row_id}:{code}")


def issue(request, session, purpose, address, user=None, new_email="", password_hash="", send=True):
    """Makes a code for this browser and emails it, within the limits. Earlier codes of the same kind stop working."""
    limits.count("code", request, PER_ADDRESS_PER_HOUR, who=f"email:{address}", message="Too many codes. Try again in an hour.", code="too_many_codes")
    limits.count("code_net", request, PER_NETWORK_PER_HOUR, message="Too many codes. Try again in an hour.", code="too_many_codes")
    OneTimeCode.objects.filter(session=session, purpose=purpose, used_at__isnull=True).update(used_at=timezone.now())
    code = f"{secrets.randbelow(1_000_000):06d}"
    row = OneTimeCode(session=session, purpose=purpose, user=user, new_email=new_email, password_hash=password_hash,
                      expires_at=timezone.now() + VALID_FOR)
    row.code_hash = _hash(row.id, code)
    row.save()
    if send and user is not None:
        mail.code(address, purpose, code)
    return row


def use(session, purpose, code):
    """The code this browser was given for this purpose, if the entry is right. Otherwise refused."""
    row = OneTimeCode.objects.filter(session=session, purpose=purpose).select_related("user").order_by("-created_at").first()
    if row is None:
        raise Problem(400, "bad_code", "That code is not right.")
    if row.used_at or row.wrong_tries >= MOST_TRIES or timezone.now() > row.expires_at:
        raise Problem(400, "code_dead", "That code no longer works. Ask for a new one.")
    code = str(code or "").strip()
    right = row.user is not None and len(code) == 6 and code.isdigit() and hmac.compare_digest(row.code_hash, _hash(row.id, code))
    if not right:
        row.wrong_tries += 1
        row.save(update_fields=["wrong_tries"])
        if row.wrong_tries >= MOST_TRIES:
            raise Problem(400, "code_dead", "That code no longer works. Ask for a new one.")
        raise Problem(400, "bad_code", "That code is not right.")
    row.used_at = timezone.now()
    row.save(update_fields=["used_at"])
    return row


def forget_old():
    OneTimeCode.objects.filter(expires_at__lt=timezone.now() - timedelta(hours=24)).delete()
