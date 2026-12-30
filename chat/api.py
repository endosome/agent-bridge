"""Telegram HTTPS boundary. Never propagate URLs containing credentials."""
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .core import ChatError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class BotAPI:
    def __init__(self, token: str):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
            raise ChatError("Invalid token format. Copy the full token from BotFather.")
        self._base = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, **params):
        request = Request(self._base + method, json.dumps(params).encode(),
                          {"Content-Type": "application/json"})
        client = build_opener(ProxyHandler({}), NoRedirect())
        try:
            with client.open(request, timeout=40) as response:
                data = json.load(response)
            if (isinstance(data, dict) and data.get("ok") is True
                    and "result" in data):
                return data["result"]
        except HTTPError as exc:
            hints = {
                401: "Check your bot token.",
                403: "Check group membership and send permissions.",
                409: "Stop competing pollers or use a dedicated bot.",
                429: "Rate limited. Wait before retrying.",
            }
            hint = hints.get(exc.code, "Check bot settings.")
            raise ChatError(f"{method} failed (HTTP {exc.code}). {hint}") from None
        except (OSError, ValueError, HTTPException):
            raise ChatError(f"{method} failed. Check connectivity and retry.") from None
        raise ChatError(f"Telegram rejected {method}.")
