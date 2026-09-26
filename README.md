# Taptap Send rate tracker

Records Taptap Send's USD→BDT and EUR→BDT rates every 6 hours.

![Rate chart](rates_chart.png)

- `rates.csv` – full history (open in Google Sheets or Excel)
- `last_response.json` – the most recent raw response, for debugging
- Change the schedule in `.github/workflows/track-rates.yml`
- Change which lines are charted with `CHART_SERIES` in `fetch_rates.py`
