"""What each plan includes. Money is in millionths of a US dollar."""

from __future__ import annotations

from dataclasses import dataclass

DOLLAR = 1_000_000


@dataclass(frozen=True)
class Plan:
    name: str
    members: int
    api_keys: int
    ai_monthly_micros: int
    requests_per_minute: int
    storage_items: int  # product-defined units, such as help passages


PLANS = {
    "free": Plan("Free", 3, 2, 1 * DOLLAR, 120, 500),
    "team": Plan("Team", 15, 10, 40 * DOLLAR, 600, 5_000),
    "business": Plan("Business", 100, 50, 300 * DOLLAR, 3_000, 20_000),
}
