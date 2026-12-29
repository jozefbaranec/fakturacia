"""Changing the buyer on the invoice form replaces values filled in for the previous one (prefill.js)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = """
const [prefill, dates] = process.argv.slice(1).map((path) => require(path));
const { start, steps } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const field = (props) => Object.assign(new EventTarget(), props);
const options = {
  "": { due: "14", ref: "", lang: "sk", qr: "by_square" }, A: { due: "30", ref: "REF-A", lang: "de", qr: "epc" },
  B: { due: "14", ref: "REF-B", lang: "en", qr: "none" }, C: { due: "7", ref: "", lang: "sk", qr: "by_square" },
  broken: { due: "", ref: "", lang: "sk", qr: "by_square" },
};
const choose = (name) => [{ dataset: options[name] }];
const form = {
  partner: field({ selectedOptions: choose(start.partner) }), issue: field({ value: "2026-03-01" }),
  due: field({ value: start.due }), ref: field({ value: start.ref }),
  language: field({ value: start.language || "sk" }), qr: field({ value: start.qr || "by_square" }),
  quick: [field({ dataset: { days: "7" } })],
};
prefill.bind(form, dates);
for (const [name, value] of steps) {
  if (name === "partner") {
    form.partner.selectedOptions = choose(value);
    form.partner.dispatchEvent(new Event("change"));
  } else if (name === "quick") {
    form.quick[0].dispatchEvent(new Event("click"));
  } else {
    form[name].value = value;
    form[name].dispatchEvent(new Event("input"));
  }
}
console.log(JSON.stringify([form.due.value, form.ref.value, form.language.value, form.qr.value]));
"""

NEW = {"partner": "", "due": "2026-03-15", "ref": ""}
FOR_A = {"partner": "A", "due": "2026-03-31", "ref": "REF-A"}


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("start,steps,expected", [
    (NEW, [("partner", "A")], ["2026-03-31", "REF-A"]),
    (NEW, [("partner", "A"), ("partner", "B")], ["2026-03-15", "REF-B"]),
    (NEW, [("partner", "A"), ("partner", "C")], ["2026-03-08", ""]),
    (NEW, [("partner", "A"), ("partner", "")], ["2026-03-15", ""]),
    (FOR_A, [("partner", "B")], ["2026-03-15", "REF-B"]),  # opened for a partner, or an edited invoice
    (NEW, [("issue", "2026-03-10"), ("partner", "A")], ["2026-04-09", "REF-A"]),
    (NEW, [("partner", "A"), ("due", "2026-05-01"), ("partner", "B")], ["2026-05-01", "REF-B"]),
    (NEW, [("partner", "A"), ("quick", None), ("partner", "B")], ["2026-03-08", "REF-B"]),
    (NEW, [("partner", "A"), ("ref", "Zmluva 5"), ("partner", "B")], ["2026-03-15", "Zmluva 5"]),
    (FOR_A | {"due": "2026-06-01", "ref": "Zmluva 5"}, [("partner", "B")], ["2026-06-01", "Zmluva 5"]),
    (NEW, [("partner", "A"), ("partner", "broken")], ["", ""]),
    (NEW, [("partner", "broken"), ("partner", "A")], ["2026-03-31", "REF-A"]),
])
def test_partner_change(start, steps, expected):
    assert _run(start, steps)[:2] == expected


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("start,steps,expected", [
    (NEW, [("partner", "A")], "epc"),
    (NEW, [("partner", "A"), ("partner", "B")], "none"),
    (NEW, [("partner", "A"), ("qr", "by_square"), ("partner", "B")], "by_square"),
    (FOR_A, [("partner", "B")], "by_square"),  # an older invoice, its code differs from the suggested one
])
def test_partner_change_replaces_qr_code(start, steps, expected):
    assert _run(start, steps)[3] == expected


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("start,steps,expected", [
    (NEW, [("partner", "A"), ("partner", "B")], "en"),
    (NEW, [("partner", "A"), ("partner", "")], "sk"),
    (NEW, [("partner", "A"), ("language", "en"), ("partner", "C")], "en"),
    (FOR_A | {"language": "de"}, [("partner", "B")], "en"),
    (FOR_A | {"language": "sk"}, [("partner", "B")], "sk"),  # chosen for this invoice before
])
def test_language_follows_the_partner_until_it_is_chosen(start, steps, expected):
    assert _run(start, steps)[2] == expected


def _run(start, steps):
    static = Path(__file__).resolve().parents[1] / "app/static"
    run = subprocess.run(["node", "-e", SCRIPT, str(static / "prefill.js"), str(static / "dates.js")],
                         input=json.dumps({"start": start, "steps": steps}),
                         capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)
