# myEKZ portal API — observed behaviour (November 2026)

Unofficial; reverse-engineered from the web GUI and https://github.com/mensi/ekzexport (Apache-2.0).

## Login
- `GET https://my.ekz.ch/nutzerdaten/` with `Accept: text/html` → redirect to Keycloak
  (`login.ekz.ch/auth/realms/myEKZ`). Without the HTML Accept header you get a JSON 401.
- POST `username`, `password`, `credentialId=""` to the action of `form#kc-form-login`.
  Success = redirect chain ends back at `https://my.ekz.ch/nutzerdaten/`.
- Possible interstitials: `ensu_mobile_number_config` (Keycloak required action, in the `execution`
  query parameter). Until 2026-12 it could be skipped with `cancel=Später einrichten`. Since
  2026-12-18 it is mandatory for password logins: a "Zwei-Faktor-Authentifizierung" page with
  `form#kc-sms-code-login-form`, field `mobile_number`, button "SMS-Code anfordern", no cancel.
  Navigating away does not help: no `KEYCLOAK_IDENTITY` cookie is set and the API returns 401.
  After registering an authenticator app (TOTP, SHA1/6/30) the prompt is gone, and a fresh
  password login went straight to the portal without asking for a code (2026-12-20).
  While an SMS second factor (mobile number) was also registered, every login stopped at an SMS
  code page instead (`form#kc-sms-code-login-form` with `code`, `resend`, `enable-default`,
  `enable-sms-2fa`; no way to switch to TOTP) and an SMS was sent. Removing SMS fixed it.
  The client raises a two-factor error there (reauth in HA) instead of posting the form.
  Further interstitials: `form#kc-otp-login-form` (TOTP, field `otp`; a wrong or reused code
  shows the same form again, so the client never sends a time step twice and waits for the
  next one instead),
  `form#kc-sms-code-login-form` (SMS, not automatable).
- Session = server-side `JSESSIONID` cookie. Logout: `POST /logout` with `_csrf`.

## API (`https://my.ekz.ch/api/portal-services/`)
Fetch `csrf/v1/token` → `{"token": ...}` and send it as `X-CSRF-TOKEN` (the GUI does so on every call).
- `consumption-view/v1/installation-selection-data?installationVariant=CONSUMPTION`
  → `contracts[]` (`anlage`, `einzdat`, `auszdat` = move-in/out), `eanl[]` (`anlage` = installation id).
  Contains old installations too (auszdat set).
- `consumption-view/v1/installation-data?installationId=ID` → `status[]` of `{property, ab, bis}`;
  `VERB_15MIN` ranges show where 15-min data exists (can have gaps).
- `consumption-view/v1/consumption-data?installationId=ID&from=YYYY-MM-DD&to=YYYY-MM-DD&type=PK_VERB_15MIN`
  (to is inclusive).

## 15-min data format
- Keys `series, seriesHt, seriesNt, seriesNetz*`; for PK_VERB_15MIN only `seriesHt` and `seriesNt` are filled.
- Each slot appears in both HT and NT; exactly one is `VALID`, the other `NOT_AVAILABLE`.
  Total consumption = sum of VALID values across both. Values in kWh per 15 min.
- Not-yet-delivered slots: `status: MISSING`, value 0.0 — must be skipped, not imported as 0.
- `timestamp` = **UTC** start of interval as integer `YYYYMMDDHHMMSS`; `date`/`time` are local
  (Europe/Zurich) and repeat during DST fall-back (100 slots on 2026-10-25). Use `timestamp`.
- Latency: in the early afternoon, data was typically VALID up to about 07:00 of the previous day.
- Gaps exist even inside the advertised `VERB_15MIN` ranges: some days are sparse (MISSING)
  and whole weeks can have both HT and NT `NOT_AVAILABLE` for every slot.
- 31-day requests work (2976 values returned).
