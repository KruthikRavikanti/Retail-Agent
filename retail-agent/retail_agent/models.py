"""Domain model types used by the retail agent."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


TODAY = "2026-06-19"
LAST_MONTH_START = "2026-05-01"
LAST_MONTH_END = "2026-05-31"


@dataclass(frozen=True)
class Product:
    product_id: str
    product_name: str
    category: str


@dataclass(frozen=True)
class Sku:
    sku: str
    product_id: str
    color: str | None
    size: str | None
    retail_price: Decimal


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    email: str
    joined_date: str


@dataclass(frozen=True)
class SupplierOffer:
    supplier_id: str
    product_id: str
    unit_cost: Decimal
    lead_time_days: int
