"""Async client for the (unofficial) myEKZ portal API.

The portal has no public API. It uses a Keycloak form login and keeps the
session server-side (JSESSIONID cookie); data comes from JSON endpoints under
/api/portal-services/. Login flow based on https://github.com/mensi/ekzexport.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urljoin

import aiohttp
from yarl import URL

from .const import BASE_URL, DATA_TYPE_15MIN
from .parse import TotpConfig, parse_totp

_LOGGER = logging.getLogger(__name__)

_HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml,application/xml"}
_JSON_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "X-Requested-With": "XMLHttpRequest",
}
_MAINTENANCE_MARKERS = ("Es tut uns leid", "Systemunterbruch")
_TIMEOUT = aiohttp.ClientTimeout(total=60)
# Keycloak host the portal redirects to. Credentials are only ever sent to this
# host or to the portal itself, never to whatever a form or redirect points at.
_LOGIN_ORIGIN = URL("https://login.ekz.ch").origin()
_REDIRECTS = (301, 302, 303, 307, 308)
_MAX_REDIRECTS = 10
# Indirection so tests can drive the clock.
_wall_clock = time.time
_sleep = asyncio.sleep


class EkzError(Exception):
    """Base error."""


class EkzConnectionError(EkzError):
    """Network problem or unexpected response."""


class EkzMaintenanceError(EkzConnectionError):
    """myEKZ reports maintenance."""


class EkzAuthError(EkzError):
    """Credentials rejected."""


class EkzTwoFactorError(EkzAuthError):
    """A second factor is required that we cannot provide."""


class EkzInvalidTotpError(EkzAuthError):
    """The authenticator secret is malformed or its code was rejected."""


@dataclass(frozen=True)
class Installation:
    """An installation (Anlage) of the account."""

    id: str
    address: str | None
    move_in: str | None
    move_out: str | None

    @property
    def label(self) -> str:
        parts = [self.id]
        if self.address:
            parts.append(self.address)
        if self.move_out:
            parts.append(f"until {self.move_out}")
        return " – ".join(parts)


def _describe(err: BaseException) -> str:
    """Short error text without URLs (Keycloak URLs carry one-time session codes)."""
    if isinstance(err, aiohttp.ClientResponseError):
        return f"HTTP {err.status}"
    if isinstance(err, TimeoutError):
        return "timeout"
    return type(err).__name__


def _form_action(page: str, form_id: str, base: str = "") -> str | None:
    match = re.search(rf'<form\b[^>]*\bid="{re.escape(form_id)}"[^>]*>', page)
    if not match:
        return None
    action = re.search(r'\baction="([^"]+)"', match.group(0))
    return urljoin(base, html.unescape(action.group(1))) if action else None


def _first_form_action(page: str, base: str = "") -> str | None:
    action = re.search(r'<form\b[^>]*\baction="([^"]+)"', page)
    return urljoin(base, html.unescape(action.group(1))) if action else None


class EkzClient:
    """Session-holding client for myEKZ."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        totp_secret: str | None = None,
        base_url: str = BASE_URL,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._totp: TotpConfig | None = None
        self._totp_invalid = False
        if totp_secret:
            try:
                self._totp = parse_totp(totp_secret)
            except ValueError:
                self._totp_invalid = True  # reported on login, when it matters
        # Keycloak rejects a code that was already used, so remember the last time step.
        self._last_totp_counter: int | None = None
        self._base_url = base_url.rstrip("/")
        self._landing = f"{self._base_url}/nutzerdaten/"
        self._allowed_origins = {URL(self._base_url).origin(), _LOGIN_ORIGIN}
        self._logged_in = False
        self._login_lock = asyncio.Lock()

    async def login(self) -> None:
        """Run the Keycloak form login. Raises EkzAuthError on bad credentials."""
        async with self._login_lock:
            self._logged_in = False
            try:
                await self._do_login()
            except (aiohttp.ClientError, TimeoutError) as err:
                raise EkzConnectionError(f"Login request failed: {_describe(err)}") from err
            self._logged_in = True

    async def _fetch(self, url: str, data: dict[str, str] | None = None) -> tuple[str, str]:
        """GET (or POST ``data``) a login page, following redirects by hand.

        Every hop is checked against the allowed origins *before* the request is
        sent, so a manipulated form action or a 307/308 redirect (which re-posts
        the body) can't send the password elsewhere or over plain http.
        """
        method = "GET" if data is None else "POST"
        for _ in range(_MAX_REDIRECTS + 1):
            if (origin := URL(url).origin()) not in self._allowed_origins:
                raise EkzConnectionError(f"Refusing to continue login at {origin}")
            async with self._session.request(
                method,
                url,
                data=data,
                headers=_HTML_HEADERS,
                allow_redirects=False,
                timeout=_TIMEOUT,
            ) as resp:
                if resp.status in _REDIRECTS:
                    if not (location := resp.headers.get("Location")):
                        raise EkzConnectionError(f"HTTP {resp.status} without location")
                    url = urljoin(str(resp.url), location)
                    if resp.status not in (307, 308):
                        method, data = "GET", None
                    continue
                resp.raise_for_status()
                return str(resp.url), await resp.text()
        raise EkzConnectionError("Too many redirects during login")

    async def _post_form(self, url: str, data: dict[str, str]) -> tuple[str, str]:
        return await self._fetch(url, data)

    async def _do_login(self) -> None:
        url, page = await self._fetch(self._landing)

        if any(m in page for m in _MAINTENANCE_MARKERS):
            raise EkzMaintenanceError("myEKZ is offline for maintenance")
        action = _form_action(page, "kc-form-login", url)
        if action is None:
            if url == self._landing:
                return  # Session still valid.
            raise EkzConnectionError("Login form not found")

        url, page = await self._post_form(
            action,
            {"username": self._username, "password": self._password, "credentialId": ""},
        )

        if "ensu_mobile_number_config" in url:
            # myEKZ asks to add a mobile number for SMS two-factor login. It used to
            # offer "Später einrichten"; since 2026-12 the setup is mandatory and the
            # page has no cancel button. Don't post an empty number to that form.
            if not re.search(r'\bname="cancel"', page):
                raise EkzTwoFactorError(
                    "myEKZ requires two-factor setup; register an authenticator app"
                    " and enter its secret"
                )
            if not (action := _first_form_action(page, url)):
                raise EkzConnectionError("Mobile number prompt without form")
            url, page = await self._post_form(
                action, {"mobile_number": "", "cancel": "Später einrichten"}
            )
        elif "login-actions/authenticate" in url:
            if otp_action := _form_action(page, "kc-otp-login-form", url):
                url, page = await self._post_form(otp_action, {"otp": await self._next_code()})
                if _form_action(page, "kc-otp-login-form"):
                    raise EkzInvalidTotpError(
                        "Authenticator code rejected; check the secret and the clock"
                    )
            elif _form_action(page, "kc-sms-code-login-form"):
                raise EkzTwoFactorError("SMS second factor is not supported")
            elif _form_action(page, "kc-form-login"):
                raise EkzAuthError("Invalid username or password")

        if url != self._landing:
            if any(m in page for m in _MAINTENANCE_MARKERS):
                raise EkzMaintenanceError("myEKZ is offline for maintenance")
            if _form_action(page, "kc-form-login") or _form_action(page, "kc-otp-login-form"):
                raise EkzAuthError("Login rejected")
            if "ensu_mobile_number_config" in url or _form_action(page, "kc-sms-code-login-form"):
                # The skip was offered but ignored: setup is still required.
                raise EkzTwoFactorError("myEKZ requires two-factor setup")
            raise EkzConnectionError("Login ended on an unexpected page")

    async def _next_code(self) -> str:
        """Code for the current time step, waiting for the next step if this one was used."""
        if self._totp_invalid:
            raise EkzInvalidTotpError("Authenticator secret is invalid")
        if self._totp is None:
            raise EkzTwoFactorError("Authenticator code required but no TOTP secret set")
        now = _wall_clock()
        counter = self._totp.counter(now)
        if self._last_totp_counter is not None and counter <= self._last_totp_counter:
            counter = self._last_totp_counter + 1
            wait = counter * self._totp.period - now + 1
            _LOGGER.debug("Authenticator code already used, waiting %.0f s", wait)
            await _sleep(wait)
        self._last_totp_counter = counter
        return self._totp.code(counter)

    async def _get_json(self, path: str) -> Any:
        """GET a portal-services endpoint, logging in again once if needed."""
        for attempt in range(2):
            if not self._logged_in:
                await self.login()
            try:
                token = await self._csrf_token()
                if token is not None:
                    async with self._session.get(
                        f"{self._base_url}/api/portal-services/{path}",
                        headers={**_JSON_HEADERS, "X-CSRF-TOKEN": token},
                        allow_redirects=False,
                        timeout=_TIMEOUT,
                    ) as resp:
                        # Expired sessions show up as redirects to login, 401/403
                        # or (per ekzexport) a plain 500.
                        if resp.status < 300:
                            return await resp.json()
                        if resp.status not in (301, 302, 303, 307, 401, 403, 500):
                            raise EkzConnectionError(f"{path.split('?')[0]}: HTTP {resp.status}")
                        status = resp.status
                else:
                    status = "csrf"
            except (aiohttp.ClientError, TimeoutError) as err:
                raise EkzConnectionError(f"Request failed: {_describe(err)}") from err
            _LOGGER.debug("Session looks expired (%s), attempt %d", status, attempt + 1)
            self._logged_in = False
        raise EkzConnectionError(f"{path.split('?')[0]}: still failing after re-login")

    async def _csrf_token(self) -> str | None:
        async with self._session.get(
            f"{self._base_url}/api/portal-services/csrf/v1/token",
            headers=_JSON_HEADERS,
            allow_redirects=False,
            timeout=_TIMEOUT,
        ) as resp:
            if resp.status != 200:
                return None
            return (await resp.json()).get("token")

    async def get_installations(self) -> list[Installation]:
        """List electricity installations, newest move-in first."""
        data = await self._get_json(
            "consumption-view/v1/installation-selection-data?installationVariant=CONSUMPTION"
        )
        contracts = {c.get("anlage"): c for c in data.get("contracts") or []}
        places = {p.get("vstelle"): p for p in data.get("evbs") or []}
        result = []
        for anlage in data.get("eanl") or []:
            if anlage.get("sparte") not in (None, "ELECTRICITY"):
                continue
            iid = anlage["anlage"]
            addr = (places.get(anlage.get("vstelle")) or {}).get("address") or {}
            address = " ".join(filter(None, [addr.get("street"), addr.get("houseNumber")]))
            city = " ".join(filter(None, [addr.get("postalCode"), addr.get("city")]))
            contract = contracts.get(iid) or {}
            result.append(
                Installation(
                    id=iid,
                    address=", ".join(filter(None, [address, city])) or None,
                    move_in=contract.get("einzdat"),
                    move_out=contract.get("auszdat"),
                )
            )
        result.sort(key=lambda i: (i.move_out is None, i.move_in or ""), reverse=True)
        return result

    async def get_properties(self, installation_id: str) -> list[dict[str, Any]]:
        """Return available data ranges, e.g. {'property': 'VERB_15MIN', 'ab': ..., 'bis': ...}."""
        data = await self._get_json(
            f"consumption-view/v1/installation-data?installationId={installation_id}"
        )
        return data.get("status") or []

    async def get_consumption(
        self,
        installation_id: str,
        date_from: date,
        date_to: date,
        data_type: str = DATA_TYPE_15MIN,
    ) -> dict[str, Any]:
        """Fetch consumption data for an inclusive local date range."""
        return await self._get_json(
            "consumption-view/v1/consumption-data"
            f"?installationId={installation_id}&from={date_from.isoformat()}"
            f"&to={date_to.isoformat()}&type={data_type}"
        )
