"""Historical exchange-rate client behavior."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.core.exceptions import AppError
from app.services import exchange_rates
from app.services.exchange_rates import historical_rates, rate_on_or_before


async def test_historical_rates_are_cached_and_use_previous_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exchange_rates._RATE_CACHE.clear()
    calls = 0

    async def fake_get(
        _client: httpx.AsyncClient, _url: str, *, params: dict[str, str]
    ) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert params["from"] == "2024-06-01"
        assert params["to"] == "2024-06-08"
        return httpx.Response(
            200,
            request=httpx.Request("GET", "https://api.frankfurter.dev/v2/rates"),
            json=[
                {
                    "date": "2024-06-07",
                    "base": "USD",
                    "quote": "NPR",
                    "rate": 133.25,
                }
            ],
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    rates = await historical_rates("USD", "NPR", date(2024, 6, 8), date(2024, 6, 8))
    cached_rates = await historical_rates("USD", "NPR", date(2024, 6, 8), date(2024, 6, 8))

    assert calls == 1
    assert cached_rates == rates
    assert rate_on_or_before(rates, date(2024, 6, 8)) == Decimal("133.25")


async def test_historical_rate_requires_an_observation_within_seven_days() -> None:
    with pytest.raises(AppError) as exc_info:
        rate_on_or_before({date(2024, 6, 1): Decimal("133.25")}, date(2024, 6, 9))

    assert exc_info.value.code == "exchange_rate_unavailable"
