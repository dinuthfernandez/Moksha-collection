def vendor_review_products(db, vendor_id: str, request_id: str | None = None) -> list[dict]:
    products = []
    offset = 0
    while True:
        query = db.table("products").select("id,creator_request_id").eq("vendor_id", vendor_id)
        if request_id is not None:
            query = query.eq("creator_request_id", request_id)
        rows = query.order("id").range(offset, offset + 999).execute().data or []
        products.extend(rows)
        if len(rows) < 1000:
            return products
        offset += len(rows)


def review_summaries(db, groups: dict[str, list[str]]) -> dict[str, dict]:
    product_groups = {product_id: key for key, ids in groups.items() for product_id in ids}
    summaries = {key: {"total": 0, "rating_sum": 0} for key in groups}
    product_ids = list(product_groups)
    for start in range(0, len(product_ids), 100):
        batch = product_ids[start:start + 100]
        offset = 0
        while True:
            rows = (
                db.table("product_reviews")
                .select("product_id,rating")
                .in_("product_id", batch)
                .order("id")
                .range(offset, offset + 999)
                .execute().data or []
            )
            for row in rows:
                summary = summaries[product_groups[row["product_id"]]]
                summary["total"] += 1
                summary["rating_sum"] += row["rating"]
            if len(rows) < 1000:
                break
            offset += len(rows)
    return {
        key: {
            "total": summary["total"],
            "average_rating": float((Decimal(summary["rating_sum"]) / summary["total"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if summary["total"] else 0,
        }
        for key, summary in summaries.items()
    }
from decimal import Decimal, ROUND_HALF_UP


