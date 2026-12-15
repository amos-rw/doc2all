from django.conf import settings
from django.http import Http404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from . import tools


@api_view(["GET"])
@permission_classes([])
def dev_health(request):
    """A helper for developers: is the server up, and are the processing programs installed?

    It exists only in development mode and never says where anything is on the computer.
    """
    if not settings.DEBUG:
        raise Http404
    return Response({"server": "ok", "tools": {name: tools.find(name) is not None for name in tools.PROGRAMS}})
