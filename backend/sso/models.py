"""Blockchain keys and the short codes a key signs. Private keys never reach the server, so none is here."""
from django.db import models
from django.utils import timezone

from files.models import new_id


class ChainKey(models.Model):
    """Ties a public address on the chain to an account. Only this table knows whose address it is."""

    user = models.OneToOneField("accounts.User", on_delete=models.CASCADE, related_name="chain_key")
    address = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=40)
    added_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)


class ChainRequest(models.Model):
    """A code shown in one browser, waiting for the user's key to sign it. It works once."""

    LINK, SIGN_IN = "link", "sign-in"

    id = models.CharField(primary_key=True, max_length=22, default=new_id, editable=False)
    session = models.ForeignKey("accounts.Session", on_delete=models.CASCADE, related_name="chain_requests")  # the browser that asked
    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE)
    purpose = models.CharField(max_length=8)
    name = models.CharField(max_length=40, blank=True)  # the new key's name, when linking
    code_hash = models.CharField(max_length=64, unique=True)  # keyed hash, never the code
    sid = models.CharField(max_length=32, blank=True)  # the visit's id on the chain, once signed
    expires_at = models.DateTimeField()
    answered_at = models.DateTimeField(null=True, blank=True)
