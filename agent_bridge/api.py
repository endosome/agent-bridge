"""Telegram HTTPS boundary. Never propagate URLs containing credentials."""
import json
import re
import time
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .core import BridgeError, RateLimited, TransientError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class BotAPI:
    def __init__(self, token: str):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
            raise BridgeError("Invalid token format. Copy the full token from BotFather.")
        self._base = f"https://api.telegram.org/bot{token}/"
        self.clock_offset = 0.0     # Telegram's clock minus this machine's

    def _note_time(self, response) -> None:
        try:
            stamp = parsedate_to_datetime(response.headers.get("Date"))
            self.clock_offset = stamp.timestamp() - time.time()
        except (AttributeError, TypeError, ValueError, OverflowError, IndexError):
            pass                    # keep the last good reading

    def call(self, method: str, **params):
        request = Request(self._base + method, json.dumps(params).encode(),
                          {"Content-Type": "application/json"})
        client = build_opener(ProxyHandler({}), NoRedirect())
        try:
            with client.open(request, timeout=40) as response:
                self._note_time(response)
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
            if exc.code == 400:
                moved = _parameters(exc).get("migrate_to_chat_id")
                if isinstance(moved, int):
                    hint = f"The group has a new id: {moved}. Restart with --room-id."
            text = f"{method} failed (HTTP {exc.code}). {hint}"
            if exc.code == 429:
                raise RateLimited(text, _retry_after(exc)) from None
            if exc.code >= 500:
                raise TransientError(text, _retry_after(exc)) from None
            raise BridgeError(text) from None
        except (OSError, ValueError, HTTPException):
            raise TransientError(
                f"{method} failed. Check connectivity and retry.") from None
        raise BridgeError(f"Telegram rejected {method}.")


def _parameters(exc: HTTPError) -> dict:
    """The machine-readable part of an error reply, if there is one."""
    try:
        found = json.load(exc)["parameters"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError,
            HTTPException):
        return {}
    return found if isinstance(found, dict) else {}


def _retry_after(exc: HTTPError) -> float:
    """How long Telegram asks a rate-limited caller to wait, if it says."""
    try:
        seconds = float(_parameters(exc).get("retry_after", 0))
    except (ValueError, TypeError):
        return 0.0
    return min(max(seconds, 0.0), 300.0)
