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
