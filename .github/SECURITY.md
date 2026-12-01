# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.5.x | Yes |

## Reporting a vulnerability

Please do **not** open a public issue for a security problem.

Email **moshiur@ticonsys.com** with a description, reproduction steps, and the impact
you have assessed. You can expect an acknowledgement within 72 hours and an assessment
within seven days.

## Scope

The [connectors](../docs/connect/README.md) can read account data and submit changes
to external services. For example, the Bing connector reads its API key from
`OMNIRANK_BING_API_KEY`, and the Yandex connector reads its OAuth token from
`OMNIRANK_YANDEX_TOKEN`.

Please report issues involving:

- **Credential leakage** in reports, logs, or committed files.
- **SSRF** when fetching configured URLs or following links from sitemaps.
- **Unintended writes** to a connected service. For example, sitemap submissions
  through `connect` should preview the request by default and require `--send`
  plus confirmation before sending it.

## Out of scope

Rate limits imposed by third-party APIs, and findings that require an attacker to already
control the machine running OmniRank.
