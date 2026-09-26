#!/usr/bin/env python3
"""Fetch Taptap Send exchange rates, append them to rates.csv, redraw rates_chart.png."""
import csv
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# --- Settings -------------------------------------------------------------
URL = "https://api.taptapsend.com/api/fxRates"
# Copy these from DevTools (fxRates -> Headers -> Request Headers) if they differ.
HEADERS = {
    "Appian-Version": "web/2022-05-03.0",
    "X-Device-Id": "web",
    "X-Device-Model": "web",
    "Accept": "*/*",
    "Origin": "https://www.taptapsend.com",
    "Referer": "https://www.taptapsend.com/",
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36"),
}
TARGET = "BDT"
SOURCE_CURRENCIES = {"USD", "EUR"}
# Lines drawn on the chart: (send currency, sending-country code).
# EUR is offered from many countries; change "DE" to the one you send from.
CHART_SERIES = [("USD", "US"), ("EUR", "DE")]
# ---------------------------------------------------------------------------

HERE = Path(__file__).parent
CSV_PATH = HERE / "rates.csv"
CHART_PATH = HERE / "rates_chart.png"
RAW_PATH = HERE / "last_response.json"
FIELDS = ["timestamp_utc", "send_currency", "send_country", "receive_currency", "rate"]


def fetch():
    req = urllib.request.Request(URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def extract(data, now):
    rows = []
    for country in data.get("availableCountries", []):
        src = country.get("currency")
        if src not in SOURCE_CURRENCIES:
            continue
        for corridor in country.get("corridors", []):
            if corridor.get("currency") == TARGET and corridor.get("fxRate") is not None:
                rows.append({
                    "timestamp_utc": now,
                    "send_currency": src,
                    "send_country": country.get("isoCountryCode", "?"),
                    "receive_currency": TARGET,
                    "rate": float(corridor["fxRate"]),
                })
    return rows


def append(rows):
    new_file = not CSV_PATH.exists()
    with open(CSV_PATH, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerows(rows)


def plot():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    series = {key: ([], []) for key in CHART_SERIES}
    with open(CSV_PATH, newline="") as f:
        for row in csv.DictReader(f):
            key = (row["send_currency"], row["send_country"])
            if key in series:
                series[key][0].append(datetime.fromisoformat(row["timestamp_utc"]))
                series[key][1].append(float(row["rate"]))

    fig, axes = plt.subplots(len(CHART_SERIES), 1, figsize=(10, 3.6 * len(CHART_SERIES)), sharex=True)
    if len(CHART_SERIES) == 1:
        axes = [axes]
    for ax, key in zip(axes, CHART_SERIES):
        xs, ys = series[key]
        src, country = key
        if xs:
            ax.plot(xs, ys, marker="o", markersize=3, linewidth=1.6)
            ax.set_title(f"{src} → {TARGET} (from {country})   latest: {ys[-1]:.3f}", loc="left")
        else:
            ax.set_title(f"{src} → {TARGET} (from {country}): no data yet", loc="left")
        ax.grid(alpha=0.3)
        ax.set_ylabel(TARGET)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    fig.suptitle("Taptap Send rates", fontweight="bold")
    fig.tight_layout()
    fig.savefig(CHART_PATH, dpi=120)


def main():
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    try:
        data = fetch()
    except Exception as e:
        sys.exit(f"Request failed: {e}\nCheck URL and HEADERS against DevTools.")
    RAW_PATH.write_text(json.dumps(data, indent=2))
    rows = extract(data, now)
    if not rows:
        sys.exit("Got a response but found no USD/EUR -> BDT rates. "
                 "Open last_response.json and compare its structure with extract().")
    append(rows)
    plot()
    for r in rows:
        print(f"{r['send_currency']} ({r['send_country']}) -> {TARGET}: {r['rate']}")


if __name__ == "__main__":
    main()
