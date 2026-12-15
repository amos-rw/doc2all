"""The emails Doc2All sends. They carry codes and notices only: never a file name or document content (SR-17).

On a developer's computer they are printed in the server window instead of sent (EMAIL_BACKEND in settings).
"""
from django.conf import settings
from django.core.mail import send_mail

WHY = {
    "register": "to finish creating your Doc2All account",
    "second": "to sign in to Doc2All",
    "reset": "to reset your Doc2All password",
    "email": "to confirm your new email address for Doc2All",
}


def _send(address, subject, lines):
    body = "\n\n".join([*lines, "If this was not you, you can ignore this email, or sign in and secure your account.", "Doc2All"])
    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [address], fail_silently=False)


def code(address, purpose, value):
    _send(address, f"Your Doc2All code: {value}", [f"Your code {WHY[purpose]} is {value}.", "It works once, for 10 minutes. Never give it to anyone."])


def already_registered(address):
    _send(address, "Someone tried to create a Doc2All account with your email",
          ["Your email already has a Doc2All account, so no new account was made.", "If you forgot your password, use Forgot password on the sign-in page."])


def notice(address, title):
    _send(address, f"Doc2All: {title}", [f"{title}.", "Sign in to Doc2All and answer the notice that is pinned in the app."])


def account_deleted(address):
    _send(address, "Your Doc2All account was deleted", ["Your account, your files, your passkeys and your sessions were deleted."])
