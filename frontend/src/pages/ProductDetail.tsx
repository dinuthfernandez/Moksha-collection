import { ProductDetailSkeleton } from '../components/ui/BrandLoader'
import { useEffect, useRef, useState } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import { useSeo } from '../utils/seo'
import { CalendarDays, ExternalLink, Heart, MapPin, ShoppingBag, Star, Truck } from 'lucide-react'
import { getProductById, getProductBySlug, peekProductBySlug } from '../api/categories'
import { getAddresses } from '../api/addresses'
import { useCart } from '../context/CartContext'
import { useWishlist } from '../context/WishlistContext'
import { useAuth } from '../context/AuthContext'
import { getPublicSettings } from '../api/settings'
import { getAddressTier } from '../data/addressTiers'
import ProductReviews from '../components/ui/ProductReviews'
import PriceTag from '../components/ui/PriceTag'
import ProductQuantitySelector from '../components/ui/ProductQuantitySelector'
import ProductGallery from '../components/ui/ProductGallery'
import { TERMS_AND_CONDITIONS_SECTIONS } from '../data/policies'
import type { Address, DeliveryRate, Product, ProductVariant } from '../types'
import { formatSize } from '../utils/variant'
import './ProductDetail.css'

// Smallest-to-largest display order for the size picker; anything not listed
// here (e.g. kids age-range sizes) is sorted after the known adult sizes.
const SIZE_ORDER = ['XS', 'S', 'M', 'L', 'XL', 'XXL', '2XL', 'XXXL', '3XL', '4XL', '5XL']

const COLOR_SWATCHES: Record<string, string> = {
  mustard: '#d4a017', maroon: '#800020', navy: '#001f3f', 'navy blue': '#001f3f',
  beige: '#d8c3a5', cream: '#fffdd0', offwhite: '#f5f5ef', 'off white': '#f5f5ef',
  gold: '#d4af37', silver: '#c0c0c0', rose: '#e8a0a9', peach: '#ffcbad',
  wine: '#722f37', olive: '#808000', teal: '#008080', lavender: '#b57edc',
  'royal blue': '#4169e1', 'sky blue': '#87ceeb', 'baby pink': '#f4c2c2',
  'bottle green': '#006a4e', burgundy: '#800020', mauve: '#b784a7', rust: '#b7410e',
}

function colorKey(color?: string | null) {
  return color?.trim().toLocaleLowerCase() ?? ''
}

function colorSwatch(color: string) {
  const key = colorKey(color)
  if (Object.prototype.hasOwnProperty.call(COLOR_SWATCHES, key)) return COLOR_SWATCHES[key]
  const candidate = key.replace(/[\s-]+/g, '')
  if (/^(#[\da-f]{3,4}|#[\da-f]{6}|#[\da-f]{8}|[a-z]+)$/i.test(candidate) &&
      typeof CSS !== 'undefined' && CSS.supports('color', candidate) && !['inherit', 'initial', 'unset', 'revert', 'transparent', 'currentcolor'].includes(candidate)) return candidate
  return null
}

function sizeRank(size?: string | null) {
  const index = SIZE_ORDER.indexOf((size ?? '').toUpperCase())
  return index === -1 ? SIZE_ORDER.length : index
}

function kidsRank(kidsSize?: string | null) {
  const age = Number.parseInt(kidsSize ?? '', 10)
  return Number.isNaN(age) ? 99 : age
}

function formatDeliveryDate(daysFromNow: number) {
  const date = new Date()
  date.setHours(12, 0, 0, 0)
  const safeDays = Number.isFinite(daysFromNow) ? Math.max(0, Math.floor(daysFromNow)) : 1
  date.setDate(date.getDate() + safeDays)
  return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' }).format(date)
}

function getDeliveryDateRange(rate: DeliveryRate) {
  const daysFrom = rate.delivery_days_from
  const daysTo = rate.delivery_days_to
  if (
    !Number.isInteger(daysFrom) ||
    !Number.isInteger(daysTo) ||
    daysFrom < 0 ||
    daysTo < daysFrom ||
    daysTo > 90
  ) {
    return null
  }

  return {
    from: formatDeliveryDate(daysFrom),
    to: formatDeliveryDate(daysTo),
  }
}

export default function ProductDetail() {
  const { slug, id } = useParams<{ slug?: string; id?: string }>()
  const navigate = useNavigate()
  const [product, setProduct] = useState<Product | null>(null)
  const [loading, setLoading] = useState(true)
  const [notFound, setNotFound] = useState(false)
  const [added, setAdded] = useState(false)
  const [quantity, setQuantity] = useState(1)
  const [selection, setSelection] = useState<{ route: string; color: string | null; variantId: string | null } | null>(null)
  const [showFixedActions, setShowFixedActions] = useState(false)
  const inlineActionsRef = useRef<HTMLDivElement>(null)
  const [returnWindowDays, setReturnWindowDays] = useState(7)
  const [defaultAddress, setDefaultAddress] = useState<Address | null>(null)
  const [addressLoading, setAddressLoading] = useState(false)
  const [deliveryRates, setDeliveryRates] = useState<DeliveryRate[]>([])
  const [reviewSummary, setReviewSummary] = useState<{ average_rating: number; total: number }>({ average_rating: 0, total: 0 })

  useSeo(
    product ? `${product.name} - Buy Online in Bahrain | Moksha Collections` : undefined,
    product
      ? `Buy ${product.name} online in Bahrain from Moksha Collections, Manama. ${(product.description ?? '').slice(0, 110)}`.trim()
      : undefined,
  )

  const { addItem, reservationError, reservationBusy } = useCart()
  const { isSaved, toggle } = useWishlist()
  const { isAuthenticated, isLoading: authLoading } = useAuth()

  useEffect(() => {
    if (!slug && !id) return
    let mounted = true
    const cachedProduct = slug ? peekProductBySlug(slug) : undefined
    if (cachedProduct) {
      setProduct(cachedProduct)
      setLoading(false)
      setNotFound(false)
    } else {
      // Keep showing the previous variant while the next one loads (no blank flash).
      setLoading((current) => current && !product)
      setNotFound(false)
    }
    let request: Promise<Product>
    if (id) request = getProductById(id)
    else if (slug) request = getProductBySlug(slug)
    else return
    request
      .then((data) => mounted && setProduct(data))
      .catch(() => mounted && setNotFound(true))
      .finally(() => mounted && setLoading(false))
    return () => {
      mounted = false
    }
  }, [slug, id])

  useEffect(() => {
    const siblings = product?.variants ?? []
    siblings.forEach((variant) => {
      if (variant.slug !== product?.slug) void getProductBySlug(variant.slug).catch(() => undefined)
    })
  }, [product?.id])

  useEffect(() => {
    setQuantity(1)
  }, [product?.id])

  useEffect(() => {
    let mounted = true
    getPublicSettings()
      .then((settings) => {
        if (!mounted) return
        setReturnWindowDays(settings.return_window_days)
        setDeliveryRates(settings.delivery_rates)
      })
      .catch(() => {
        // The public API's configured default is seven days.
      })
    return () => {
      mounted = false
    }
  }, [])

  useEffect(() => {
    if (authLoading) return
    if (!isAuthenticated) {
      setDefaultAddress(null)
      setAddressLoading(false)
      return
    }

    let mounted = true
    setAddressLoading(true)
    getAddresses()
      .then((addresses) => {
        if (mounted) setDefaultAddress(addresses.find((address) => address.is_default) ?? null)
      })
      .catch(() => mounted && setDefaultAddress(null))
      .finally(() => mounted && setAddressLoading(false))
    return () => {
      mounted = false
    }
  }, [isAuthenticated, authLoading])

  useEffect(() => {
    if (!product) return
    const updateDockVisibility = () => {
      const actions = inlineActionsRef.current
      if (!actions) return
      const headerBottom = document.querySelector('.site-header')?.getBoundingClientRect().bottom ?? 0
      setShowFixedActions(actions.getBoundingClientRect().bottom <= headerBottom)
    }

    updateDockVisibility()
    window.addEventListener('scroll', updateDockVisibility, { passive: true })
    window.addEventListener('resize', updateDockVisibility)
    return () => {
      window.removeEventListener('scroll', updateDockVisibility)
      window.removeEventListener('resize', updateDockVisibility)
    }
  }, [product?.id])

  if (loading) return <ProductDetailSkeleton />

  if (notFound || !product) {
    return (
      <div className="container product-detail-page">
        <p className="product-detail-not-found">This product could not be found.</p>
        <Link to="/clothing" className="btn btn-outline">
          Back to Shop
        </Link>
      </div>
    )
  }

  const dimensions = [product.length, product.width, product.height].every((v) => v !== null && v !== undefined && v !== 0)
    ? `${product.length} x ${product.width} x ${product.height} ${product.dimension_unit ?? ''}`.trim()
    : null

  const weight = product.weight ? `${product.weight} ${product.weight_unit ?? ''}`.trim() : null
  const saved = isSaved(product.id)
  const showSizeChart = product.category_slug !== 'accessories' && product.category_slug !== 'saree'
  const deliveryRate = defaultAddress
    ? deliveryRates.find((rate) => rate.delivery_type === getAddressTier(defaultAddress.country_code))
    : undefined
  const deliveryDates = deliveryRate ? getDeliveryDateRange(deliveryRate) : null
  const defaultAddressLines = defaultAddress
    ? [
        defaultAddress.full_name,
        defaultAddress.building_name,
        defaultAddress.apartment_number,
        defaultAddress.address_line1,
        defaultAddress.address_line2,
        defaultAddress.block_number ? `Block ${defaultAddress.block_number}` : null,
        defaultAddress.road_number ? `Road ${defaultAddress.road_number}` : null,
        defaultAddress.district,
        defaultAddress.city,
        defaultAddress.state_region,
        defaultAddress.country_name,
        defaultAddress.postal_code,
      ].filter((line): line is string => Boolean(line?.trim()))
    : []

  const variants = product.variants ?? []
  const hasVariants = variants.length > 1
  const sortedVariants = hasVariants
    ? variants
        .slice()
        .sort((a, b) => (a.color ?? '').localeCompare(b.color ?? '') ||         sizeRank(a.size) - sizeRank(b.size) || kidsRank(a.kids_size) - kidsRank(b.kids_size))
            : [{ id: product.id, slug: product.slug, name: product.name, size: product.size, kids_size: product.kids_size, color: product.color, price: product.price, stock_quantity: product.stock_quantity, is_primary_variant: true } as ProductVariant]
  const availableVariants = sortedVariants.filter((variant) => variant.stock_quantity > 0)
  const hasColors = sortedVariants.some((variant) => Boolean(colorKey(variant.color)))
  const hasSizes = sortedVariants.some((variant) => Boolean(formatSize(variant)))
  const requiresSelection = hasVariants || hasColors || hasSizes
  const routeKey = slug ?? id ?? ''
  const currentSelection = selection?.route === routeKey ? selection : null
  const colors = new Map<string, ProductVariant>()
  for (const variant of availableVariants) {
    const key = colorKey(variant.color)
    if (!colors.has(key)) colors.set(key, variant)
  }
  const visibleVariants = availableVariants.filter((variant) =>
    !hasColors || (currentSelection?.color != null && colorKey(variant.color) === currentSelection.color),
  )
  const routeMatches = slug ? product.slug === slug : !id || product.id === id
  const selectionReady = routeMatches && (!requiresSelection || currentSelection?.variantId === product.id)
  const inStock = selectionReady && product.stock_quantity > 0
  const maxQuantity = inStock ? product.stock_quantity : 0
  const priceOptions = hasColors && currentSelection?.color != null ? visibleVariants : availableVariants
  const optionLabels = visibleVariants.map((variant) => formatSize(variant) || (hasSizes ? 'Standard' : variant.name))
  const labelCounts = new Map<string, number>()
  for (const label of optionLabels) labelCounts.set(label, (labelCounts.get(label) ?? 0) + 1)

  const selectVariant = (variant: ProductVariant, color: string | null) => {
    setQuantity(1)
    setAdded(false)
    setSelection({ route: variant.slug === product.slug ? routeKey : variant.slug, color, variantId: variant.id })
    if (variant.slug !== product.slug) navigate(`/product/${variant.slug}`, { replace: true })
  }

  const selectColor = (color: string) => {
    const matching = availableVariants.filter((variant) => colorKey(variant.color) === color)
    if (matching.length === 1 && !formatSize(matching[0])) {
      selectVariant(matching[0], color)
      return
    }
    setQuantity(1)
    setAdded(false)
    setSelection({ route: routeKey, color, variantId: null })
  }

  const handleAddToCart = async () => {
    if (!inStock || reservationBusy) return
    const reserved = await addItem({
      id: product.id,
      name: product.name,
      image_url: product.image_url ?? undefined,
      price: product.price,
      quantity,
      size: formatSize(product) ?? undefined,
      color: product.color ?? undefined,
    })
    if (!reserved) return
    setAdded(true)
    setTimeout(() => setAdded(false), 2000)
  }

  const handleWishlistToggle = () => {
    if (!isAuthenticated) return
    toggle({
      product_id: product.id,
      product_name: product.name,
      product_slug: product.slug,
      image_url: product.image_url,
      price: product.price,
      currency: 'BHD',
    })
  }

  return (
    <div className="container product-detail-page">
      <div className="product-detail-layout">
        <ProductGallery key={product.id} product={product} />

        <div className="product-detail-info">
          {product.category_slug && <span className="eyebrow">{product.category_slug === 'accessories' ? 'Accessories' : product.category_slug === 'saree' ? 'Saree' : 'Clothing'}</span>}
          <h1 className="product-detail-title">{product.name}</h1>
          <div className="product-detail-rating" aria-label={`${reviewSummary.average_rating.toFixed(1)} out of 5 stars from ${reviewSummary.total} reviews`}>
            <span aria-hidden="true" className="product-detail-rating-stars">
              {[1, 2, 3, 4, 5].map((value) => (
                <Star key={value} size={16} fill={value <= Math.round(reviewSummary.average_rating) ? 'currentColor' : 'none'} />
              ))}
            </span>
            <strong>{reviewSummary.average_rating.toFixed(1)}</strong>
            <span>{reviewSummary.total} {reviewSummary.total === 1 ? 'review' : 'reviews'}</span>
          </div>
          <p className="product-detail-price">{!selectionReady && priceOptions.length
            ? <>From <PriceTag price={Math.min(...priceOptions.map((variant) => Number(variant.price)))} /></>
            : <PriceTag price={product.price} originalPrice={product.original_price} />}</p>
          <p className={`product-detail-stock ${inStock ? 'in-stock' : availableVariants.length && !selectionReady ? '' : 'out-of-stock'}`}>
            {inStock ? `In Stock (${product.stock_quantity} available)` : availableVariants.length && !selectionReady ? 'Select an available option' : 'Out of Stock'}
          </p>

          {requiresSelection && (
            <div className="product-detail-variants">
              {hasColors && (
                <div className="product-detail-variant-group" role="group" aria-label="Available colors">
                  <span className="product-detail-variant-label">Color: <strong>{currentSelection?.color != null ? colors.get(currentSelection.color)?.color?.trim() || 'Not specified' : 'Choose a color'}</strong></span>
                  <div className="product-detail-variant-options">
                    {[...colors.entries()].map(([key, variant]) => {
                      const color = variant.color?.trim() || 'Not specified'
                      const swatch = colorSwatch(color)
                      return <button key={key} type="button" disabled={!routeMatches || reservationBusy} className={`product-detail-color-option ${currentSelection?.color === key ? 'is-selected' : ''}`} aria-pressed={currentSelection?.color === key} onClick={() => selectColor(key)}>
                        <span className="product-detail-color-swatch" style={swatch ? { backgroundColor: swatch } : undefined} aria-hidden="true">
                          {!swatch && (variant.image_url ? <img src={variant.image_url} alt="" /> : '?')}
                        </span>
                        <span>{color}</span>
                      </button>
                    })}
                  </div>
                </div>
              )}
              {(!hasColors || currentSelection?.color != null) && visibleVariants.length > 0 &&
                (hasSizes || !hasColors || visibleVariants.length > 1) && (
                <div className="product-detail-variant-group" role="group" aria-label={hasSizes ? 'Available sizes' : 'Available options'}>
                  <span className="product-detail-variant-label">{hasSizes ? 'Size' : 'Option'}: <strong>{selectionReady ? formatSize(product) || (hasSizes ? 'Standard' : product.name) : 'Choose an option'}</strong></span>
                  <div className="product-detail-variant-options">
                    {visibleVariants.map((variant, index) => {
                      const baseLabel = optionLabels[index]
                      const label = (labelCounts.get(baseLabel) ?? 0) > 1
                        ? `${baseLabel} (${variant.zoho_sku || variant.product_code || `Option ${index + 1}`})`
                        : baseLabel
                      return <button key={variant.id} type="button" disabled={!routeMatches || reservationBusy} className={`product-detail-variant-chip ${currentSelection?.variantId === variant.id ? 'is-selected' : ''}`} aria-pressed={currentSelection?.variantId === variant.id} onClick={() => selectVariant(variant, currentSelection?.color ?? null)} title={`${variant.stock_quantity} available`}>{label}</button>
                    })}
                  </div>
                </div>
              )}
            </div>
          )}

          {product.description && (
            <div className="product-detail-section">
              <h2>Description</h2>
              <p>{product.description}</p>
            </div>
          )}

          {(product.brand || dimensions || weight) && (
            <div className="product-detail-section">
              <h2>Product Details</h2>
              <dl className="product-detail-specs">
                {product.brand && (
                  <>
                    <dt>Brand</dt>
                    <dd>{product.brand}</dd>
                  </>
                )}
                {dimensions && (
                  <>
                    <dt>Dimensions (L x W x H)</dt>
                    <dd>{dimensions}</dd>
                  </>
                )}
                {weight && (
                  <>
                    <dt>Weight</dt>
                    <dd>{weight}</dd>
                  </>
                )}
              </dl>
            </div>
          )}

          <div
            ref={inlineActionsRef}
            className={`product-detail-inline-actions ${showFixedActions ? 'is-replaced' : ''} ${showSizeChart ? '' : 'without-size-chart'}`}
            role="group"
            aria-label="Product actions"
            aria-hidden={showFixedActions}
          >
              {selectionReady ? <ProductQuantitySelector quantity={quantity} max={maxQuantity} onChange={setQuantity} /> : <p className="product-detail-selection-hint">Choose an available option first.</p>}
              <button className="btn btn-primary product-detail-add-btn" onClick={handleAddToCart} disabled={!inStock || reservationBusy} tabIndex={showFixedActions ? -1 : 0}>
                <ShoppingBag size={18} />
                {added ? 'Added to Cart' : 'Add to Cart'}
              </button>
              {reservationError && <p className="auth-form-error" role="alert">{reservationError}</p>}
              <button
                className={`btn btn-outline product-detail-wishlist-btn ${saved ? 'is-saved' : ''}`}
                onClick={handleWishlistToggle}
                disabled={!isAuthenticated}
                title={!isAuthenticated ? 'Sign in to save items' : undefined}
                tabIndex={showFixedActions ? -1 : 0}
              >
                <Heart size={18} fill={saved ? 'currentColor' : 'none'} />
                {saved ? 'Saved to Wishlist' : 'Add to Wishlist'}
              </button>
              {showSizeChart && <a className="btn btn-outline product-detail-size-chart" href="/size-charts" target="_blank" rel="noopener noreferrer">
                Size charts <ExternalLink size={16} aria-hidden="true" />
              </a>}
          </div>
          <section className="product-delivery-info" aria-label="Delivery information">
            {isAuthenticated && defaultAddress && (
              <div className="product-default-address">
                <MapPin size={18} aria-hidden="true" />
                <div>
                  <h2>Delivering to {defaultAddress.label || 'your default address'}</h2>
                  <p>{defaultAddressLines.join(', ')}</p>
                </div>
              </div>
            )}

            <div className="product-delivery-estimate">
              <Truck size={19} aria-hidden="true" />
              <div>
                <h2>Estimated delivery</h2>
                {authLoading || addressLoading ? (
                  <p>Checking your delivery location…</p>
                ) : !isAuthenticated ? (
                  <p><Link to="/login">Sign in and add your location</Link> to see your delivery estimate.</p>
                ) : !defaultAddress ? (
                  <p><Link to="/addresses">Add a default delivery address</Link> to see your delivery estimate.</p>
                ) : deliveryDates ? (
                  <p className="product-delivery-date-range">
                    <CalendarDays size={15} aria-hidden="true" />
                    {deliveryDates.from} – {deliveryDates.to}
                  </p>
                ) : (
                  <p>Delivery estimates are currently unavailable for this location. Please contact us for an estimate.</p>
                )}
              </div>
            </div>
          </section>
        </div>
      </div>
      <ProductReviews productId={product.id} onSummaryChange={setReviewSummary} />
      <section className="product-return-policy" aria-labelledby="product-return-policy-title">
        <p className="product-return-window">
          Eligible returns can be requested within <strong>{returnWindowDays} days</strong> of receiving your order.
        </p>
        <details className="product-return-policy-disclosure">
          <summary id="product-return-policy-title">Return, Exchange &amp; Refund Policy</summary>
          <div className="product-return-policy-content">
            <p className="product-return-policy-intro">
              At Moksha Collections, every piece is checked by hand before it reaches you. If something isn't right,
              we'll make it right.
            </p>
            <div className="product-terms-content product-return-policy-sections">
              <details className="product-terms-section">
                <summary>When We Accept a Return</summary>
                <p>
                We accept returns where an item arrives faulty, damaged, incorrect, or not as described. In line with
                Bahrain's Consumer Protection Law, you may request a return for any of these reasons within {returnWindowDays} days of
                receiving your order.
                </p>
              </details>
              <details className="product-terms-section">
                <summary>Change Of Mind</summary>
                <p>
                We do not offer refunds for change of mind, sizing, or preference. Instead, we're happy to arrange an
                exchange for another piece, or issue a credit note toward a future order, subject to the condition
                below. For change-of-mind exchanges, return delivery is arranged at the customer's cost.
                </p>
              </details>
              <details className="product-terms-section">
                <summary>How To Reach Us</summary>
                <p>
                Message our concierge on WhatsApp at{' '}
                <a href="https://wa.me/97335521619" target="_blank" rel="noreferrer">+973 3552 1619</a>{' '}
                within 48 hours of delivery, with a short photo or video of the issue. This helps us resolve things
                quickly — usually the same day.
                </p>
              </details>
              <details className="product-terms-section">
                <summary>Your Remedy</summary>
                <p>
                For an eligible return — a faulty, damaged, incorrect, or misdescribed item — you may choose an
                exchange, a replacement of the same item where available, or a credit note. Should you prefer a refund
                of the amount paid, this is honoured in line with Bahrain's Consumer Protection Law and returned to your
                original account, typically within 7 business days.
                </p>
              </details>
              <details className="product-terms-section">
                <summary>Exchanges</summary>
                <p>
                Where you exchange for an item of higher value, the difference is settled before dispatch; where the new
                item is of lower value, the balance is issued as a credit note. Exchanges are subject to availability.
                </p>
              </details>
              <details className="product-terms-section">
                <summary>Credit Notes</summary>
                <p>
                Credit notes are issued for the full value of the returned item and do not expire. They can be applied
                to any future order and used across more than one purchase until the balance is spent.
                </p>
              </details>
              <details className="product-terms-section">
                <summary>Condition</summary>
                <p>Items should be returned unworn, unwashed, and with tags attached and original packaging intact.</p>
              </details>
              <details className="product-terms-section">
                <summary>Return Delivery</summary>
                <p>
                Where the fault is ours — a damaged, incorrect, or misdescribed item — we cover the cost of return
                delivery. For change-of-mind returns and exchanges, return delivery is at the customer's cost.
                </p>
              </details>
              <details className="product-terms-section">
                <summary>A Note On Hygiene</summary>
                <p>For hygiene reasons, pierced earrings cannot be returned or exchanged unless they arrive faulty.</p>
              </details>
            </div>
            <p className="product-return-policy-closing">Questions before you buy? Our concierge is always a message away.</p>
          </div>
        </details>
        <details className="product-return-policy-disclosure product-terms-disclosure">
          <summary id="product-terms-title">Terms &amp; Conditions</summary>
          <div className="product-terms-content">
            {TERMS_AND_CONDITIONS_SECTIONS.map((section) => (
              <details className="product-terms-section" key={section.title}>
                <summary>{section.title}</summary>
                <p>{section.body}</p>
              </details>
            ))}
          </div>
        </details>
      </section>
      <div
        className={`product-detail-action-dock ${showFixedActions ? 'is-available' : ''}`}
        role="group"
        aria-label="Product actions"
        aria-hidden={!showFixedActions}
      >
        {selectionReady ? <ProductQuantitySelector quantity={quantity} max={maxQuantity} onChange={setQuantity} /> : <p className="product-detail-selection-hint">Choose an available option first.</p>}
        <button className="btn btn-primary product-detail-add-btn" onClick={handleAddToCart} disabled={!inStock || reservationBusy} tabIndex={showFixedActions ? 0 : -1}>
          <ShoppingBag size={18} />
          {added ? 'Added to Cart' : 'Add to Cart'}
        </button>
        <button
          className={`btn btn-outline product-detail-wishlist-btn ${saved ? 'is-saved' : ''}`}
          onClick={handleWishlistToggle}
          disabled={!isAuthenticated}
          title={!isAuthenticated ? 'Sign in to save items' : undefined}
          tabIndex={showFixedActions ? 0 : -1}
        >
          <Heart size={18} fill={saved ? 'currentColor' : 'none'} />
          {saved ? 'Saved to Wishlist' : 'Add to Wishlist'}
        </button>
      </div>
    </div>
  )
}
