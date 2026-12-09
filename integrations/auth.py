"""Bearer authentication for the API views."""
from functools import wraps

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from .models import ApiKey


def error(status: int, message: str, **extra) -> JsonResponse:
    return JsonResponse({"error": message, **extra}, status=status)


def require_api_key(view):
    """Let a request in on a live key, and scope it to that key's restaurant.

    The restaurant comes from the key and from nothing else: a field in the
    request naming another tenant has nowhere to be read from.
    """

    @csrf_exempt
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        scheme, _, raw = request.headers.get("Authorization", "").partition(" ")
        key = ApiKey.authenticate(raw.strip()) if scheme.lower() == "bearer" else None
        if key is None:
            response = error(401, "Clave ausente, invalida o revocada.")
            response["WWW-Authenticate"] = "Bearer"
            return response
        key.touch()
        request.api_key = key
        request.restaurant = key.restaurant
        return view(request, *args, **kwargs)

    return wrapped
