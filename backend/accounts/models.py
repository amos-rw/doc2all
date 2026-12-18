"""Accounts, passkeys, one-time codes, sessions, known devices and notices (docs/design/data-model.md).

Nothing secret is kept as it is: passwords, codes, session keys and device values are stored only as hashes.
"""
from django.db import models
from django.utils import timezone

from files.models import new_id


class User(models.Model):
    USER, ADMIN = "user", "admin"

    id = models.CharField(primary_key=True, max_length=22, default=new_id, editable=False)  # random, 128 bits
    email = models.EmailField(max_length=254, unique=True)
    email_confirmed_at = models.DateTimeField(null=True, blank=True)  # empty until the emailed code is entered
    password_hash = models.CharField(max_length=200)  # Argon2id (SR-01)
    password_changed_at = models.DateTimeField(default=timezone.now)
    role = models.CharField(max_length=8, default=USER)  # given only by a command on the server (SR-06)
    email_code_step = models.BooleanField(default=True)  # off only with two passkeys or more (SR-28)
    file_notices = models.BooleanField(default=True)
    finish_sound = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    is_authenticated = True  # for Django REST framework


class Passkey(models.Model):
    id = models.CharField(primary_key=True, max_length=22, default=new_id, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="passkeys")
    credential_id = models.CharField(max_length=1400, unique=True)  # base64url, which key the device used
    public_key = models.BinaryField()  # the public half only (SR-28)
    sign_count = models.PositiveBigIntegerField(default=0)  # helps notice a copied key
    name = models.CharField(max_length=40)
    added_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)


class Session(models.Model):
    """One browser's visit. The key lives in an HTTP-only cookie; only its hash is here (SR-03)."""

    ANON, PASSWORD, SIGNED_IN, RESET = "anon", "password", "signed_in", "reset"

    id = models.CharField(primary_key=True, max_length=22, default=new_id, editable=False)  # shown in Settings, never the key
    key_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.CASCADE, related_name="sessions")
    stage = models.CharField(max_length=10, default=ANON)
    second_step_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)  # second step done again: counts 5 minutes (SR-27)
    challenge = models.CharField(max_length=100, blank=True)  # a passkey challenge, works once (SR-28)
    challenge_for = models.CharField(max_length=10, blank=True)
    challenge_at = models.DateTimeField(null=True, blank=True)
    reset_code_done = models.BooleanField(default=False)
    reset_passkey_done = models.BooleanField(default=False)
    device_name = models.CharField(max_length=40, blank=True)
    chain_sid = models.CharField(max_length=32, blank=True)  # this visit's id on the blockchain, when a blockchain key opened it
    created_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)


class OneTimeCode(models.Model):
    """A code sent by email (SR-25). A row without a user stands for an address that has no account: it behaves the
    same way, and no code for it is right (SR-26)."""

    REGISTER, SECOND, RESET, EMAIL = "register", "second", "reset", "email"

    id = models.CharField(primary_key=True, max_length=22, default=new_id, editable=False)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.CASCADE, related_name="codes")
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name="codes")  # the browser that asked
    purpose = models.CharField(max_length=10)
    new_email = models.EmailField(max_length=254, blank=True)  # only for an email change
    password_hash = models.CharField(max_length=200, blank=True)  # registration only: the password given with this code
    code_hash = models.CharField(max_length=64)  # keyed hash, never the code
    expires_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)


class KnownDevice(models.Model):
    """A browser this user signed in from before, known by a random value in a cookie (SR-29)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="devices")
    device_hash = models.CharField(max_length=64)
    device_name = models.CharField(max_length=40, blank=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "device_hash"], name="one_row_per_device")]


class Notice(models.Model):
    """What the bell shows. The words come from the kind (SR-29)."""

    id = models.CharField(primary_key=True, max_length=22, default=new_id, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notices")
    kind = models.CharField(max_length=24)
    name = models.CharField(max_length=40, blank=True)  # a passkey's name, for its notice
    file = models.ForeignKey("files.StoredFile", null=True, blank=True, on_delete=models.CASCADE)  # file notices only
    pinned = models.BooleanField(default=False)
    answer = models.CharField(max_length=8, blank=True)  # mine or not_mine
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
