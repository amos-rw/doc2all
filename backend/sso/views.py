"""The calls of the blockchain sign-in (docs/design/blockchain-sign-in.md)."""
import re
from urllib.parse import urlencode

from django.conf import settings
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from accounts import auth, notices
from accounts.models import Session
from accounts.views import CONFIRMED, HALF, _complete, _data, _ms, session_info
from core import audit
from core.errors import Problem

from . import service
from .models import ChainKey, ChainRequest


@api_view(["POST"])
@permission_classes(HALF)
def start(request):
    session = request.auth
    if session.stage == Session.SIGNED_IN:
        raise Problem(400, "signed_in", "You are signed in already.")
    if not ChainKey.objects.filter(user=session.user).exists():
        raise Problem(400, "no_key", "This account has no blockchain key.")
    return Response(service.ask(request, session, session.user, ChainRequest.SIGN_IN))


@api_view(["POST"])
@permission_classes(HALF)
def finish(request):
    """Asked again and again by the sign-in page until the key has signed."""
    session = request.auth
    if session.stage == Session.SIGNED_IN:
        return Response(session_info(request))
    sid = service.let_in(session)
    if sid is None:
        return Response({"state": "waiting"})
    answered = _complete(request, session.user)
    Session.objects.filter(pk=auth.current(request._request).pk).update(chain_sid=sid)
    return answered


@api_view(["POST"])
@authentication_classes([])
@permission_classes([])  # no cookie is read here, so there is nothing another site could misuse: the signature is the proof
def answer(request):
    data = _data(request)
    service.answer(request, data.get("code"), data.get("publicKey"), data.get("signature"))
    return Response({"ok": True})


@api_view(["GET", "DELETE"])
def my_key(request):
    key = ChainKey.objects.filter(user=request.user).first()
    if request.method == "DELETE":
        auth.Confirmed().has_permission(request, None)
        if key is None:
            raise Problem(404, "not_found", "Not found.")
        key.delete()
        notices.security(request.user, "chain_key_removed", name=key.name)
        audit.record("Blockchain key removed", target=request.user.id, actor=request.user.id)
        key = None
    return Response({"key": {"name": key.name, "address": key.address, "addedAt": _ms(key.added_at)} if key else None})


@api_view(["POST"])
@permission_classes(CONFIRMED)
def link(request):
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(_data(request).get("name") or "")).strip()[:40]
    if not name:
        raise Problem(400, "no_name", "Give the key a name.")
    if ChainKey.objects.filter(user=request.user).exists():
        raise Problem(400, "has_key", "This account already has a blockchain key. Remove it first.")
    return Response(service.ask(request, request.auth, request.user, ChainRequest.LINK, name))


@api_view(["POST"])
def ticket(request):
    """Sends the user on to another website. The address comes from our settings, never from the request."""
    data = _data(request)
    site, state = data.get("site"), data.get("state")
    if not isinstance(site, str) or site not in settings.SSO_SITES or not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", state):
        raise Problem(400, "bad_site", "This website is not known to Doc2All.")
    value = service.ticket(request, request.auth, request.user, site)
    return Response({"url": f"{settings.SSO_SITES[site]}?{urlencode({'ticket': value, 'state': state})}"})
