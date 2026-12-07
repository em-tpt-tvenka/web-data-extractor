from __future__ import annotations

def _product_id(model: dict) -> str | None:
    """The raw engine model's own product identifier, across all six
    platforms' differing shapes. Alibaba nests it under product_details
    (its own raw model structure); every other platform keeps it flat as
    product_id, with Flipkart falling back to item_id for some card shapes."""
    nested = (model.get("product_details") or {}).get("product_id")
    return nested or model.get("product_id") or model.get("item_id")

def dedupe_products(models: list[dict]) -> list[dict]:
    seen: set[str] = set()
    unique: list[dict] = []
    for model in models:
        pid = _product_id(model)
        if pid and pid in seen:
            continue
        if pid:
            seen.add(pid)
        unique.append(model)
    return unique
