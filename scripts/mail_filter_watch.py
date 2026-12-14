#!/usr/bin/env python3
"""Warn in Capcom when an enabled mail filter has stopped reporting.

Runs as the mechanical script of the `mail-filter-watch` action (every 30 min,
runner wrangler). A filter with no report from the Gmail add-on in 45 minutes
gets one warning notice in Capcom, threaded per filter; its next report clears
the condition and posts a recovery notice. See docs/mail-filters.md.
"""
import bootstrap  # noqa: F401 - Django setup

from tjai_app import mail_filters


def main():
    warned = mail_filters.check_stale()
    print(f"mail filters stale: {', '.join(warned) if warned else 'none'}")


if __name__ == '__main__':
    main()
