# Changelog

All notable changes to this integration. Versions follow the `version` in
`custom_components/ekz/manifest.json` and the `vX.Y.Z` release tags.

## [Unreleased]

### Documentation
- Disclaimer: unofficial community project, not affiliated with EKZ.

## [0.3.0] - 2026-12-20

myEKZ now blocks password logins until a second factor is registered. Register an
authenticator app in myEKZ, **remove the SMS method again**, and optionally enter the
authenticator's setup key in the integration. See the README (Requirements, Security).

### Changed
- When myEKZ forces two-factor setup (SMS setup page without a skip option), the
  integration now raises a two-factor error and Home Assistant asks you to re-authenticate.
  Before, the sensors silently went unavailable with "Login ended on an unexpected page".
  The SMS setup form is never submitted.
- The two-factor error message explains how to fix it: register an authenticator app and
  remove a mobile number registered as a second factor.

### Added
- The authenticator secret field accepts the setup key or an `otpauth://` link (algorithm,
  digits and period are taken from the link) and is checked when entered.
- A rejected authenticator code gets its own error ("check the secret and the clock")
  instead of "invalid authentication".

### Fixed
- An authenticator code is never sent twice. Keycloak rejects reused codes, so a re-login
  within the same 30 seconds now waits for the next code instead of failing and triggering
  a re-authentication.

### Security
- The authenticator secret never appears in logs, error messages or object reprs.
- README: Security section on how credentials are stored (unencrypted in Home Assistant's
  config entry storage and in backups).

## [0.2.2] - 2026-11-09

### Changed
- Poll less: after a poll brings new data, wait 18 hours before the next one, otherwise
  keep checking every 3 hours. About 3 polls (and logins) a day instead of 8.

## [0.2.1] - 2026-11-08

### Security
- Login follows redirects manually and only sends requests (and the password) to the
  portal or `https://login.ekz.ch`; re-posting redirects to other hosts are refused.
- Connection errors no longer include request URLs, which carry one-time session codes.
- CI: read-only token, actions pinned to commit SHAs, checkout without persisted
  credentials.

## [0.2.0] - 2026-11-08

### Added
- Cost tracking: external statistic `ekz:cost_<installation>` (CHF) with built-in EKZ
  private-customer prices (2025 HT/NT, 2026-2027 winter/summer) for grid products 400ST,
  400F and 400WP, or custom prices, plus an optional extra charge per kWh.
- Sensors for last full day cost and current price.

## [0.1.0] - 2026-11-08

### Added
- First release: imports myEKZ 15-minute consumption data as hourly long-term statistics
  for the Energy dashboard, with config flow, re-authentication and status sensors.

[Unreleased]: https://github.com/initdch/ha-ekz/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/initdch/ha-ekz/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/initdch/ha-ekz/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/initdch/ha-ekz/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/initdch/ha-ekz/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/initdch/ha-ekz/releases/tag/v0.1.0
