"""`omnirank report`, `omnirank monitor` and `omnirank portfolio` (backlog items 17 and 24).

Named ``report_cmd`` so it cannot clash with ``omnirank/report.py`` (the data model this
package renders). Everything here is local: it reads sweep reports, writes files, and only
talks to the network from ``notify`` (GitHub issue / Slack webhook) behind the shared
write-confirmation flow, dry-run by default.
"""
