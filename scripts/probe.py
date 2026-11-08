"""Probe the myEKZ portal API: log in, list installations, fetch 15-min data.

Credentials come from the environment (EKZ_USERNAME, EKZ_PASSWORD, optional
EKZ_TOTP). Run via `op run` so they never touch disk or stdout. This script
never prints cookies, CSRF tokens or credentials.

Raw JSON responses are written to .probe/ for inspection.
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import sys
from pathlib import Path

import aiohttp

BASE = "https://my.ekz.ch"
LANDING = f"{BASE}/nutzerdaten/"
HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml,application/xml"}
JSON_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "X-Requested-With": "XMLHttpRequest",
}
OUT = Path(__file__).resolve().parent.parent / ".probe"


def form_action(page: str, form_id: str) -> str | None:
    m = re.search(rf'<form[^>]*id="{form_id}"[^>]*>', page)
    if not m:
        return None
    a = re.search(r'action="([^"]+)"', m.group(0))
    return html.unescape(a.group(1)) if a else None


def path_only(url) -> str:
    return str(url).split("?", 1)[0]


def page_error(page: str) -> str:
    m = re.search(r'id="input-error[^"]*"[^>]*>(.*?)</span>', page, re.S) or re.search(
        r'class="[^"]*(?:alert|kc-feedback-text)[^"]*"[^>]*>(.*?)</', page, re.S
    )
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else "?"


async def login(s: aiohttp.ClientSession) -> None:
    r = await s.get(LANDING, headers=HTML_HEADERS)
    page = await r.text()
    action = form_action(page, "kc-form-login")
    if not action:
        sys.exit(f"login form not found (status {r.status}, at {path_only(r.url)})")
    print("login page:", path_only(r.url))

    r = await s.post(
        action,
        data={
            "username": os.environ["EKZ_USERNAME"],
            "password": os.environ["EKZ_PASSWORD"],
            "credentialId": "",
        },
        headers=HTML_HEADERS,
    )
    page = await r.text()
    print("after credentials:", r.status, path_only(r.url))

    if "ensu_mobile_number_config" in str(r.url):
        print("-> mobile number prompt, skipping")
        a = re.search(r'<form[^>]*action="([^"]+)"', page)
        r = await s.post(
            html.unescape(a.group(1)),
            data={"mobile_number": "", "cancel": "Später einrichten"},
            headers=HTML_HEADERS,
        )
        page = await r.text()
    elif "login-actions/authenticate" in str(r.url):
        otp = form_action(page, "kc-otp-login-form")
        sms = form_action(page, "kc-sms-code-login-form")
        if otp:
            print("-> TOTP second factor requested")
            if not os.environ.get("EKZ_TOTP"):
                sys.exit("TOTP required but EKZ_TOTP not set")
            import pyotp  # noqa: PLC0415

            r = await s.post(otp, data={"otp": pyotp.TOTP(os.environ["EKZ_TOTP"]).now()})
            page = await r.text()
        elif sms:
            sys.exit("SMS second factor requested — cannot automate")
        else:
            sys.exit(f"still on auth page; message: {page_error(page)}")

    if path_only(r.url) != LANDING:
        sys.exit(f"login failed, ended at {path_only(r.url)}; message: {page_error(page)}")
    print("LOGIN OK")


async def api_get(s: aiohttp.ClientSession, suffix: str):
    r = await s.get(f"{BASE}/api/portal-services/csrf/v1/token", headers=JSON_HEADERS)
    r.raise_for_status()
    token = (await r.json())["token"]
    r = await s.get(
        f"{BASE}/api/portal-services/{suffix}",
        headers={**JSON_HEADERS, "X-CSRF-TOKEN": token},
        allow_redirects=False,
    )
    print(f"GET {suffix.split('?')[0]} -> {r.status}")
    r.raise_for_status()
    return await r.json()


def dump(name: str, data) -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))


def summarize_series(name: str, series) -> None:
    if not series:
        return
    vals = series.get("values") or []
    meta = {k: v for k, v in series.items() if k != "values"}
    print(f"  {name}: {len(vals)} values, meta={meta}")
    for v in vals[:3] + (["..."] if len(vals) > 6 else []) + vals[-3:]:
        print("    ", v)


async def main() -> None:
    from_d, to_d = (sys.argv[1:3] + ["2026-11-05", "2026-11-07"])[:2] if len(sys.argv) > 1 else (
        "2026-11-05",
        "2026-11-07",
    )
    jar = aiohttp.CookieJar()
    async with aiohttp.ClientSession(cookie_jar=jar, headers={"User-Agent": "ha-ekz-probe"}) as s:
        await login(s)

        sel = await api_get(s, "consumption-view/v1/installation-selection-data?installationVariant=CONSUMPTION")
        dump("installation-selection-data", sel)
        print("selection keys:", list(sel))
        for a in sel.get("eanl", []):
            print("  anlage:", {k: a.get(k) for k in ("anlage", "sparte", "anlart", "eanlhTariftyp")})
        for c in sel.get("contracts", []):
            print("  contract:", {k: c.get(k) for k in ("anlage", "sparte", "einzdat", "auszdat")})

        for a in sel.get("eanl", []):
            iid = a["anlage"]
            idata = await api_get(s, f"consumption-view/v1/installation-data?installationId={iid}")
            dump(f"installation-data-{iid}", idata)
            print(f"  installation {iid} properties:")
            for p in idata.get("status", []):
                print("    ", p)

            for typ in ("PK_VERB_15MIN",):
                cdata = await api_get(
                    s,
                    f"consumption-view/v1/consumption-data?installationId={iid}"
                    f"&from={from_d}&to={to_d}&type={typ}",
                )
                dump(f"consumption-{iid}-{typ}-{from_d}_{to_d}", cdata)
                print(f"  {typ} {from_d}..{to_d}: keys={list(cdata)}")
                for k, v in cdata.items():
                    if isinstance(v, dict) and "values" in v:
                        summarize_series(k, v)

        # Log out to invalidate the session.
        r = await s.get(f"{BASE}/api/portal-services/csrf/v1/token", headers=JSON_HEADERS)
        token = (await r.json())["token"]
        r = await s.post(f"{BASE}/logout", data={"_csrf": token}, headers=HTML_HEADERS)
        print("logout:", r.status)


if __name__ == "__main__":
    asyncio.run(main())
