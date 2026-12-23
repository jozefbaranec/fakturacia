"""The invoice list filters itself when the year or the search text changes (invoice-filters.js)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = """
const filters = require(process.argv[1]);
const steps = JSON.parse(require("fs").readFileSync(0, "utf8"));
const field = (value) => Object.assign(new EventTarget(), { value });
const form = Object.assign(new EventTarget(), {
  action: "http://localhost/p/test/faktury", elements: { status: field("unpaid"), year: field(""), q: field("") },
});
globalThis.FormData = class {
  constructor(source) { this.fields = Object.entries(source.elements).map(([name, el]) => [name, el.value]); }
  [Symbol.iterator]() { return this.fields[Symbol.iterator](); }
};
const tab = { href: "http://localhost/p/test/faktury?status=paid&year=&q=" };
const calls = [];
filters.bind(form, [tab], (url, signal) => calls.push({ url, signal }), 20);
(async () => {
  let prevented = true;
  for (const [name, value] of steps) {
    if (name === "wait") await new Promise((done) => setTimeout(done, 100));
    else if (name === "enter") {
      const event = new Event("submit", { cancelable: true });
      form.dispatchEvent(event);
      prevented = prevented && event.defaultPrevented;
    } else {
      form.elements[name].value = value;
      form.elements[name].dispatchEvent(new Event(name === "year" ? "change" : "input"));
    }
  }
  const tabNow = tab.href;
  await new Promise((done) => setTimeout(done, 100));
  console.log(JSON.stringify({
    calls: calls.map(({ url, signal }) => [new URL(url).search, signal.aborted]), tab: new URL(tabNow).search, prevented,
  }));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("steps,calls,tab", [
    ([["year", "2026"]], [["?status=unpaid&year=2026&q=", False]], "?status=paid&year=2026&q="),
    # fast typing asks once, with the last text
    ([["q", "F"], ["q", "FA"]], [["?status=unpaid&year=&q=FA", False]], "?status=paid&year=&q=FA"),
    # year, text and status together; clearing the text searches again and cancels the older request
    ([["year", "2026"], ["q", "FA"], ["wait", None], ["q", ""]],
     [["?status=unpaid&year=2026&q=FA", True], ["?status=unpaid&year=2026&q=", False]], "?status=paid&year=2026&q="),
    ([["q", "a&b"], ["enter", None]], [["?status=unpaid&year=&q=a%26b", False]], "?status=paid&year=&q=a%26b"),
])
def test_filters_apply_on_change(steps, calls, tab):
    script = Path(__file__).resolve().parents[1] / "app/static/invoice-filters.js"
    run = subprocess.run(["node", "-e", SCRIPT, str(script)], input=json.dumps(steps),
                         capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(run.stdout) == {"calls": calls, "tab": tab, "prevented": True}
