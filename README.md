# EKZ for Home Assistant

Imports the 15-minute smart meter data from the [myEKZ portal](https://my.ekz.ch) into
Home Assistant's long-term statistics, so it shows up in the **Energy dashboard**.

Unofficial, not affiliated with EKZ. Licensed under Apache-2.0. EKZ has no public API; this uses the same JSON endpoints
as the myEKZ web app (see [docs/ekz-api.md](docs/ekz-api.md)). Login flow based on
[ekzexport](https://github.com/mensi/ekzexport).

## What you get
- External statistic `ekz:consumption_<installation>` (kWh, hourly): the 15-minute values
  summed per hour (HA statistics are hourly). The whole available history is imported on
  first setup.
- Sensor **Data available until**: end of the newest 15-minute value EKZ has delivered.
- Sensor **Last full day consumption**: kWh of the newest complete day (attribute `date`).

EKZ publishes data with a delay of roughly a day, so this is not live consumption. The
integration polls every 3 hours and re-imports the last 3 days each time to pick up
corrections.

## Requirements
- Home Assistant 2025.11 or newer.
- 15-minute values enabled in myEKZ ("granular data").
- A myEKZ **username and password**. Google/Apple/Facebook logins can't be automated; if you
  use one, set an EKZ password via "Passwort vergessen" on the login page.
- Two-factor login: authenticator app (TOTP) works if you enter its secret; SMS does not.

## Installation
HACS → ⋮ → Custom repositories → add `https://github.com/initdch/ha-ekz` (type: Integration), install **EKZ**,
restart HA. Or copy `custom_components/ekz` into your `config/custom_components/`.

Then *Settings → Devices & services → Add integration → EKZ*, log in, pick the installation.

## Energy dashboard
*Settings → Dashboards → Energy → Grid consumption → Add consumption* and choose
**EKZ consumption &lt;installation&gt;**. For costs you can add a fixed price or an entity with
the current (seasonal) price.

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
