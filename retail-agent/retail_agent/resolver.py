"""Catalog and customer resolution helpers."""

from __future__ import annotations

import re
import sqlite3
from typing import Any


PRODUCT_SYNONYMS = {
    "tee": "Classic Tee",
    "tees": "Classic Tee",
    "t shirt": "Classic Tee",
    "tshirt": "Classic Tee",
    "shirt": "Classic Tee",
    "classic tee": "Classic Tee",
    "hoodie": "Pullover Hoodie",
    "hoodies": "Pullover Hoodie",
    "pullover": "Pullover Hoodie",
    "pullover hoodie": "Pullover Hoodie",
    "tote": "Canvas Tote",
    "totes": "Canvas Tote",
    "canvas tote": "Canvas Tote",
    "canvas totes": "Canvas Tote",
    "bag": "Canvas Tote",
    "bags": "Canvas Tote",
    "mug": "Ceramic Mug",
    "mugs": "Ceramic Mug",
    "ceramic mug": "Ceramic Mug",
    "ceramic mugs": "Ceramic Mug",
    "socks": "Wool Socks",
    "sock": "Wool Socks",
    "wool socks": "Wool Socks",
}

SIZE_ALIASES = {
    "s": "S",
    "small": "S",
    "m": "M",
    "medium": "M",
    "l": "L",
    "large": "L",
}


def normalize_text(text: str | None) -> str:
    """Normalize human-entered text for deterministic matching."""
    if text is None:
        return ""
    normalized = text.casefold().replace("-", " ")
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def normalize_size(text: str | None) -> str | None:
    """Normalize supported size names to S, M, or L."""
    normalized = normalize_text(text)
    if not normalized:
        return None
    return SIZE_ALIASES.get(normalized)


def resolve_customer(
    conn: sqlite3.Connection, customer_query: str
) -> dict[str, Any]:
    """Resolve a customer by exact or case-insensitive name."""
    query = normalize_text(customer_query)
    if not query:
        return {
            "ok": False,
            "error": "customer_not_found",
            "message": "Customer query is blank.",
        }

    rows = conn.execute(
        """
        SELECT customer_id, name, email, joined_date
        FROM customers
        WHERE lower(name) = lower(?)
        ORDER BY customer_id
        """,
        (customer_query.strip(),),
    ).fetchall()

    if not rows:
        return {
            "ok": False,
            "error": "customer_not_found",
            "message": f"No customer matched {customer_query!r}.",
            "query": customer_query,
        }

    if len(rows) > 1:
        return {
            "ok": False,
            "error": "customer_ambiguous",
            "message": f"Multiple customers matched {customer_query!r}.",
            "options": [_customer(row) for row in rows],
        }

    customer = _customer(rows[0])
    return {
        "ok": True,
        "type": "customer",
        "customer_id": customer["customer_id"],
        "display": customer["name"],
        "customer": customer,
    }


def resolve_product_or_sku(
    conn: sqlite3.Connection,
    query: str,
    color: str | None = None,
    size: str | None = None,
    require_sku: bool = True,
) -> dict[str, Any]:
    """Resolve product text plus optional variant attributes to a SKU/product."""
    product = _resolve_product(conn, query)
    if product is None:
        return {
            "ok": False,
            "error": "product_not_found",
            "message": f"No product matched {query!r}.",
            "query": query,
        }

    if not require_sku:
        return {"ok": True, "type": "product", "product": product}

    target_color = normalize_text(color)
    target_size = normalize_size(size)
    if size and target_size is None:
        return {
            "ok": False,
            "error": "invalid_size",
            "message": f"Unsupported size {size!r}; use S/small, M/medium, or L/large.",
            "query": query,
        }

    rows = conn.execute(
        """
        SELECT s.sku, s.product_id, p.product_name, p.category, s.color, s.size,
               s.retail_price
        FROM skus s
        JOIN products p ON p.product_id = s.product_id
        WHERE s.product_id = ?
        ORDER BY s.sku
        """,
        (product["product_id"],),
    ).fetchall()

    matches = []
    for row in rows:
        if target_color and normalize_text(row["color"]) != target_color:
            continue
        if target_size and row["size"] != target_size:
            continue
        matches.append(_sku(row))

    if len(matches) == 1:
        return {
            "ok": True,
            "type": "sku",
            "sku": matches[0]["sku"],
            "display": _sku_display(matches[0]),
            "product": product,
            "match": matches[0],
        }
    if not matches:
        return {
            "ok": False,
            "error": "sku_not_found",
            "message": f"No SKU matched {query!r} with the supplied variant filters.",
            "product": product,
            "filters": {"color": color, "size": size},
        }

    return {
        "ok": False,
        "error": "sku_ambiguous",
        "message": f"Multiple SKUs matched {query!r}; specify color and/or size.",
        "product": product,
        "options": matches,
    }


def search_catalog(conn: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    """Return product/SKU matches for debugging and clarification."""
    normalized_query = normalize_text(query)
    rows = conn.execute(
        """
        SELECT s.sku, s.product_id, p.product_name, p.category, s.color, s.size,
               s.retail_price
        FROM skus s
        JOIN products p ON p.product_id = s.product_id
        ORDER BY p.product_name, s.color, s.size, s.sku
        """
    ).fetchall()

    results = []
    for row in rows:
        sku = _sku(row)
        haystack = normalize_text(
            " ".join(
                value or ""
                for value in (
                    sku["sku"],
                    sku["product_id"],
                    sku["product_name"],
                    sku["category"],
                    sku["color"],
                    sku["size"],
                )
            )
        )
        synonym_product = _synonym_product_name(normalized_query)
        if normalized_query in haystack or (
            synonym_product
            and normalize_text(sku["product_name"])
            == normalize_text(synonym_product)
        ):
            results.append(sku)
    return results


def _resolve_product(
    conn: sqlite3.Connection, query: str
) -> dict[str, Any] | None:
    normalized = normalize_text(query)
    synonym = _synonym_product_name(normalized)
    if synonym:
        row = conn.execute(
            """
            SELECT product_id, product_name, category
            FROM products
            WHERE lower(product_name) = lower(?)
            """,
            (synonym,),
        ).fetchone()
        return _product(row) if row else None

    rows = conn.execute(
        """
        SELECT product_id, product_name, category
        FROM products
        ORDER BY product_name
        """
    ).fetchall()
    for row in rows:
        product = _product(row)
        if normalized in {
            normalize_text(product["product_id"]),
            normalize_text(product["product_name"]),
        }:
            return product
    for row in rows:
        product = _product(row)
        if normalized and normalized in normalize_text(product["product_name"]):
            return product
    return None


def _synonym_product_name(normalized_query: str) -> str | None:
    for synonym, product_name in PRODUCT_SYNONYMS.items():
        if normalized_query == synonym:
            return product_name
    tokens = set(normalized_query.split())
    for synonym, product_name in PRODUCT_SYNONYMS.items():
        synonym_tokens = set(synonym.split())
        if synonym_tokens and synonym_tokens.issubset(tokens):
            return product_name
    return None


def _product(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "product_id": row["product_id"],
        "product_name": row["product_name"],
        "category": row["category"],
    }


def _sku(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "sku": row["sku"],
        "product_id": row["product_id"],
        "product_name": row["product_name"],
        "category": row["category"],
        "color": row["color"],
        "size": row["size"],
        "retail_price": row["retail_price"],
    }


def _customer(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "customer_id": row["customer_id"],
        "name": row["name"],
        "email": row["email"],
        "joined_date": row["joined_date"],
    }


def _sku_display(sku: dict[str, Any]) -> str:
    variants = [value for value in (sku["color"], sku["size"]) if value]
    if variants:
        return f"{sku['product_name']} ({', '.join(variants)})"
    return sku["product_name"]
