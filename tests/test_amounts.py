"""The live totals of the invoice form (amounts.js) must equal the saved invoice (calc.py)."""

import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from app import calc

SCRIPT = """
const amounts = require(process.argv[1]);
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
const result = cases.map((rows) => amounts.compute(rows.map(([qty, price, vat]) => ({ qty, price, vat }))));
const cents = ["", "0", "10,5", "1 000,00", "10,005", "-1", "x"].map(amounts.parseCents);
const texts = [0n, 5n, -5n, 123456789n, -100000n].map(amounts.formatCents);
const rates = [amounts.formatRate(23000000000n), amounts.formatRate(5500000000n), amounts.formatRate(0n)];
console.log(JSON.stringify({ result, cents, texts, rates }, (_, v) => (typeof v === "bigint" ? String(v) : v)));
"""

CASES = [
    [("1", "10,075", "0")],
    [("1", "-1,005", "23")],
    [("3", "0,333", "23"), ("1,5", "40", "23"), ("1", "10,05", "5")],
    [("1", "1,005", "19"), ("-1", "2,675", "19"), ("", "0,125", "5,5"), ("2", "", "0")],
    [("999999999", "999999", "23"), ("0,000000001", "0,5", "23")],
    [("1", "0,10", "23"), ("1", "0,20", "23,0"), (" 1 000 ", ".5", "5")],
]


def _random_cases() -> list:
    rnd = random.Random(24)

    def number(whole, places):
        return f"{rnd.choice(['', '', '-'])}{rnd.randint(0, whole)},{rnd.randint(0, 10 ** places - 1):0{places}d}"

    return [[(number(20, 3), number(500, 4), rnd.choice(calc.VAT_RATES)) for _ in range(rnd.randint(1, 6))]
            for _ in range(500)]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_form_totals_equal_saved_totals():
    cases = CASES + _random_cases()
    script = Path(__file__).resolve().parents[1] / "app/static/amounts.js"
    run = subprocess.run(["node", "-e", SCRIPT, str(script)], input=json.dumps([*cases, [("abc", "1", "23")]]),
                         capture_output=True, text=True, timeout=30, check=True)
    out = json.loads(run.stdout)

    *results, invalid = out["result"]
    for rows, js in zip(cases, results, strict=True):
        totals = calc.compute([
            calc.Line("", calc.parse_item_number(q, "", "1"), "ks", calc.parse_item_number(p, ""),
                      calc.parse_item_number(v, "")) for q, p, v in rows])

        def cents(amount):
            return str(int(amount * 100))

        assert js["valid"], rows
        assert js["lines"] == [cents(line.net) for line in totals.lines], rows
        assert [(g["base"], g["vat"]) for g in js["groups"]] == [(cents(g.base), cents(g.vat)) for g in totals.groups]
        assert [js["net"], js["vat"], js["gross"]] == [cents(totals.net), cents(totals.vat), cents(totals.gross)], rows
    assert results[0]["gross"] == "1008"

    assert invalid["valid"] is False and invalid["lines"] == [None]
    assert out["cents"] == ["0", "0", "1050", "100000", None, None, None]
    assert out["texts"] == ["0,00", "0,05", "-0,05", "1\u00a0234\u00a0567,89", "-1\u00a0000,00"]
    assert out["rates"] == ["23", "5,5", "0"]
