// Exact invoice arithmetic for the live totals: the same rules as app/calc.py.
// Numbers are BigInts, never floats. tests/test_amounts.py compares both implementations.
const InvoiceAmounts = (() => {
  const SCALE = 9; // decimal places of quantity, price and VAT rate
  const pow10 = (n) => 10n ** BigInt(n);

  // "1 234,5" -> BigInt with SCALE decimal places; null when it is not a supported number
  function parse(text, fallback = "0") {
    const s = String(text ?? "").trim().replace(/[ \u00a0]/g, "").replace(",", ".") || fallback;
    const m = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(s);
    if (!m || !(m[2] || m[3])) return null;
    const whole = m[2].replace(/^0+/, "");
    const frac = (m[3] || "").replace(/0+$/, "");
    if (whole.length > SCALE || frac.length > SCALE) return null;
    const value = BigInt(whole + frac.padEnd(SCALE, "0"));
    return m[1] === "-" ? -value : value;
  }

  // Division rounded half away from zero (ROUND_HALF_UP in Python)
  function divide(value, divisor) {
    const abs = value < 0n ? -value : value;
    const result = (abs * 2n + divisor) / (divisor * 2n);
    return value < 0n ? -result : result;
  }

  // rows: [{ qty, price, vat }] as typed. Amounts are in cents; an invalid row has the line
  // null, and valid is false because the totals would be incomplete.
  function compute(rows) {
    const bases = new Map();
    let valid = true;
    const lines = rows.map(({ qty, price, vat }) => {
      const q = parse(qty, "1");
      const p = parse(price);
      const rate = parse(vat);
      if (q === null || p === null || rate === null) {
        valid = false;
        return null;
      }
      const line = divide(q * p, pow10(2 * SCALE - 2));
      bases.set(rate, (bases.get(rate) ?? 0n) + line);
      return line;
    });
    const groups = [...bases]
      .sort(([a], [b]) => (a < b ? 1 : -1))
      .map(([rate, base]) => ({ rate, base, vat: divide(base * rate, pow10(SCALE + 2)) }));
    const net = groups.reduce((sum, g) => sum + g.base, 0n);
    const vat = groups.reduce((sum, g) => sum + g.vat, 0n);
    return { valid, lines, groups, net, vat, gross: net + vat };
  }

  // Non-negative amount with at most two decimal places -> cents, otherwise null
  function parseCents(text) {
    const value = parse(text);
    const unit = pow10(SCALE - 2);
    return value === null || value < 0n || value % unit ? null : value / unit;
  }

  function format(value, scale, minDecimals) {
    const digits = String(value < 0n ? -value : value).padStart(scale + 1, "0");
    const whole = digits.slice(0, -scale).replace(/\B(?=(\d{3})+$)/g, "\u00a0");
    const frac = digits.slice(-scale).replace(/0+$/, "").padEnd(minDecimals, "0");
    return (value < 0n ? "-" : "") + whole + (frac ? "," + frac : "");
  }

  return {
    compute,
    parseCents,
    formatCents: (cents) => format(cents, 2, 2),
    formatRate: (rate) => format(rate, SCALE, 0),
  };
})();

if (typeof module !== "undefined") module.exports = InvoiceAmounts;
