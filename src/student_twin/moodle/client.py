"""A small client for Moodle's REST web services.

Uses the same service the official Moodle mobile app uses
(`moodle_mobile_app`), because it is the one most institutions leave
switched on, and it lets a STUDENT read their own data with their own
token - no admin involvement. Every function called here is one the
mobile app itself calls.

Moodle reports most errors with HTTP 200 and an `exception` body, so
every response is checked for that shape rather than trusting the status.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

MOBILE_SERVICE = "moodle_mobile_app"
TIMEOUT = httpx.Timeout(20.0, connect=10.0)

#: Moodle error codes that deserve a sentence a student can act on.
_HINTS = {
    "invalidlogin": "Check the username and password. If your college signs you in "
                    "with Google or Microsoft, use the 'paste a token' option instead.",
    "enablewsdescription": "Web services are switched off on this Moodle. Use the "
                           "calendar link option instead.",
    "servicenotavailable": "This Moodle does not allow the mobile app service. Use the "
                           "calendar link option instead.",
    "invalidtoken": "The token was rejected. Copy it again from Moodle > Preferences > "
                    "Security keys (the 'Moodle mobile web service' row).",
    "accessexception": "Your account is not allowed to call this part of Moodle.",
    "sitemaintenance": "Moodle is in maintenance mode. Try again later.",
    "usernotfullysetup": "Finish setting up your Moodle profile in the browser first.",
}


class MoodleError(RuntimeError):
    def __init__(self, message: str, code: str = "moodle_error", hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.hint = hint if hint is not None else _HINTS.get(code)


def normalise_site(url: str) -> str:
    """'moodle.college.edu/' -> 'https://moodle.college.edu'.

    Also strips a trailing '/login/index.php' or '/my/' that people paste
    straight from the address bar.
    """
    u = (url or "").strip()
    if not u:
        raise MoodleError("Enter your Moodle site address.", "bad_site")
    if "://" not in u:
        u = "https://" + u
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise MoodleError(f"{url!r} is not a web address.", "bad_site")
    path = p.path
    for tail in ("/login/index.php", "/my/index.php", "/my/", "/my", "/index.php"):
        if path.endswith(tail):
            path = path[: -len(tail)]
            break
    return f"{p.scheme}://{p.netloc}{path}".rstrip("/")


def _flatten(prefix: str, value: Any, out: dict[str, str]) -> None:
    """Moodle's REST format: lists and dicts become name[0][key]=value."""
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(f"{prefix}[{k}]", v, out)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _flatten(f"{prefix}[{i}]", v, out)
    elif isinstance(value, bool):
        out[prefix] = "1" if value else "0"
    elif value is not None:
        out[prefix] = str(value)


def _check(body: Any) -> Any:
    if isinstance(body, dict) and ("exception" in body or "errorcode" in body):
        code = str(body.get("errorcode") or "moodle_error")
        msg = str(body.get("message") or body.get("error") or code)
        raise MoodleError(msg, code)
    return body


def _post(http: httpx.Client, url: str, data: dict[str, str]) -> Any:
    try:
        res = http.post(url, data=data)
    except httpx.HTTPError as exc:
        raise MoodleError(f"Could not reach {url.split('/login')[0].split('/webservice')[0]}: "
                          f"{exc.__class__.__name__}.", "unreachable",
                          "Check the address and your internet connection.") from exc
    if res.status_code in (404, 405):
        raise MoodleError("That address does not look like a Moodle site (404).", "not_moodle",
                          "Use the address you see in the browser on the Moodle home page.")
    if res.status_code >= 400:
        raise MoodleError(f"Moodle answered HTTP {res.status_code}.", "http_error")
    try:
        body = res.json()
    except ValueError as exc:
        raise MoodleError("Moodle did not answer with data. The address may be wrong, or "
                          "the site may put a login page in front of its web services.",
                          "not_moodle") from exc
    return _check(body)


def get_token(site: str, username: str, password: str,
              http: httpx.Client | None = None) -> str:
    """Exchange a username and password for a mobile-service token.

    The password goes to the student's own Moodle and nowhere else; it is
    not stored.
    """
    own = http is None
    http = http or httpx.Client(timeout=TIMEOUT, follow_redirects=True)
    try:
        body = _post(http, normalise_site(site) + "/login/token.php",
                     {"username": username, "password": password,
                      "service": MOBILE_SERVICE})
    finally:
        if own:
            http.close()
    token = body.get("token") if isinstance(body, dict) else None
    if not token:
        code = str((body or {}).get("errorcode") or "invalidlogin")
        raise MoodleError(str((body or {}).get("error") or "Login failed."), code)
    return str(token)


class MoodleClient:
    def __init__(self, site: str, token: str, http: httpx.Client | None = None) -> None:
        self.site = normalise_site(site)
        self.token = token
        self._own = http is None
        self.http = http or httpx.Client(timeout=TIMEOUT, follow_redirects=True)

    def call(self, wsfunction: str, **params: Any) -> Any:
        data = {"wstoken": self.token, "wsfunction": wsfunction,
                "moodlewsrestformat": "json"}
        for k, v in params.items():
            _flatten(k, v, data)
        return _post(self.http, self.site + "/webservice/rest/server.php", data)

    def close(self) -> None:
        if self._own:
            self.http.close()

    def __enter__(self) -> "MoodleClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def fetch_ics(url: str, http: httpx.Client | None = None) -> str:
    """Download a Moodle calendar export (Calendar > Export > Get calendar URL)."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://", "webcal://")):
        raise MoodleError("Paste the full calendar URL Moodle gives you.", "bad_ics")
    u = "https://" + u[len("webcal://"):] if u.startswith("webcal://") else u
    own = http is None
    http = http or httpx.Client(timeout=TIMEOUT, follow_redirects=True)
    try:
        res = http.get(u)
    except httpx.HTTPError as exc:
        raise MoodleError(f"Could not download the calendar: {exc.__class__.__name__}.",
                          "unreachable") from exc
    finally:
        if own:
            http.close()
    if res.status_code >= 400:
        raise MoodleError(f"The calendar link answered HTTP {res.status_code}.", "bad_ics",
                          "Generate a fresh link in Moodle: Calendar > Import or export "
                          "calendars > Export calendar > Get calendar URL.")
    text = res.text
    if "BEGIN:VCALENDAR" not in text:
        raise MoodleError("That link did not return a calendar.", "bad_ics")
    return text
