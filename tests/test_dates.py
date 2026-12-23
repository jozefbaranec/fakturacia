"""Due-date arithmetic of the invoice form (dates.js) must not depend on the browser's time zone."""

import json
import os
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT = """
const dates = require(process.argv[1]);
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(cases.map(([start, days]) => dates.addDays(start, days))));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("zone", ["Europe/Bratislava", "America/New_York", "Pacific/Auckland", "UTC"])
def test_due_date_across_clock_changes(zone):
    # Every day of 2026 covers both clock changes, month ends and the turn of the year.
    starts = [date(2026, 1, 1) + timedelta(days=n) for n in range(365)] + [date(2028, 2, 20)]
    cases = [(start, days) for start in starts for days in (0, 7, 14, 30)]
    script = Path(__file__).resolve().parents[1] / "app/static/dates.js"
    run = subprocess.run(["node", "-e", SCRIPT, str(script)],
                         input=json.dumps([(start.isoformat(), str(days)) for start, days in cases]),
                         env=os.environ | {"TZ": zone}, capture_output=True, text=True, timeout=30, check=True)
    result = dict(zip(cases, json.loads(run.stdout), strict=True))
    assert result == {(start, days): (start + timedelta(days=days)).isoformat() for start, days in cases}
    assert result[date(2026, 3, 22), 14] == "2026-04-05"
