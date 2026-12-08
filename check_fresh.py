#!/usr/bin/env python3
"""Fail the workflow when the published rates have gone stale.

A run that fetches successfully but publishes nothing looks exactly like a
healthy run. That is how the Nov 2026 outage stayed invisible for four weeks:
seventeen red runs in a list nobody was reading, and a green tick whenever the
fetch happened to return the same old data. This step turns "the data stopped
moving" into a failure, and the workflow turns a failure into an issue, which
turns into an email.
"""

import json
import sys
from datetime import date, datetime

# OBMMI is published on business days with a one-day lag, and skips US market
# holidays. Over Christmas or a long weekend a healthy feed can legitimately
# sit five or six days behind. Past that, something is wrong even if every
# fetch "succeeded".
MAX_AGE_DAYS = 6

with open("rates.json") as fh:
    feed = json.load(fh)

as_of = datetime.strptime(feed["asOf"], "%Y-%m-%d").date()
age = (date.today() - as_of).days

print(f"Published data is {age} day(s) old (asOf {as_of}, source {feed.get('source')}).")

if age > MAX_AGE_DAYS:
    print(f"::error::Rates are {age} days old. The feed has stalled.")
    sys.exit(1)
