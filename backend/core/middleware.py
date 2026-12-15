"""Request guards for the single-user loopback prototype."""
from __future__ import annotations

from urllib.parse import urlsplit

from django.conf import settings
from django.http import JsonResponse

SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


class LoopbackOriginMiddleware:
    """Reject state-changing browser requests from other web origins.

    The API has no authentication and binds to 127.0.0.1, but any web page the
    user visits can still send a cross-site ``POST`` (for example a
    ``text/plain`` form) to localhost. Browsers attach an ``Origin`` header to
    such requests, so unsafe methods are refused unless the origin is a loopback
    host. Requests without an ``Origin`` header (curl, scripts, tests) pass.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self.allowed_hosts = {
            host.lower() for host in getattr(settings, "GRANDEE_ALLOWED_ORIGIN_HOSTS", [])
        }

    def __call__(self, request):
        if request.method not in SAFE_METHODS and request.path.startswith("/api/"):
            origin = request.headers.get("Origin")
            if origin is not None and not self._allowed(origin):
                return JsonResponse(
                    {"detail": "Cross-origin requests are not allowed."}, status=403
                )
        return self.get_response(request)

    def _allowed(self, origin: str) -> bool:
        if origin == "null":
            return False
        try:
            host = (urlsplit(origin).hostname or "").lower()
        except ValueError:
            return False
        return host in self.allowed_hosts
