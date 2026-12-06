"""Historical currency conversion using Frankfurter reference rates."""

from __future__ import annotations

import time
from collections import OrderedDict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import httpx

from app.core.exceptions import AppError

_RATES_URL = "https://api.frankfurter.dev/v2/rates"
_CACHE_TTL_SECONDS = 24 * 60 * 60
_CACHE_MAX_ENTRIES = 64
_PREVIOUS_RATE_DAYS = 7
_RATE_CACHE: OrderedDict[
    tuple[str, str, date, date], tuple[float, dict[date, Decimal]]
] = OrderedDict()


async def historical_rates(
    base: str,
    quote: str,
    start_date: date,
    end_date: date,
) -> dict[date, Decimal]:
    """Fetch a historical rate series for one currency pair, caching it in-process."""
    if base == quote:
        return {}
    if end_date > date.today():
        raise AppError(
            "Historical exchange rates are unavailable for future transaction dates",
            code="exchange_rate_unavailable",
            status_code=422,
        )

    range_start = start_date - timedelta(days=_PREVIOUS_RATE_DAYS)
    key = (base, quote, range_start, end_date)
    now = time.monotonic()
    cached = _RATE_CACHE.get(key)
    if cached is not None and now - cached[0] < _CACHE_TTL_SECONDS:
        _RATE_CACHE.move_to_end(key)
        return cached[1]

    params = {
        "from": range_start.isoformat(),
        "to": end_date.isoformat(),
        "base": base,
        "quotes": quote,
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(_RATES_URL, params=params)
            response.raise_for_status()
    except httpx.TimeoutException as exc:
        raise AppError(
            "The historical exchange-rate service timed out",
            code="exchange_rate_unavailable",
            status_code=502,
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise AppError(
            "The historical exchange-rate service could not provide this currency pair or date",
            code="exchange_rate_unavailable",
            status_code=502,
        ) from exc
    except httpx.RequestError as exc:
        raise AppError(
            "The historical exchange-rate service is unavailable",
            code="exchange_rate_unavailable",
            status_code=502,
        ) from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise AppError(
            "The historical exchange-rate service returned invalid data",
            code="exchange_rate_unavailable",
            status_code=502,
        ) from exc
    if not isinstance(payload, list):
        raise AppError(
            "The historical exchange-rate service returned invalid data",
            code="exchange_rate_unavailable",
            status_code=502,
        )

    rates: dict[date, Decimal] = {}
    try:
        for item in payload:
            observation_date = date.fromisoformat(item["date"])
            rate = Decimal(str(item["rate"]))
            if item["base"] != base or item["quote"] != quote or not rate.is_finite() or rate <= 0:
                raise ValueError("Invalid exchange-rate observation")
            rates[observation_date] = rate
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise AppError(
            "The historical exchange-rate service returned invalid data",
            code="exchange_rate_unavailable",
            status_code=502,
        ) from exc

    if not rates:
        raise AppError(
            f"No historical rate is available for {base}/{quote}",
            code="exchange_rate_unavailable",
            status_code=422,
        )

    _RATE_CACHE[key] = (time.monotonic(), rates)
    _RATE_CACHE.move_to_end(key)
    while len(_RATE_CACHE) > _CACHE_MAX_ENTRIES:
        _RATE_CACHE.popitem(last=False)
    return rates


def rate_on_or_before(rates: dict[date, Decimal], value: date) -> Decimal:
    """Use the latest published observation on or before a transaction date."""
    available_dates = [rate_date for rate_date in rates if rate_date <= value]
    if not available_dates:
        raise AppError(
            f"No historical exchange rate is available on or before {value.isoformat()}",
            code="exchange_rate_unavailable",
            status_code=422,
        )
    rate_date = max(available_dates)
    if (value - rate_date).days > _PREVIOUS_RATE_DAYS:
        raise AppError(
            f"No recent historical exchange rate is available for {value.isoformat()}",
            code="exchange_rate_unavailable",
            status_code=422,
        )
    return rates[rate_date]
