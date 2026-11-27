import json
import logging
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.utils import timezone

from .models import CURRENCY_CHOICES, ExchangeRate


logger = logging.getLogger(__name__)

MANUAL_RATES = {
    "USD": Decimal("1.0"),
    "EUR": Decimal("0.86"),
    "GBP": Decimal("0.75"),
    "CAD": Decimal("1.40"),
    "AUD": Decimal("1.53"),
    "INR": Decimal("89.0"),
    "KES": Decimal("129.0"),
}
FX_API_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR,GBP,CAD,AUD,INR,KES"


def _read_cached_rates():
    rows = {row.currency: row for row in ExchangeRate.objects.all()}
    rates = {currency: row.units_per_usd for currency, row in rows.items()}
    for currency, rate in MANUAL_RATES.items():
        rates.setdefault(currency, rate)
    return rates, rows


def _fetch_live_rates():
    request = Request(FX_API_URL, headers={"Accept": "application/json", "User-Agent": "Ledgerly/1.0"})
    with urlopen(request, timeout=3) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("base") != "USD"
        or not isinstance(payload.get("rates"), dict)
    ):
        raise ValueError("The exchange-rate service returned an unexpected response.")
    effective_date = date.fromisoformat(payload["date"])
    rates = {"USD": Decimal("1")}
    for currency, value in payload["rates"].items():
        if currency not in MANUAL_RATES or currency == "USD":
            continue
        rate = Decimal(str(value))
        if rate <= 0:
            raise ValueError(f"The exchange-rate service returned an invalid {currency} rate.")
        rates[currency] = rate
    if not rates or len(rates) == 1:
        raise ValueError("The exchange-rate service returned no supported rates.")
    return rates, effective_date


def get_exchange_rates():
    today = timezone.localdate()
    cached_rates, rows = _read_cached_rates()
    if rows and all(
        currency not in MANUAL_RATES
        or currency == "USD"
        or (currency in rows and timezone.localtime(rows[currency].fetched_at).date() == today)
        for currency in MANUAL_RATES
    ):
        source = (
            "Live rates (daily cache; KES manual)"
            if rows.get("KES") and rows["KES"].source == "manual"
            else "Live rates (daily cache)"
        )
        return cached_rates, source, max(
            (row.effective_date for row in rows.values()), default=today
        )

    try:
        live_rates, effective_date = _fetch_live_rates()
    except (
        URLError,
        TimeoutError,
        OSError,
        ValueError,
        InvalidOperation,
        json.JSONDecodeError,
        TypeError,
        KeyError,
    ) as error:
        logger.warning("Live exchange rates unavailable; using cached/manual rates: %s", error)
        source = "Cached rates" if any(row.source == "live" for row in rows.values()) else "Manual fallback rates"
        effective = max((row.effective_date for row in rows.values()), default=None)
        return cached_rates, source, effective

    fetched_at = timezone.now()
    for currency, rate in live_rates.items():
        if currency == "USD":
            continue
        ExchangeRate.objects.update_or_create(
            currency=currency,
            defaults={
                "units_per_usd": rate,
                "effective_date": effective_date,
                "fetched_at": fetched_at,
                "source": "live",
            },
        )
    if "KES" not in live_rates:
        ExchangeRate.objects.update_or_create(
            currency="KES",
            defaults={
                "units_per_usd": MANUAL_RATES["KES"],
                "effective_date": effective_date,
                "fetched_at": fetched_at,
                "source": "manual",
            },
        )
        live_rates["KES"] = MANUAL_RATES["KES"]
    return live_rates | {"USD": Decimal("1")}, "Live rates (daily cache; KES manual)", effective_date


def usd_per_unit(currency, rates):
    units_per_usd = rates.get(currency, Decimal("1"))
    return (Decimal("1") / units_per_usd).quantize(
        Decimal("0.0000000001"), rounding=ROUND_HALF_UP
    )
