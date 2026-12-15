"""Test helpers: a confirmed made-up user and a signed-in browser, without going through the sign-in screens."""
import secrets

from django.contrib.auth.hashers import make_password
from django.utils import timezone

from . import auth
from .models import Session, User

PASSWORD = "made-up test password 1"  # made-up test password


def make_user(email="owner@example.com", role=User.USER, password=PASSWORD):
    return User.objects.create(email=email, role=role, email_confirmed_at=timezone.now(), password_hash=make_password(password))


def sign_in(client, user, confirmed=False):
    """Gives `client` a session with both steps done (and the second step done again, when `confirmed`)."""
    key = secrets.token_urlsafe(32)
    session = Session.objects.create(key_hash=auth.digest(key), user=user, stage=Session.SIGNED_IN, second_step_at=timezone.now(),
                                     confirmed_at=timezone.now() if confirmed else None)
    client.cookies[auth.SESSION_COOKIE] = key
    return session
