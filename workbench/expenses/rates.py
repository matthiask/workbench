import datetime as dt

import requests


# Tried in order. The second host serves the same JSON shape (ECB reference
# rates) and is only asked when the first fails or answers without rates.
RATE_URLS = [
    "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@{version}/v1/currencies/chf.json",
    "https://allratestoday.com/api/compat/currency-api/{version}/v1/currencies/chf.json",
]


def _fetch_chf_rates(version):
    for url in RATE_URLS:
        try:
            data = requests.get(url.format(version=version), timeout=2).json()
        except requests.RequestException, ValueError:
            continue
        if data and data.get("chf"):
            return data["chf"]
    return {}


def exchange_rates(day=None):
    today = dt.date.today()
    day = day or today
    data = _fetch_chf_rates("latest" if day == today else day.isoformat())
    # Format from old api.exchangeratesapi.io endpoint
    return {
        "base": "CHF",
        "date": day.isoformat(),
        "rates": {curr.upper(): rate for curr, rate in data.items()},
    }
