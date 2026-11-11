from __future__ import annotations

from .history import amount


def entry_levels(events, market_slug: str, signed_quantity: float, average_price=None) -> list[dict]:
    signed = amount(signed_quantity)
    if signed is None or abs(signed) < 1e-8:
        return []
    target = abs(signed)
    outcome = "Up" if signed > 0 else "Down"
    average = amount(average_price)
    fallback = ([{"outcome": outcome, "price": average, "quantity": target, "is_average": True}]
                if average is not None and 0 <= average <= 1 else [])
    unique = {row.get("id") or f"row:{index}": row for index, row in enumerate(events)
              if row.get("market") == market_slug}
    lots: dict[float, float] = {}
    incomplete = False
    for row in sorted(unique.values(), key=lambda item: (item.get("timestamp_ms") or 0, str(item.get("id")))):
        side = row.get("side")
        if row.get("outcome") not in ("Up", "Down"):
            incomplete = True
            continue
        if row["outcome"] != outcome:
            continue
        if side == "SETTLE":
            lots.clear()
            incomplete = False
            continue
        quantity = amount(row.get("quantity"))
        if side not in ("BUY", "SELL") or quantity is None or quantity <= 0:
            incomplete = True
            continue
        if side == "BUY":
            price = amount(row.get("price"))
            if price is None or not 0 <= price <= 1:
                incomplete = True
                continue
            price = round(price, 10)
            lots[price] = lots.get(price, 0.0) + quantity
        else:
            total = sum(lots.values())
            if quantity >= total - 1e-8:
                lots.clear()
                incomplete = False
            else:
                lots = {price: held * (1 - quantity / total) for price, held in lots.items()}
    total = sum(lots.values())
    if incomplete or abs(total - target) > 1e-4 or total <= 0:
        return fallback
    weighted_average = sum(price * quantity for price, quantity in lots.items()) / total
    if average is not None and abs(weighted_average - average) > 1e-4:
        return fallback
    return [{"outcome": outcome, "price": price, "quantity": quantity * target / total, "is_average": False}
            for price, quantity in lots.items() if quantity > 1e-8]
