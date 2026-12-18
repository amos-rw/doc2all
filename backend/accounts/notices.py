"""Notices (SR-29). Security changes and a sign-in on a new device are pinned until answered and also emailed.
Notices about files stay in the app."""
from . import mail
from .models import Notice

SECURITY = {
    "new_device": "Someone signed in on a new device",
    "password_changed": "Your password was changed",
    "email_changed": "Your email was changed",
    "passkey_added": "A passkey was added: {name}",
    "passkey_removed": "A passkey was removed: {name}",
    "chain_key_added": "A blockchain key was added: {name}",
    "chain_key_removed": "A blockchain key was removed: {name}",
    "codes_on": "Email codes were switched on",
    "codes_off": "Email codes were switched off",
}


def security(user, kind, name="", email_to=None):
    """Pins a security notice and emails it, to `email_to` when given (an email change goes to the old address)."""
    Notice.objects.create(user=user, kind=kind, name=name, pinned=True)
    mail.notice(email_to or user.email, SECURITY[kind].format(name=name))


def file_ready(user_id, stored_file):
    Notice.objects.create(user_id=user_id, kind="file_ready", file=stored_file)


def shown(notice, ms):
    is_security = notice.kind in SECURITY
    if is_security:
        title = SECURITY[notice.kind].format(name=notice.name)
        detail = {"mine": "You said this was you.", "not_mine": "You said this was not you. Other devices were signed out."}.get(
            notice.answer, "We told your old address." if notice.kind == "email_changed" and notice.pinned else "Was this you? This stays here until you answer.")
    else:
        title = f"{notice.file.shown_name} is ready" if notice.file else "A file is ready"
        detail = "Shown here in the app only."
    return {"id": notice.id, "kind": "security" if is_security else "file", "title": title, "security": is_security,
            "pinned": notice.pinned, "read": notice.read_at is not None, "at": ms(notice.created_at), "detail": detail}
