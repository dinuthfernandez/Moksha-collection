from typing import Literal, Optional

from fastapi import APIRouter, HTTPException

from ..database import get_supabase
from ..schemas import CategoryOut
from ..services.cache import cached
from ..services.product_visibility import filter_storefront_products

router = APIRouter(prefix="/categories", tags=["categories"])
_LEGACY_CATEGORY_SLUGS = {"pattupavada": "pavada-blouse"}
_ALL_SLUG_BY_TYPE = {"saree": "all-sarees", "clothing": "all-clothing"}


@router.get("", response_model=list[CategoryOut])
def list_categories(type: Optional[Literal["clothing", "accessories", "saree"]] = None):
    """Subcategories under one or all of the top-level sections."""
    supabase = get_supabase()
    def load():
        query = supabase.table("categories").select("*").eq("is_active", True)
        if type:
            query = query.eq("type", type)
        rows = query.order("display_order").execute().data or []
        if type:
            live = _slugs_with_products(supabase, type)
            if live:
                live |= {_ALL_SLUG_BY_TYPE[type]} if type in _ALL_SLUG_BY_TYPE else set()
            rows = [row for row in rows if row["slug"] in live]
        return rows

    return cached(f"categories:{type}", 300, load)


def _slugs_with_products(supabase, category_type: str) -> set[str]:
    """Find subcategories containing at least one active storefront product."""
    slugs: set[str] = set()
    offset = 0
    while True:
        query = (
            supabase.table("products")
            .select("subcategory_slug")
            .eq("is_active", True)
            .eq("category_slug", category_type)
        )
        batch = (
            filter_storefront_products(query)
            .range(offset, offset + 999)
            .execute()
            .data
            or []
        )
        slugs.update(row["subcategory_slug"] for row in batch if row.get("subcategory_slug"))
        if len(batch) < 1000:
            return slugs
        offset += 1000


@router.get("/{slug}", response_model=CategoryOut)
def get_category(slug: str):
    slug = _LEGACY_CATEGORY_SLUGS.get(slug, slug)

    def load():
        result = get_supabase().table("categories").select("*").eq("slug", slug).limit(1).execute()
        if not result.data:
            raise HTTPException(status_code=404, detail="Category not found")
        return result.data[0]

    return cached(f"category:{slug}", 300, load)
