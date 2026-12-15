"""URL configuration: the JSON API plus a small static entry for the built SPA."""
from django.http import JsonResponse
from django.urls import path

from core.api import api

urlpatterns = [
    path("api/health", lambda request: JsonResponse({"status": "ok"}), name="health"),
    path("api/", api.urls),
]
