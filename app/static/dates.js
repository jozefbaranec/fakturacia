// Calendar arithmetic for the invoice form. tests/test_dates.py checks it in several time zones.
const InvoiceDates = (() => {
  // "2026-03-22" + 14 -> "2026-04-05". Computed entirely in UTC: local time would lose a day
  // when the clocks change between the two dates.
  function addDays(isoDate, days) {
    const d = new Date(isoDate + "T00:00:00Z");
    d.setUTCDate(d.getUTCDate() + Number(days));
    return d.toISOString().slice(0, 10);
  }

  // The user's calendar date, which near midnight differs from the UTC one
  function today() {
    const now = new Date();
    return new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())).toISOString().slice(0, 10);
  }

  return { addDays, today };
})();

if (typeof module !== "undefined") module.exports = InvoiceDates;
