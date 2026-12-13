# Remittance rate tracker

Every 6 hours this records:

- Taptap Send USD→BDT (from the US) and EUR→BDT (from Germany)
- Wise USD→EUR mid-market rate, and Wise's fee for converting 100, 1,000 and 5,000 USD

**Interactive page with calculator:** see `index.html` (published with GitHub Pages).

![Rate chart, last 45 days](rates_chart.png)

## Files

- `rates.csv` – Taptap Send history
- `wise_quotes.csv` – Wise fee quotes
- `wise_mid.csv` – Wise daily mid-market USD→EUR
- `raw/` – the latest raw responses, for debugging

Settings (amounts, incentive, chart window) are at the top of `fetch_rates.py`.
