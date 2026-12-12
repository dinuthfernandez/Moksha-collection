"""Re-map existing Zoho products onto the canonical category/subcategory/sub-subcategory names.

Dry run by default; pass --apply to write. Uses the same normalization as the Zoho sync, so a later
sync produces identical values.
"""
import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import get_supabase  # noqa: E402
from app.services import zoho_inventory as zi  # noqa: E402

FIELDS = ("category_slug", "subcategory_name", "subcategory_slug", "sub_subcategory_name", "sub_subcategory_slug")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    supabase = get_supabase()

    rows, start = [], 0
    while True:
        batch = supabase.table("products").select(",".join(FIELDS)).is_("vendor_id", "null").range(start, start + 999).execute().data or []
        rows += batch
        if len(batch) < 1000:
            break
        start += 1000

    combos = Counter(tuple(row.get(f) for f in FIELDS) for row in rows)
    seen: dict[tuple[str, str], str] = {}
    changes = 0
    for old, count in combos.items():
        item = {
            "category_slug": old[0],
            "cf_product_sub_category": old[1],
            "cf_product_sub_sub_category": old[3],
        }
        fields = zi._category_fields(item, seen)
        new = tuple(fields[f] for f in FIELDS)
        if new == old:
            continue
        changes += count
        print(f"{count:5d}  {old[:2]}/{old[3]} -> {new[:2]}/{new[3]}")
        if args.apply:
            query = supabase.table("products").update({f: fields[f] for f in FIELDS}).is_("vendor_id", "null")
            for field, value in zip(FIELDS, old):
                query = query.is_(field, "null") if value is None else query.eq(field, value)
            query.execute()

    print(f"{changes} products {'updated' if args.apply else 'would change'}")
    if args.apply:
        zi._sync_subcategories_to_categories(supabase, seen)
        print("categories table synced")


if __name__ == "__main__":
    main()
