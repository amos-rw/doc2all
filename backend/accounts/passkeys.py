"""Passkeys with WebAuthn (SR-28): a new random challenge each time that works once, our own domain only, and only the
public key is kept. The private key never leaves the person's device."""
import json
from datetime import timedelta

import webauthn
from django.conf import settings
from django.utils import timezone
from webauthn.helpers import bytes_to_base64url, options_to_json_dict
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                      UserVerificationRequirement)

from core.errors import Problem

from .models import Passkey

CHALLENGE_LIFE = timedelta(minutes=5)
FAILED = "The passkey did not work. Try again."


def _keep(session, challenge, purpose):
    session.challenge = bytes_to_base64url(challenge)
    session.challenge_for = purpose
    session.challenge_at = timezone.now()
    session.save(update_fields=["challenge", "challenge_for", "challenge_at"])


def _take(session, purpose):
    """The challenge given to this session for this purpose. Taken away at once: it works once."""
    challenge, wanted, given = session.challenge, session.challenge_for, session.challenge_at
    session.challenge, session.challenge_for, session.challenge_at = "", "", None
    session.save(update_fields=["challenge", "challenge_for", "challenge_at"])
    if not challenge or wanted != purpose or given is None or timezone.now() - given > CHALLENGE_LIFE:
        raise Problem(400, "passkey_failed", FAILED)
    return webauthn.base64url_to_bytes(challenge)


def sign_in_options(session, user, purpose):
    keys = list(user.passkeys.all())
    if not keys:
        raise Problem(400, "no_passkey", "This account has no passkey yet.")
    options = webauthn.generate_authentication_options(
        rp_id=settings.WEBAUTHN_RP_ID, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(k.credential_id)) for k in keys])
    _keep(session, options.challenge, purpose)
    return options_to_json_dict(options)


def check(session, user, purpose, answer):
    """The passkey answer is right for one of this user's passkeys. Returns that passkey."""
    challenge = _take(session, purpose)
    try:
        credential = answer if isinstance(answer, dict) else json.loads(str(answer))
        key = user.passkeys.get(credential_id=str(credential.get("id", "")))
        checked = webauthn.verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=settings.WEBAUTHN_RP_ID,
            expected_origin=settings.WEBAUTHN_ORIGINS, credential_public_key=bytes(key.public_key),
            credential_current_sign_count=key.sign_count, require_user_verification=True)
    except (Passkey.DoesNotExist, WebAuthnException, ValueError, TypeError, KeyError, AttributeError):
        raise Problem(400, "passkey_failed", FAILED) from None
    key.sign_count = checked.new_sign_count
    key.last_used_at = timezone.now()
    key.save(update_fields=["sign_count", "last_used_at"])
    return key


def new_options(session, user):
    options = webauthn.generate_registration_options(
        rp_id=settings.WEBAUTHN_RP_ID, rp_name="Doc2All", user_name=user.email, user_id=user.id.encode(),
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED,
                                                               user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(k.credential_id)) for k in user.passkeys.all()])
    _keep(session, options.challenge, "add")
    return options_to_json_dict(options)


def add(session, user, answer, name):
    challenge = _take(session, "add")
    try:
        credential = answer if isinstance(answer, dict) else json.loads(str(answer))
        made = webauthn.verify_registration_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=settings.WEBAUTHN_RP_ID,
            expected_origin=settings.WEBAUTHN_ORIGINS, require_user_verification=True)
    except (WebAuthnException, ValueError, TypeError, KeyError, AttributeError):
        raise Problem(400, "passkey_failed", FAILED) from None
    credential_id = bytes_to_base64url(made.credential_id)
    if Passkey.objects.filter(credential_id=credential_id).exists():
        raise Problem(400, "passkey_failed", FAILED)
    return Passkey.objects.create(user=user, credential_id=credential_id, public_key=made.credential_public_key,
                                  sign_count=made.sign_count, name=name)
