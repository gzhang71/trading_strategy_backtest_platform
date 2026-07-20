import time

import requests

from config.settings import POLYGON_API_KEY

BASE_URL = "https://api.polygon.io"


class PolygonClient:
    def __init__(self, api_key: str = POLYGON_API_KEY):
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {api_key}"})

    def _get(self, endpoint: str, params: dict = None) -> dict:
        url = f"{BASE_URL}{endpoint}"
        resp = self.session.get(url, params=params or {}, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def _paginate(self, endpoint: str, params: dict = None) -> list[dict]:
        results = []
        url: str | None = f"{BASE_URL}{endpoint}"
        query: dict | None = params
        while url:
            resp = self.session.get(url, params=query or {}, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            results.extend(data.get("results", []))
            next_url = data.get("next_url")
            if next_url:
                url = next_url
                query = None  # params already encoded in next_url
            else:
                url = None
            time.sleep(0.12)
        return results

    def get_stock_aggregates(
        self,
        ticker: str,
        from_date: str,
        to_date: str,
        multiplier: int = 1,
        timespan: str = "hour",
        adjusted: bool = True,
    ) -> list[dict]:
        endpoint = f"/v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/{from_date}/{to_date}"
        params = {
            "adjusted": str(adjusted).lower(),
            "sort": "asc",
            "limit": 50000,
        }
        data = self._get(endpoint, params)
        return data.get("results", [])

    def get_option_contracts(
        self,
        underlying: str,
        expiration_date_gte: str = None,
        expiration_date_lte: str = None,
        option_type: str = None,
        strike_price_gte: float = None,
        strike_price_lte: float = None,
        limit: int = 1000,
    ) -> list[dict]:
        endpoint = f"/v3/reference/options/{underlying}"
        params: dict = {"limit": limit}
        if expiration_date_gte:
            params["expiration_date.gte"] = expiration_date_gte
        if expiration_date_lte:
            params["expiration_date.lte"] = expiration_date_lte
        if option_type:
            params["contract_type"] = option_type
        if strike_price_gte is not None:
            params["strike_price.gte"] = strike_price_gte
        if strike_price_lte is not None:
            params["strike_price.lte"] = strike_price_lte
        return self._paginate(endpoint, params)

    def get_option_aggregates(
        self,
        option_ticker: str,
        from_date: str,
        to_date: str,
        multiplier: int = 1,
        timespan: str = "day",
    ) -> list[dict]:
        endpoint = f"/v2/aggs/ticker/{option_ticker}/range/{multiplier}/{timespan}/{from_date}/{to_date}"
        params = {"sort": "asc", "limit": 50000}
        data = self._get(endpoint, params)
        return data.get("results", [])

    def get_option_snapshot(self, underlying: str) -> list[dict]:
        """Current greeks/IV snapshot for all options on an underlying."""
        endpoint = f"/v3/snapshot/options/{underlying}"
        return self._paginate(endpoint, {"limit": 250})

    def get_ticker_details(self, ticker: str) -> dict:
        data = self._get(f"/v3/reference/tickers/{ticker}")
        return data.get("results", {})
