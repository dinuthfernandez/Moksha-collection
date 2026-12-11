from datetime import date, datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator


class CategoryOut(BaseModel):
    id: str
    name: str
    slug: str
    type: Literal["clothing", "accessories", "saree"]
    parent_id: Optional[str] = None
    image_url: Optional[str] = None
    display_order: int = 0
    is_active: bool = True


class SizeChartOut(BaseModel):
    id: str
    name: str
    slug: str
    icon_url: str
    chart_image_urls: list[str]
    display_order: int = 0


class AnnouncementOut(BaseModel):
    id: str
    message: str
    display_order: int = 0
    is_active: bool = True


class ProductOut(BaseModel):
    id: str
    vendor_id: Optional[str] = None
    product_code: Optional[str] = None
    zoho_item_id: Optional[str] = None
    category_slug: Optional[str] = None
    subcategory_name: Optional[str] = None
    subcategory_slug: Optional[str] = None
    sub_subcategory_name: Optional[str] = None
    sub_subcategory_slug: Optional[str] = None
    website_serial: Optional[str] = None
    zoho_group_id: Optional[str] = None
    zoho_group_name: Optional[str] = None
    color: Optional[str] = None
    size: Optional[str] = None
    kids_size: Optional[str] = None
    is_primary_variant: bool = True
    name: str
    slug: str
    description: Optional[str] = None
    price: float = 0
    compare_at_price: Optional[float] = None
    original_price: Optional[float] = None
    discount_price: Optional[float] = None
    discount_starts_at: Optional[str] = None
    discount_ends_at: Optional[str] = None
    is_active: bool = True
    is_new_arrival: bool = False
    is_on_sale: bool = False
    is_under_5bhd: bool = False
    is_clearance: bool = False
    stock_quantity: int = 0
    image_url: Optional[str] = None
    zoho_sku: Optional[str] = None
    brand: Optional[str] = None
    length: Optional[float] = None
    width: Optional[float] = None
    height: Optional[float] = None
    weight: Optional[float] = None
    dimension_unit: Optional[str] = None
    weight_unit: Optional[str] = None
    last_synced_at: Optional[str] = None
    created_at: Optional[str] = None
    variants: list["ProductVariantOut"] = Field(default_factory=list)


class ProductVariantOut(BaseModel):
    """A sibling product sharing the same Zoho group name (same design, different
    color/size) — used by the storefront's variant switcher on the product page."""

    id: str
    slug: str
    name: str
    color: Optional[str] = None
    size: Optional[str] = None
    kids_size: Optional[str] = None
    image_url: Optional[str] = None
    price: float = 0
    stock_quantity: int = 0
    is_primary_variant: bool = True
    product_code: Optional[str] = None
    zoho_sku: Optional[str] = None


ProductOut.model_rebuild()


class ProductStockAdjustIn(BaseModel):
    product_id: str
    quantity: int = Field(default=1, ge=1)


class ProductListOut(BaseModel):
    items: list[ProductOut]
    total: int
    page: int
    page_size: int
    total_pages: int


class ProductReviewIn(BaseModel):
    order_item_id: str = Field(min_length=1, max_length=160)
    rating: int = Field(ge=1, le=5)
    comment: Optional[str] = Field(default=None, max_length=1200)


class ProductReviewOut(BaseModel):
    id: str
    product_id: str
    reviewer_name: str
    rating: int
    comment: Optional[str] = None
    created_at: str


class ProductReviewListOut(BaseModel):
    items: list[ProductReviewOut]
    total: int
    average_rating: float


class OrderItemIn(BaseModel):
    product_id: str
    quantity: int = Field(default=1, ge=1)


class CartReservationIn(BaseModel):
    cart_id: UUID
    quantity: int = Field(ge=0)


class OrderIn(BaseModel):
    reservation_token: UUID
    customer_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=4, max_length=20)
    email: Optional[str] = Field(default=None, max_length=200)
    address: Optional[str] = Field(default=None, max_length=500)
    city: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=1000)
    delivery_type: Literal["bahrain", "gcc", "international"] = "bahrain"
    items: list[OrderItemIn] = Field(min_length=1)


class OrderOut(BaseModel):
    id: str
    total_amount: float
    subtotal_amount: float = 0
    delivery_charge: float = 0
    discount_amount: float = 0
    coupon_id: Optional[str] = None
    coupon_name: Optional[str] = None
    coupon_percentage: Optional[float] = None
    delivery_type: Optional[str] = None
    status: str
    zoho_invoice_id: Optional[str] = None
    zoho_invoice_number: Optional[str] = None
    created_at: Optional[str] = None


class OrderItemOut(BaseModel):
    id: str
    product_id: Optional[str] = None
    product_name: Optional[str] = None
    product_image_url: Optional[str] = None
    size: Optional[str] = None
    color: Optional[str] = None
    product_code: Optional[str] = None
    quantity: int
    price: float
    return_status: str = "none"
    return_requested_at: Optional[str] = None
    return_completed_at: Optional[str] = None


class OrderDetailOut(BaseModel):
    id: str
    customer_name: str
    phone: str
    email: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    notes: Optional[str] = None
    subtotal_amount: float = 0
    delivery_charge: float = 0
    discount_amount: float = 0
    coupon_id: Optional[str] = None
    coupon_name: Optional[str] = None
    coupon_percentage: Optional[float] = None
    delivery_type: Optional[str] = None
    total_amount: float
    status: str
    return_status: str = "none"
    return_requested_at: Optional[str] = None
    return_completed_at: Optional[str] = None
    cancel_reason: Optional[str] = None
    cancelled_by: Optional[Literal["customer", "admin", "rider"]] = None
    delivery_attempt_at: Optional[str] = None
    delivery_attempt_note: Optional[str] = None
    expected_delivery_date: Optional[date] = None
    zoho_invoice_id: Optional[str] = None
    zoho_invoice_number: Optional[str] = None
    created_at: Optional[str] = None
    items: list[OrderItemOut] = []


class OrderStatusUpdateIn(BaseModel):
    status: Literal["accepted", "shipped", "delivered", "cancelled"]
    cancel_reason: Optional[str] = Field(default=None, max_length=500)


class CustomerOrderCancelIn(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


class RiderLinkOut(BaseModel):
    token: str


class RiderOrderOut(BaseModel):
    id: str
    customer_name: str
    phone: str
    address: Optional[str] = None
    city: Optional[str] = None
    status: Literal["shipped", "delivered", "cancelled"]
    cancel_reason: Optional[str] = None
    delivery_attempt_at: Optional[str] = None
    delivery_attempt_note: Optional[str] = None
    expected_delivery_date: Optional[date] = None


class RiderOrderUpdateIn(BaseModel):
    action: Literal["delivered", "attempt_failed", "cancelled"]
    expected_delivery_date: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=500)


class ReturnRiderItemOut(BaseModel):
    id: str
    product_name: Optional[str] = None
    product_image_url: Optional[str] = None
    size: Optional[str] = None
    color: Optional[str] = None
    product_code: Optional[str] = None
    quantity: int
    return_status: str


class ReturnRiderOut(BaseModel):
    id: str
    customer_name: str
    phone: str
    address: Optional[str] = None
    city: Optional[str] = None
    pending_count: int
    items: list[ReturnRiderItemOut] = []


class ReturnRiderCompleteIn(BaseModel):
    item_ids: Optional[list[str]] = Field(default=None, max_length=100)


class ReturnOrderOut(OrderDetailOut):
    """Order detail enriched with the underlying account's contact info, for the admin Return Orders page."""

    customer_first_name: Optional[str] = None
    customer_last_name: Optional[str] = None
    customer_account_email: Optional[str] = None
    customer_account_phone_country_code: Optional[str] = None
    customer_account_phone: Optional[str] = None


class ContactIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    phone: Optional[str] = Field(default=None, max_length=40)
    subject: Optional[str] = Field(default=None, max_length=160)
    message: str = Field(min_length=1, max_length=4000)


class ContactOut(BaseModel):
    id: str


# ---------------------------------------------------------------------------
# Auth / customers
# ---------------------------------------------------------------------------
class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    phone_country_code: str = Field(min_length=1, max_length=6)
    phone: str = Field(min_length=4, max_length=20)
    country_code: str = Field(min_length=2, max_length=2)
    country_name: str = Field(min_length=1, max_length=80)

    @field_validator("country_code")
    @classmethod
    def uppercase_country_code(cls, v: str) -> str:
        return v.upper()


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class CustomerOut(BaseModel):
    id: str
    email: str
    first_name: str
    last_name: str
    phone_country_code: str
    phone: str
    country_code: Optional[str] = None
    country_name: Optional[str] = None
    created_at: str


class TokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    customer: CustomerOut


class CustomerUpdateIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    phone_country_code: str = Field(min_length=1, max_length=6)
    phone: str = Field(min_length=4, max_length=20)


class ForgotPasswordIn(BaseModel):
    email: EmailStr


class ForgotPasswordOut(BaseModel):
    message: str


class ResetPasswordIn(BaseModel):
    email: EmailStr
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    new_password: str = Field(min_length=8, max_length=128)


# ---------------------------------------------------------------------------
# Customer wishlist
# ---------------------------------------------------------------------------
class WishlistItemIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=160)
    product_name: str = Field(min_length=1, max_length=200)
    product_slug: Optional[str] = Field(default=None, max_length=160)
    image_url: Optional[str] = Field(default=None, max_length=1000)
    price: Optional[float] = Field(default=None, ge=0)
    currency: str = Field(default="BHD", min_length=3, max_length=3)


class WishlistItemOut(WishlistItemIn):
    size: Optional[str] = None
    color: Optional[str] = None
    stock_quantity: Optional[int] = None
    id: str
    customer_id: str
    created_at: str


# ---------------------------------------------------------------------------
# Delivery addresses (international-ready)
# ---------------------------------------------------------------------------
class AddressIn(BaseModel):
    label: str = Field(default="Home", max_length=40)
    full_name: str = Field(min_length=1, max_length=120)
    phone_country_code: str = Field(min_length=1, max_length=6)
    phone: str = Field(min_length=4, max_length=20)
    country_code: str = Field(min_length=2, max_length=2)
    country_name: str = Field(min_length=1, max_length=80)
    address_line1: Optional[str] = Field(default=None, max_length=200)
    address_line2: Optional[str] = Field(default=None, max_length=200)
    city: Optional[str] = Field(default=None, max_length=100)
    state_region: Optional[str] = Field(default=None, max_length=100)
    postal_code: Optional[str] = Field(default=None, max_length=20)
    block_number: Optional[str] = Field(default=None, max_length=20)
    road_number: Optional[str] = Field(default=None, max_length=40)
    building_name: Optional[str] = Field(default=None, max_length=100)
    apartment_number: Optional[str] = Field(default=None, max_length=40)
    district: Optional[str] = Field(default=None, max_length=100)
    tax_id: Optional[str] = Field(default=None, max_length=40)
    delivery_notes: Optional[str] = Field(default=None, max_length=500)
    is_default: bool = False

    @field_validator("country_code")
    @classmethod
    def uppercase_country_code(cls, v: str) -> str:
        return v.upper()


class AddressOut(AddressIn):
    id: str
    customer_id: str
    created_at: str


# ---------------------------------------------------------------------------
# Admin panel
# ---------------------------------------------------------------------------
class AdminLoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class AdminTokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class DeliveryRateOut(BaseModel):
    delivery_type: Literal["bahrain", "gcc", "international"]
    rate_bhd: float
    description: Optional[str] = None
    delivery_days_from: int = 1
    delivery_days_to: int = 3
    free_delivery_over_bhd: Optional[float] = None


class DeliveryRateIn(BaseModel):
    rate_bhd: float = Field(ge=0)
    description: Optional[str] = Field(default=None, max_length=500)
    delivery_days_from: int = Field(default=1, ge=0, le=90)
    delivery_days_to: int = Field(default=3, ge=0, le=90)
    free_delivery_over_bhd: Optional[float] = Field(default=None, ge=0)

    @field_validator("delivery_days_to")
    @classmethod
    def delivery_end_after_start(cls, value: int, info):
        start = info.data.get("delivery_days_from", 1)
        if value < start:
            raise ValueError("Delivery end day must be greater than or equal to start day")
        return value


class CouponIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    percentage: float = Field(gt=0, le=100)
    is_active: bool = True
    valid_from: datetime
    valid_to: datetime
    minimum_cart_amount: float = Field(ge=0)

    @field_validator("valid_to")
    @classmethod
    def valid_to_after_valid_from(cls, value: datetime, info):
        valid_from = info.data.get("valid_from")
        if valid_from and value <= valid_from:
            raise ValueError("Valid to must be later than valid from")
        return value


class CouponOut(CouponIn):
    id: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PublicCouponOut(BaseModel):
    id: str
    name: str
    percentage: float
    is_active: bool = True
    valid_from: datetime
    valid_to: datetime
    minimum_cart_amount: float


class PublicSettingsOut(BaseModel):
    iban_number: Optional[str] = None
    whatsapp_number: Optional[str] = None
    return_window_days: int = 7
    delivery_rates: list[DeliveryRateOut] = []


class AdminSettingsIn(BaseModel):
    iban_number: Optional[str] = Field(default=None, max_length=80)
    whatsapp_number: Optional[str] = Field(default=None, max_length=20)
    return_window_days: int = Field(default=7, ge=1, le=90)


class AdminSettingsOut(AdminSettingsIn):
    updated_at: Optional[str] = None


class DashboardStatsOut(BaseModel):
    total_customers: int
    total_orders: int
    total_returns: int
    profit_estimate: float


class AnalyticsVisitIn(BaseModel):
    visit_id: UUID
    source: Literal["facebook", "instagram", "youtube", "whatsapp", "tiktok", "linkedin", "email", "google", "direct", "other"]


class AnalyticsClearIn(BaseModel):
    confirmation: str = Field(min_length=1, max_length=40)


class ZohoOfflineSaleLineIn(BaseModel):
    item_id: str = Field(min_length=1, max_length=120)
    name: Optional[str] = Field(default=None, max_length=300)
    sku: Optional[str] = Field(default=None, max_length=120)
    # Zoho's webhook placeholders substitute everything as strings, sometimes
    # decimal-formatted (e.g. "2", "2.0", "2.00") — coerce before strict validation.
    quantity_sold: int = Field(gt=0, le=100000)

    @field_validator("item_id", mode="before")
    @classmethod
    def _coerce_item_id(cls, value):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        if isinstance(value, (int, float)):
            return str(value)
        return value

    @field_validator("quantity_sold", mode="before")
    @classmethod
    def _coerce_quantity_sold(cls, value):
        if isinstance(value, str):
            value = value.strip()
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            return value


class ZohoOfflineSaleIn(BaseModel):
    # Matches the JSON body configured on the "Notify Website Stock Out" Zoho webhook.
    source: Optional[str] = Field(default=None, max_length=120)
    invoice_id: str = Field(min_length=1, max_length=160)
    invoice_number: Optional[str] = Field(default=None, max_length=160)
    line_items: list[ZohoOfflineSaleLineIn] = Field(min_length=1, max_length=100)

    @field_validator("invoice_id", mode="before")
    @classmethod
    def _coerce_invoice_id(cls, value):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        if isinstance(value, (int, float)):
            return str(value)
        return value


class AdminCustomerOut(BaseModel):
    id: str
    email: str
    first_name: str
    last_name: str
    phone_country_code: str
    phone: str
    country_name: Optional[str] = None
    is_active: bool = True
    is_banned: bool = False
    created_at: str


class AdminCustomerDetailOut(AdminCustomerOut):
    addresses: list[AddressOut] = []
    orders: list[OrderDetailOut] = []


class CampaignIn(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    sender: Literal["info", "sales"] = "sales"
    cta_label: str | None = Field(default=None, max_length=60)
    cta_url: str | None = Field(default=None, max_length=500)


class CampaignTestIn(CampaignIn):
    to_email: str = "fdodinuth@gmail.com"


class CampaignOut(BaseModel):
    id: str
    subject: str
    body: str
    recipient_count: int
    created_at: str
