from __future__ import annotations

def _product_id(model: dict) -> str | None:
    """The raw engine model's own identifier, across all nine platforms'
    differing shapes. Alibaba nests it under product_details (its own raw
    model structure); every other e-commerce platform keeps it flat as
    product_id, with Flipkart falling back to item_id for some card shapes.
    Instagram/Twitter/YouTube have no product_id/item_id at all (their raw
    models are posts/videos, not products) -- without their own id fields
    here, every social model's _product_id() was None, so dedupe_products
    was a silent no-op for all three (every model always "unique")."""
    nested = (model.get("product_details") or {}).get("product_id")
    return (
        nested or model.get("product_id") or model.get("item_id")
        or model.get("post_id") or model.get("video_id")
    )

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
