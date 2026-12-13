#!/usr/bin/env python3
"""Track Taptap Send (USD/EUR -> BDT) and Wise (USD -> EUR) rates.

Each run:
  - appends Taptap Send rates to rates.csv
  - appends Wise USD->EUR quotes (with fees) to wise_quotes.csv
  - refreshes Wise's daily USD->EUR mid-market history in wise_mid.csv
  - redraws rates_chart.png for the last 45 days
"""
import csv
import json
import os
import sys
import urllib.parse
import urllib.request
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path

# --- Taptap Send -----------------------------------------------------------
TAPTAP_URL = "https://api.taptapsend.com/api/fxRates"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36")
TAPTAP_HEADERS = {
    "Appian-Version": "web/2022-05-03.0",
    "X-Device-Id": "web",
    "X-Device-Model": "web",
    "Accept": "*/*",
    "Origin": "https://www.taptapsend.com",
    "Referer": "https://www.taptapsend.com/",
    "User-Agent": BROWSER_UA,
}
TARGET = "BDT"
# Rates to record: (send currency, sending-country code).
CHART_SERIES = [("USD", "US"), ("EUR", "DE")]

# --- Wise ------------------------------------------------------------------
WISE_PRICE_URL = "https://wise.com/gateway/v1/price"
WISE_HISTORY_URL = "https://wise.com/rates/history+live"
WISE_HEADERS = {"Accept": "application/json", "User-Agent": BROWSER_UA}
# Wise's fee depends on the amount, so quote a few amounts each run.
WISE_AMOUNTS = [100, 1000, 5000]
# Converting money already in your Wise USD balance into your EUR balance.
WISE_PAY_IN = "BALANCE"
WISE_PAY_OUT = "BALANCE"

# --- Chart -----------------------------------------------------------------
WINDOW_DAYS = 45
INCENTIVE = 0.025        # Bangladesh government remittance incentive
REF_AMOUNT = 1000        # USD amount used for the "after Wise fee" lines

# --- Alerts ----------------------------------------------------------------
# Open a GitHub issue (GitHub then emails you) when a rate beats its highest
# rate of the previous ALERT_DAYS days:
#   - Taptap Send EUR->BDT (from Germany)
#   - Wise USD->EUR
ALERT_DAYS = 7
ALERT_EUR_AMOUNT = 1000  # example amount in the Taptap email
ALERT_USD_AMOUNT = 1000  # example amount in the Wise email
PAGE_URL = "https://hemel-ags.github.io/taptap-rate-tracker/"
# ---------------------------------------------------------------------------

HERE = Path(__file__).parent
RATES_CSV = HERE / "rates.csv"
QUOTES_CSV = HERE / "wise_quotes.csv"
MID_CSV = HERE / "wise_mid.csv"
CHART_PATH = HERE / "rates_chart.png"
RAW_DIR = HERE / "raw"

RATE_FIELDS = ["timestamp_utc", "send_currency", "send_country", "receive_currency", "rate"]
QUOTE_FIELDS = ["timestamp_utc", "amount_usd", "fee_usd", "eur_received", "wise_rate",
                "pay_in", "pay_out"]


def get_json(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def save_raw(name, data):
    RAW_DIR.mkdir(exist_ok=True)
    (RAW_DIR / name).write_text(json.dumps(data, indent=2))


def num(value):
    """Turn 12.3, "12.3" or {"value": 12.3} into a float (None if impossible)."""
    if isinstance(value, dict):
        value = value.get("value", value.get("amount"))
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def append_csv(path, fields, rows):
    new_file = not path.exists()
    with open(path, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        if new_file:
            writer.writeheader()
        writer.writerows(rows)


# --- Taptap Send -----------------------------------------------------------

def extract_taptap(data, now):
    rows = []
    for country in data.get("availableCountries", []):
        src = country.get("currency")
        code = country.get("isoCountryCode", "?")
        if (src, code) not in CHART_SERIES:
            continue
        for corridor in country.get("corridors", []):
            if corridor.get("currency") == TARGET and corridor.get("fxRate") is not None:
                rows.append({"timestamp_utc": now, "send_currency": src, "send_country": code,
                             "receive_currency": TARGET, "rate": float(corridor["fxRate"])})
    return rows


# --- Wise ------------------------------------------------------------------

def parse_wise_quote(data, amount):
    options = data if isinstance(data, list) else (data.get("prices") or data.get("data") or [])
    options = [o for o in options if isinstance(o, dict) and num(o.get("targetAmount")) is not None]
    if not options:
        raise ValueError(f"no price options for {amount} USD")
    exact = [o for o in options
             if o.get("payInMethod") == WISE_PAY_IN and o.get("payOutMethod") == WISE_PAY_OUT]
    best = exact[0] if exact else max(options, key=lambda o: num(o["targetAmount"]))
    eur = num(best["targetAmount"])
    fee = num(best.get("total"))
    if fee is None:
        fee = num(best.get("fee")) or 0.0
    rate = num(best.get("midRate")) or num(best.get("rate")) or eur / (amount - fee)
    return {"amount_usd": amount, "fee_usd": round(fee, 2), "eur_received": round(eur, 2),
            "wise_rate": rate, "pay_in": best.get("payInMethod", "?"),
            "pay_out": best.get("payOutMethod", "?")}


def fetch_wise_quotes(now):
    rows, raw = [], {}
    for amount in WISE_AMOUNTS:
        query = urllib.parse.urlencode({"sourceAmount": amount, "sourceCurrency": "USD",
                                        "targetCurrency": "EUR"})
        data = get_json(f"{WISE_PRICE_URL}?{query}", WISE_HEADERS)
        raw[amount] = data
        rows.append({"timestamp_utc": now, **parse_wise_quote(data, amount)})
    save_raw("wise_price.json", raw)
    return rows


# Different ways of asking Wise for past rates; the first one that works is used.
WISE_HISTORY_QUERIES = [
    {"length": 2, "unit": "month", "resolution": "daily"},
    {"length": 60, "unit": "day", "resolution": "daily"},
    {"length": 30, "unit": "day", "resolution": "hourly"},
]


def update_wise_mid(today_rate=None):
    """Keep wise_mid.csv up to date. Today's rate from the quote is always added,
    so the chart works even if Wise's history request is rejected."""
    points = {}
    if MID_CSV.exists():
        with open(MID_CSV, newline="") as f:
            points = {r["date"]: float(r["rate"]) for r in csv.DictReader(f)}

    problems = []
    for params in WISE_HISTORY_QUERIES:
        query = urllib.parse.urlencode({"source": "USD", "target": "EUR", **params})
        try:
            data = get_json(f"{WISE_HISTORY_URL}?{query}", WISE_HEADERS)
        except Exception as e:
            problems.append(f"{params}: {e}")
            continue
        found = 0
        for p in data if isinstance(data, list) else []:
            t, v = p.get("time"), num(p.get("value"))
            if t is None or v is None:
                continue
            day = datetime.fromtimestamp(float(t) / 1000, timezone.utc).date().isoformat()
            points[day] = v
            found += 1
        if found:
            save_raw("wise_history.json", data)
            print(f"Wise history: {found} points using {params}")
            break
        problems.append(f"{params}: no points")
    else:
        print("Wise history unavailable (using today's rate only): " + "; ".join(problems))

    if today_rate:
        points[datetime.now(timezone.utc).date().isoformat()] = today_rate
    if not points:
        return
    with open(MID_CSV, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["date", "rate"])
        for day in sorted(points):
            writer.writerow([day, points[day]])


# --- Loading and maths (shared by the chart) --------------------------------

def at_or_before(series, key):
    """series: sorted list of (key, value). Value at the last key <= key, else the first."""
    if not series:
        return None
    i = bisect_right([k for k, _ in series], key) - 1
    return series[max(i, 0)][1]


def fee_for(points, amount):
    """Wise fee for `amount`, interpolating between quoted amounts."""
    pts = sorted(points)
    if len(pts) == 1:
        a, f = pts[0]
        return f * amount / a
    for (a1, f1), (a2, f2) in zip(pts, pts[1:]):
        if amount <= a2 or (a2, f2) == pts[-1]:
            return f1 + (f2 - f1) * (amount - a1) / (a2 - a1)


def load_data():
    taptap = {key: [] for key in CHART_SERIES}
    if RATES_CSV.exists():
        with open(RATES_CSV, newline="") as f:
            for r in csv.DictReader(f):
                key = (r["send_currency"], r["send_country"])
                if key in taptap:
                    taptap[key].append((datetime.fromisoformat(r["timestamp_utc"]), float(r["rate"])))
    for key in taptap:
        taptap[key].sort()

    mid = []
    if MID_CSV.exists():
        with open(MID_CSV, newline="") as f:
            mid = sorted((datetime.fromisoformat(r["date"] + "T12:00:00+00:00"), float(r["rate"]))
                         for r in csv.DictReader(f))

    grouped = {}
    if QUOTES_CSV.exists():
        with open(QUOTES_CSV, newline="") as f:
            for r in csv.DictReader(f):
                grouped.setdefault(r["timestamp_utc"], []).append(
                    (float(r["amount_usd"]), float(r["fee_usd"])))
    quotes = sorted((datetime.fromisoformat(t), pts) for t, pts in grouped.items())
    return taptap, mid, quotes


def plot():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    taptap, mid, quotes = load_data()
    cutoff = datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)
    usd = [(t, v) for t, v in taptap[("USD", "US")] if t >= cutoff]
    eur = [(t, v) for t, v in taptap[("EUR", "DE")] if t >= cutoff]
    mid_w = [(t, v) for t, v in mid if t >= cutoff]
    boost = 1 + INCENTIVE

    def wise_after_fee(t, rate):
        pts = at_or_before(quotes, t)
        return rate * (1 - fee_for(pts, REF_AMOUNT) / REF_AMOUNT) if pts else None

    fig, axes = plt.subplots(4, 1, figsize=(10, 14), sharex=True)
    pct = f"+{INCENTIVE * 100:g}%"

    def line(ax, pts, label, **kw):
        if pts:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], label=label, linewidth=1.6, **kw)

    ax = axes[0]
    line(ax, usd, "Taptap rate", marker="o", markersize=2)
    line(ax, [(t, v * boost) for t, v in usd], f"With {pct} incentive", linestyle="--")
    ax.set_title(f"USD → BDT (Taptap, from US)" + (f"   latest: {usd[-1][1]:.2f}" if usd else ""),
                 loc="left")

    ax = axes[1]
    line(ax, eur, "Taptap rate", marker="o", markersize=2)
    line(ax, [(t, v * boost) for t, v in eur], f"With {pct} incentive", linestyle="--")
    ax.set_title(f"EUR → BDT (Taptap, from DE)" + (f"   latest: {eur[-1][1]:.2f}" if eur else ""),
                 loc="left")

    ax = axes[2]
    line(ax, mid_w, "Mid-market")
    after = [(t, wise_after_fee(t, v)) for t, v in mid_w]
    line(ax, [p for p in after if p[1] is not None], f"After Wise fee ({REF_AMOUNT} USD)",
         linestyle="--")
    ax.set_title("USD → EUR (Wise)", loc="left")

    ax = axes[3]
    direct, via = [], []
    for t, usd_rate in usd:
        eur_rate, mid_rate = at_or_before(eur, t), at_or_before(mid, t)
        wise_rate = wise_after_fee(t, mid_rate) if mid_rate else None
        direct.append((t, usd_rate * boost))
        if eur_rate and wise_rate:
            via.append((t, wise_rate * eur_rate * boost))
    line(ax, direct, "Direct: USD → BDT (Taptap)")
    line(ax, via, "Via EUR: Wise → Taptap")
    ax.set_title(f"BDT per 1 USD, with {pct} incentive ({REF_AMOUNT} USD sent)", loc="left")

    for ax in axes:
        ax.grid(alpha=0.3)
        ax.legend(loc="upper left", fontsize=8)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    fig.suptitle(f"Rates, last {WINDOW_DAYS} days", fontweight="bold")
    fig.tight_layout()
    fig.savefig(CHART_PATH, dpi=110)
    plt.close(fig)


def new_high(series):
    """series: sorted [(time, rate)]. Returns (latest, previous high) if the latest
    rate beats every rate of the previous ALERT_DAYS days, else None."""
    if len(series) < 2:
        return None
    latest_t, latest = series[-1]
    since = latest_t - timedelta(days=ALERT_DAYS)
    previous = [v for t, v in series[:-1] if t >= since]
    if previous and latest > max(previous):
        return latest, max(previous)
    return None


def wise_rate_series():
    rows = {}
    if QUOTES_CSV.exists():
        with open(QUOTES_CSV, newline="") as f:
            for r in csv.DictReader(f):
                rows.setdefault(r["timestamp_utc"], []).append(r)
    series = []
    for t, qs in rows.items():
        q = min(qs, key=lambda r: abs(float(r["amount_usd"]) - ALERT_USD_AMOUNT))
        series.append((datetime.fromisoformat(t), float(q["wise_rate"]),
                       [(float(r["amount_usd"]), float(r["fee_usd"])) for r in qs]))
    return sorted(series)


def check_alerts():
    """Write one message file per alert into ALERT_DIR."""
    alert_dir = os.environ.get("ALERT_DIR")
    if not alert_dir:
        return
    Path(alert_dir).mkdir(parents=True, exist_ok=True)
    taptap, _, _ = load_data()
    footer = f"Check the calculator: {PAGE_URL}\n\n_You can close this issue once you've seen it._\n"

    hit = new_high(taptap.get(("EUR", "DE"), []))
    if hit:
        rate, old = hit
        n = ALERT_EUR_AMOUNT
        (Path(alert_dir) / "taptap_eur.md").write_text(
            f"Taptap EUR→BDT hit a new {ALERT_DAYS}-day high: {rate:.2f}\n\n"
            f"Taptap Send EUR→BDT (from Germany) is now **{rate:.2f}**, "
            f"above the previous {ALERT_DAYS}-day high of {old:.2f}.\n\n"
            f"- {n} EUR → {n * rate:,.0f} BDT\n"
            f"- With {INCENTIVE * 100:g}% incentive → {n * rate * (1 + INCENTIVE):,.0f} BDT\n\n" + footer)
        print(f"ALERT: Taptap EUR new {ALERT_DAYS}-day high {rate} (previous {old})")
    else:
        print(f"No Taptap EUR alert this run.")

    wise = wise_rate_series()
    hit = new_high([(t, v) for t, v, _ in wise])
    if hit:
        rate, old = hit
        n = ALERT_USD_AMOUNT
        fee = fee_for(wise[-1][2], n)
        (Path(alert_dir) / "wise_usd_eur.md").write_text(
            f"Wise USD→EUR hit a new {ALERT_DAYS}-day high: {rate:.4f}\n\n"
            f"Wise USD→EUR is now **{rate:.4f}**, above the previous "
            f"{ALERT_DAYS}-day high of {old:.4f}. A good moment to convert USD to EUR.\n\n"
            f"- {n} USD → fee {fee:.2f} USD → {(n - fee) * rate:,.2f} EUR\n\n" + footer)
        print(f"ALERT: Wise USD->EUR new {ALERT_DAYS}-day high {rate} (previous {old})")
    else:
        print(f"No Wise alert this run.")


def main():
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    try:
        data = get_json(TAPTAP_URL, TAPTAP_HEADERS)
    except Exception as e:
        sys.exit(f"Taptap request failed: {e}\nCheck TAPTAP_URL and TAPTAP_HEADERS against DevTools.")
    save_raw("taptap.json", data)
    rows = extract_taptap(data, now)
    if not rows:
        sys.exit("Taptap responded but no USD/EUR -> BDT rates were found. See raw/taptap.json.")
    append_csv(RATES_CSV, RATE_FIELDS, rows)
    for r in rows:
        print(f"Taptap {r['send_currency']} ({r['send_country']}) -> BDT: {r['rate']}")

    errors = []
    today_rate = None
    try:
        quotes = fetch_wise_quotes(now)
        append_csv(QUOTES_CSV, QUOTE_FIELDS, quotes)
        today_rate = quotes[0]["wise_rate"]
        for q in quotes:
            print(f"Wise {q['amount_usd']} USD: fee {q['fee_usd']} USD -> {q['eur_received']} EUR")
    except Exception as e:
        errors.append(f"Wise quote failed: {e}")
    try:
        update_wise_mid(today_rate)
    except Exception as e:
        errors.append(f"Wise history failed: {e}")

    plot()
    check_alerts()
    if errors:
        # Taptap data is still saved and committed; the red run tells you Wise needs a look.
        sys.exit("\n".join(errors) + "\nSee the files in raw/ for what Wise returned.")


if __name__ == "__main__":
    main()
