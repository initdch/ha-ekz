# EKZ for Home Assistant

Imports the 15-minute smart meter data from the [myEKZ portal](https://my.ekz.ch) into
Home Assistant's long-term statistics, so it shows up in the **Energy dashboard**.

**Unofficial community project, not affiliated with EKZ** (see [Disclaimer](#disclaimer)).
Licensed under Apache-2.0. EKZ has no public API; this uses the same JSON endpoints as the
myEKZ web app (see [docs/ekz-api.md](docs/ekz-api.md)). Login flow based on
[ekzexport](https://github.com/mensi/ekzexport).

## Disclaimer
This is an unofficial community project. It is not affiliated with, endorsed by or supported
by EKZ (Elektrizitätswerke des Kantons Zürich). "EKZ" and "myEKZ" are names and trademarks of
their respective owner and are used here only to describe what this integration connects to.

It relies on undocumented myEKZ portal endpoints that can change or stop working at any time.
Use at your own risk; the software comes without warranty (see [LICENSE](LICENSE)). Please
don't contact EKZ support about this integration; open an issue here instead. For how your
credentials are stored, see [Security](#security).

## What you get
- External statistic `ekz:consumption_<installation>` (kWh, hourly): the 15-minute values
  summed per hour (HA statistics are hourly). The whole available history is imported on
  first setup.
- External statistic `ekz:cost_<installation>` (CHF, hourly): consumption × EKZ price for that
  hour (see [Costs](#costs)).
- Sensor **Data available until**: end of the newest 15-minute value EKZ has delivered.
- Sensor **Last full day consumption** / **Last full day cost**: kWh and CHF of the newest
  complete day (attribute `date`).
- Sensor **Current price**: CHF/kWh applying right now.

EKZ publishes data with a delay of roughly a day, so this is not live consumption. The
integration checks every 3 hours until EKZ's daily delivery has arrived, then pauses for
18 hours (about 3 polls a day). Each poll re-imports the last 3 days to pick up
corrections.

## Requirements
- Home Assistant 2025.11 or newer.
- 15-minute values enabled in myEKZ ("granular data").
- A myEKZ **username and password**. Google/Apple/Facebook logins can't be automated; if you
  use one, set an EKZ password via "Passwort vergessen" on the login page.
- Two-factor login: authenticator app (TOTP) works if you enter its secret; SMS does not.
  Since December 2026 myEKZ blocks password logins until a second factor is registered. Once
  one is, myEKZ currently doesn't ask for the code at login (observed 2026-12-20), so the
  secret is optional; enter it anyway so the integration keeps working if EKZ starts asking.
  - **Remove the SMS method again.** The forced setup offers SMS first; if a mobile number
    stays registered as a second factor, myEKZ asks for an SMS code at every login, which
    can't be automated (and sends you an SMS on every attempt). Keep only authenticator apps.
  - In myEKZ, set up the authenticator and open "can't scan the QR code" to see the setup key.
    Enter that key (or an `otpauth://` link) in the integration. Register only one
    authenticator; if you want codes yourself too, store the same key in your password manager.
  - Read [Security](#security) first: the key is stored unencrypted, like the password.
  - Home Assistant's clock must be correct (NTP); codes are valid for 30 seconds.

## Security
With a TOTP secret configured, this integration holds everything needed to log in to your
myEKZ account, so the second factor no longer protects against anyone who gets at your
Home Assistant files or backups.

- Password and TOTP secret are stored in Home Assistant's config entry storage
  (`.storage/core.config_entries`). Home Assistant has no encrypted secret store for
  integrations, so they are **unencrypted on disk** and **included in every backup**.
- Keep backups encrypted (Settings → System → Backups) and keep the encryption key safe.
- Limit who can reach Home Assistant's files (SSH/Samba add-ons, admin users).
- The integration never logs the password, the secret or the codes, and does not expose them
  as entities or in diagnostics.
- What 2FA still protects against: a leaked or phished myEKZ password alone is not enough to
  log in.

## Installation
HACS → ⋮ → Custom repositories → add `https://github.com/initdch/ha-ekz` (type: Integration), install **EKZ**,
restart HA. Or copy `custom_components/ekz` into your `config/custom_components/`.

Then *Settings → Devices & services → Add integration → EKZ*, log in, pick the installation.

## Energy dashboard
*Settings → Dashboards → Energy → Grid consumption → Add consumption* and choose
**EKZ consumption &lt;installation&gt;**. For costs choose *Use an entity tracking the total costs*
and pick **EKZ cost &lt;installation&gt;**.

(*Use an entity with current price* does not work here: HA only applies it to new readings, not
to imported history.)

## Costs
Prices are EKZ's published totals for private customers (incl. energy, grid, Swissgrid
surcharges, federal levies and 8.1 % VAT), built in for 2025–2027:

| Rp./kWh | 2025 HT / NT¹ | 2026 winter / summer² | 2027 winter / summer² |
|---|---|---|---|
| EKZ Netz 400ST (standard) | 28.64 / 27.34 | 26.42 / 21.77 | 25.74 / 21.20 |
| EKZ Netz 400F (flexibility) | 28.15 / 26.85 | 25.93 / 21.28 | 25.26 / 20.72 |
| EKZ Netz 400WP (heat pump) | 27.01 / 25.72 | 24.80 / 20.15 | 24.28 / 19.74 |

¹ HT Monday–Friday 07:00–20:00, NT otherwise. ² Winter = Jan–Mar + Oct–Dec, summer = Apr–Sep.

Configure under *Settings → Devices & services → EKZ → Configure*:
- **Grid product** (400ST is the default) or **custom** winter/summer prices.
- **Extra charge** in Rp./kWh, e.g. your municipality's fees ("Abgaben an Gemeinwesen" on your
  bill), which differ per municipality and are not included above.

Saving recalculates the entire cost history. Not included: monthly base and metering fees.
Years after the table use the newest known prices until the integration is updated (the
*Current price* sensor shows `from_price_table: false` then); use custom prices meanwhile.

## Limitations
- Gaps in EKZ's data stay gaps. If EKZ fills a gap older than 3 days later on, it isn't
  re-imported automatically (remove and re-add the integration after deleting the statistic
  under *Developer tools → Statistics* to re-import everything).
- Removing the integration keeps the imported statistics.

## Development
```bash
uv venv -p 3.14 .venv && uv pip install -p .venv pytest-homeassistant-custom-component
.venv/bin/python -m pytest
```
`scripts/probe.py` and `scripts/live_check.py` talk to the real portal; pass credentials via
environment (`EKZ_USERNAME`, `EKZ_PASSWORD`, optional `EKZ_TOTP`), e.g. with `op run`.
They write/print only consumption data, never credentials or cookies.

### Releasing
1. Move the `[Unreleased]` entries in [CHANGELOG.md](CHANGELOG.md) under a new version heading
   with today's date, and update the compare links at the bottom.
2. Set the same `version` in `custom_components/ekz/manifest.json`, commit and push to `main`.
3. Tag and publish the release with that changelog section as notes:
   ```bash
   v=0.3.0
   git tag "v$v" && git push origin "v$v"
   awk -v v="$v" '$0 ~ "^## \\[" v "\\]" {f=1; next} /^## \[|^\[.*\]: / {f=0} f' CHANGELOG.md \
     | gh release create "v$v" --title "v$v" --verify-tag --notes-file -
   ```
