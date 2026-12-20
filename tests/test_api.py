"""Tests for the myEKZ client against a fake portal + Keycloak server."""

from __future__ import annotations

import time
from datetime import date

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components import ekz
from custom_components.ekz.api import (
    EkzAuthError,
    EkzClient,
    EkzConnectionError,
    EkzInvalidTotpError,
    EkzMaintenanceError,
    EkzTwoFactorError,
)
from custom_components.ekz.parse import parse_totp

TOTP_SECRET = "JBSWY3DPEHPK3PXP"
TOTP = parse_totp(TOTP_SECRET)

LOGIN_FORM = (
    '<html><form id="kc-form-login" class="x" '
    'action="/auth/login-actions/authenticate?session_code=a&amp;execution=b" method="post">'
    "</form></html>"
)
OTP_FORM = '<html><form id="kc-otp-login-form" action="/auth/otp?x=1&amp;y=2"></form></html>'
SMS_FORM = '<html><form id="kc-sms-code-login-form" action="/auth/sms"></form></html>'
MOBILE_URL = "/auth/realms/myEKZ/login-actions/required-action?execution=ensu_mobile_number_config"
MOBILE_ACTION = "/auth/realms/myEKZ/login-actions/required-action?execution=ensu_mobile_number_config&amp;tab_id=t"
# Old prompt (until 2026-12): could be postponed.
MOBILE_SKIPPABLE = (
    f'<html><form action="{MOBILE_ACTION}" method="post">'
    '<input name="mobile_number"/>'
    '<input type="submit" name="cancel" value="Später einrichten"/></form></html>'
)
# Current prompt: SMS two-factor setup without a cancel button.
MOBILE_REQUIRED = (
    "<html><h1>Zwei-Faktor-Authentifizierung</h1>"
    f'<form id="kc-sms-code-login-form" action="{MOBILE_ACTION}" method="post">'
    '<input type="tel" name="mobile_number"/>'
    '<input name="phonenumber" type="submit" value="SMS-Code anfordern"/></form></html>'
)


class FakePortal:
    """Minimal stand-in for my.ekz.ch + login.ekz.ch."""

    def __init__(
        self,
        second_factor: str | None = None,
        maintenance: bool = False,
        login_form: str = LOGIN_FORM,
        login_response: web.StreamResponse | None = None,
    ):
        self.second_factor = second_factor
        self.maintenance = maintenance
        self.login_form = login_form
        self.login_response = login_response
        self.credential_posts = 0
        self.used_codes: set[str] = set()
        self.clock = time.time
        self.mobile_posts = 0
        self.valid_sessions: set[str] = set()
        self.logins = 0
        self.api_calls: list[str] = []
        self.app = web.Application()
        self.app.router.add_get("/nutzerdaten/", self.landing)
        self.app.router.add_get("/auth/realms/myEKZ/protocol/openid-connect/auth", self.login_page)
        self.app.router.add_post("/auth/login-actions/authenticate", self.authenticate)
        self.app.router.add_post("/auth/otp", self.otp)
        self.app.router.add_get(
            "/auth/realms/myEKZ/login-actions/required-action", self.mobile_page
        )
        self.app.router.add_post(
            "/auth/realms/myEKZ/login-actions/required-action", self.mobile_submit
        )
        self.app.router.add_get("/api/portal-services/csrf/v1/token", self.csrf)
        self.app.router.add_get("/api/portal-services/{tail:.*}", self.api)

    def _authed(self, request: web.Request) -> bool:
        return request.cookies.get("JSESSIONID") in self.valid_sessions

    def _grant(self) -> web.Response:
        self.logins += 1
        sid = f"s{self.logins}"
        self.valid_sessions.add(sid)
        resp = web.HTTPFound("/nutzerdaten/")
        resp.set_cookie("JSESSIONID", sid)
        return resp

    async def landing(self, request):
        if self.maintenance:
            return web.Response(text="Systemunterbruch", content_type="text/html")
        if self._authed(request):
            return web.Response(text="<html>Nutzerdaten</html>", content_type="text/html")
        raise web.HTTPFound("/auth/realms/myEKZ/protocol/openid-connect/auth?client_id=x")

    async def login_page(self, request):
        return web.Response(text=self.login_form, content_type="text/html")

    async def authenticate(self, request):
        assert request.query["session_code"] == "a"  # &amp; was unescaped
        form = await request.post()
        self.credential_posts += 1
        if self.login_response is not None:  # one-shot
            resp, self.login_response = self.login_response, None
            return resp
        if (form["username"], form["password"]) != ("user", "pw"):
            return web.Response(text=LOGIN_FORM, content_type="text/html")
        if self.second_factor == "otp":
            return web.Response(text=OTP_FORM, content_type="text/html")
        if self.second_factor == "sms":
            return web.Response(text=SMS_FORM, content_type="text/html")
        if self.second_factor and self.second_factor.startswith("mobile"):
            raise web.HTTPFound(MOBILE_URL)
        raise self._grant()

    def _mobile_html(self) -> str:
        return MOBILE_REQUIRED if self.second_factor == "mobile_required" else MOBILE_SKIPPABLE

    async def mobile_page(self, request):
        return web.Response(text=self._mobile_html(), content_type="text/html")

    async def mobile_submit(self, request):
        form = await request.post()
        self.mobile_posts += 1
        if self.second_factor == "mobile_skippable" and "cancel" in form:
            raise self._grant()
        # "mobile_cancel_ignored" and "mobile_required": the prompt comes back.
        return web.Response(text=self._mobile_html(), content_type="text/html")

    async def otp(self, request):
        form = await request.post()
        # Like Keycloak: one step of clock drift either way, and no code twice.
        now = TOTP.counter(self.clock())
        valid = {TOTP.code(c) for c in (now - 1, now, now + 1)}
        if form["otp"] not in valid or form["otp"] in self.used_codes:
            return web.Response(text=OTP_FORM, content_type="text/html")
        self.used_codes.add(form["otp"])
        raise self._grant()

    async def csrf(self, request):
        return web.json_response({"token": "t"})

    async def api(self, request):
        if not self._authed(request):
            return web.Response(status=401)
        assert request.headers["X-CSRF-TOKEN"] == "t"
        self.api_calls.append(request.path_qs)
        if "installation-selection-data" in request.path:
            return web.json_response(
                {
                    "contracts": [
                        {"anlage": "1", "einzdat": "2019-05-01", "auszdat": "2024-03-31"},
                        {"anlage": "2", "einzdat": "2024-04-01", "auszdat": None},
                    ],
                    "eanl": [
                        {"anlage": "1", "sparte": "ELECTRICITY", "vstelle": "v1"},
                        {"anlage": "2", "sparte": "ELECTRICITY", "vstelle": "v2"},
                    ],
                    "evbs": [
                        {
                            "vstelle": "v2",
                            "address": {
                                "street": "Weg",
                                "houseNumber": "5",
                                "postalCode": "8000",
                                "city": "Zürich",
                            },
                        },
                    ],
                }
            )
        return web.json_response({"series": None})


@pytest.fixture
async def portal(socket_enabled):
    portals = []

    async def factory(**kwargs):
        fake = FakePortal(**kwargs)
        server = TestServer(fake.app)
        await server.start_server()
        portals.append(server)
        session = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))  # 127.0.0.1
        portals.append(session)
        return fake, session, str(server.make_url("")).rstrip("/")

    yield factory
    for p in reversed(portals):
        await p.close()


async def test_login_and_installations(portal):
    fake, session, base = await portal()
    client = EkzClient(session, "user", "pw", base_url=base)
    installs = await client.get_installations()
    assert fake.logins == 1
    assert [i.id for i in installs] == ["2", "1"]  # current first
    assert installs[0].address == "Weg 5, 8000 Zürich"
    assert installs[1].label == "1 – until 2024-03-31"


async def test_bad_password(portal):
    _, session, base = await portal()
    with pytest.raises(EkzAuthError):
        await EkzClient(session, "user", "wrong", base_url=base).login()


async def test_totp(portal):
    fake, session, base = await portal(second_factor="otp")
    await EkzClient(session, "user", "pw", TOTP_SECRET, base_url=base).login()
    assert fake.logins == 1


class FakeClock:
    """Wall clock that only moves when the client sleeps."""

    def __init__(self, now: float) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock(1_800_000_010.0)  # 10 s into a 30 s step
    monkeypatch.setattr(ekz.api, "_wall_clock", fake)
    monkeypatch.setattr(ekz.api, "_sleep", fake.sleep)
    return fake


async def test_totp_relogin_in_same_step_waits_for_next_code(portal, clock):
    fake, session, base = await portal(second_factor="otp")
    fake.clock = clock
    client = EkzClient(session, "user", "pw", TOTP_SECRET, base_url=base)
    await client.login()
    fake.valid_sessions.clear()  # session expired right after the first login
    await client.login()
    assert fake.logins == 2
    assert clock.sleeps == [21.0]  # to 1 s into the next step
    assert len(fake.used_codes) == 2


async def test_totp_relogin_in_later_step_does_not_wait(portal, clock):
    fake, session, base = await portal(second_factor="otp")
    fake.clock = clock
    client = EkzClient(session, "user", "pw", TOTP_SECRET, base_url=base)
    await client.login()
    clock.now += 30
    fake.valid_sessions.clear()
    await client.login()
    assert fake.logins == 2
    assert clock.sleeps == []


async def test_totp_otpauth_link(portal):
    fake, session, base = await portal(second_factor="otp")
    link = f"otpauth://totp/EKZ:user?secret={TOTP_SECRET}&issuer=EKZ"
    await EkzClient(session, "user", "pw", link, base_url=base).login()
    assert fake.logins == 1


async def test_totp_wrong_secret_is_rejected(portal):
    _, session, base = await portal(second_factor="otp")
    client = EkzClient(session, "user", "pw", "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", base_url=base)
    with pytest.raises(EkzInvalidTotpError, match="rejected"):
        await client.login()


async def test_totp_malformed_secret(portal):
    fake, session, base = await portal(second_factor="otp")
    with pytest.raises(EkzInvalidTotpError, match="invalid"):
        await EkzClient(session, "user", "pw", "not base32!", base_url=base).login()
    assert fake.logins == 0


async def test_totp_missing_secret(portal):
    _, session, base = await portal(second_factor="otp")
    with pytest.raises(EkzTwoFactorError):
        await EkzClient(session, "user", "pw", base_url=base).login()


async def test_sms_unsupported(portal):
    _, session, base = await portal(second_factor="sms")
    with pytest.raises(EkzTwoFactorError):
        await EkzClient(session, "user", "pw", base_url=base).login()


async def test_mobile_prompt_skipped(portal):
    fake, session, base = await portal(second_factor="mobile_skippable")
    await EkzClient(session, "user", "pw", base_url=base).login()
    assert fake.logins == 1
    assert fake.mobile_posts == 1


async def test_mobile_prompt_required_is_two_factor(portal):
    fake, session, base = await portal(second_factor="mobile_required")
    with pytest.raises(EkzTwoFactorError, match="requires two-factor setup"):
        await EkzClient(session, "user", "pw", base_url=base).login()
    assert fake.mobile_posts == 0  # no empty number posted to the SMS setup form


async def test_mobile_prompt_cancel_ignored_is_two_factor(portal):
    fake, session, base = await portal(second_factor="mobile_cancel_ignored")
    with pytest.raises(EkzTwoFactorError):
        await EkzClient(session, "user", "pw", base_url=base).login()
    assert fake.mobile_posts == 1


async def test_maintenance(portal):
    _, session, base = await portal(maintenance=True)
    with pytest.raises(EkzMaintenanceError):
        await EkzClient(session, "user", "pw", base_url=base).login()


async def test_relogin_after_session_expiry(portal):
    fake, session, base = await portal()
    client = EkzClient(session, "user", "pw", base_url=base)
    await client.get_consumption("2", date(2026, 11, 1), date(2026, 11, 2))
    fake.valid_sessions.clear()  # server-side expiry
    await client.get_consumption("2", date(2026, 11, 3), date(2026, 11, 3))
    assert fake.logins == 2
    assert fake.api_calls[-1].endswith(
        "installationId=2&from=2026-11-03&to=2026-11-03&type=PK_VERB_15MIN"
    )


async def test_form_action_to_foreign_host_is_refused(portal):
    form = '<form id="kc-form-login" action="https://evil.example/collect"></form>'
    fake, session, base = await portal(login_form=form)
    with pytest.raises(EkzConnectionError, match="evil.example"):
        await EkzClient(session, "user", "pw", base_url=base).login()
    assert fake.credential_posts == 0


async def test_form_action_downgrade_to_http_is_refused(portal):
    # Same host, but the portal itself is https in production -> different origin.
    form = '<form id="kc-form-login" action="http://login.ekz.ch/auth"></form>'
    _, session, base = await portal(login_form=form)
    with pytest.raises(EkzConnectionError, match="Refusing"):
        await EkzClient(session, "user", "pw", base_url=base).login()


async def test_repost_redirect_to_foreign_host_is_refused(portal):
    # A 307 would make a browser re-send the form body (with the password).
    redirect = web.Response(status=307, headers={"Location": "https://evil.example/steal"})
    _, session, base = await portal(login_response=redirect)
    with pytest.raises(EkzConnectionError, match="evil.example"):
        await EkzClient(session, "user", "pw", base_url=base).login()


async def test_repost_redirect_to_portal_is_followed(portal):
    redirect = web.Response(
        status=307, headers={"Location": "/auth/login-actions/authenticate?session_code=a"}
    )
    fake, session, base = await portal(login_response=redirect)
    await EkzClient(session, "user", "pw", base_url=base).login()
    assert fake.credential_posts == 2  # re-posted to the allowed origin
    assert fake.logins == 1


async def test_error_message_has_no_session_codes(portal):
    _, session, base = await portal(login_response=web.Response(status=500))
    with pytest.raises(EkzConnectionError) as exc:
        await EkzClient(session, "user", "pw", base_url=base).login()
    assert str(exc.value) == "Login request failed: HTTP 500"
    assert "session_code" not in str(exc.value)
