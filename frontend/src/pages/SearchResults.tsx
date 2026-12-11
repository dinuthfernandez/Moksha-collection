import { useEffect, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Search, SlidersHorizontal } from 'lucide-react'
import { getStoreSearchPreview, searchProducts } from '../api/categories'
import { getStores } from '../api/vendors'
import type { CategoryType, Product } from '../types'
import SearchBox from '../components/ui/SearchBox'
import PriceTag from '../components/ui/PriceTag'
import './SearchResults.css'

const PAGE_SIZE = 24

interface SearchStore {
  key: string
  name: string
  href?: string
  logo?: string | null
  category?: CategoryType
  vendorId?: string
  products: Product[]
}

const HOUSES: Record<CategoryType, Omit<SearchStore, 'products'>> = {
  clothing: { key: 'house:clothing', name: 'Aira', href: '/collections/aira', logo: '/assets/logo/aira-black.png', category: 'clothing' },
  accessories: { key: 'house:accessories', name: 'Azhaku', href: '/collections/azhaku', logo: '/assets/logo/azhaku-black.png', category: 'accessories' },
  saree: { key: 'house:saree', name: 'Pallu & Pleats', href: '/collections/pallu-and-pleats', logo: '/assets/logo/saree.png', category: 'saree' },
}

function readPrice(value: string | null) {
  if (value === null || value.trim() === '') return undefined
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : undefined
}

export default function SearchResults() {
  const [searchParams, setSearchParams] = useSearchParams()
  const query = (searchParams.get('q') ?? '').trim()
  const page = Math.max(1, Number.parseInt(searchParams.get('page') ?? '1', 10) || 1)
  const minParam = searchParams.get('min_price')
  const maxParam = searchParams.get('max_price')
  const [minimum, setMinimum] = useState(minParam ?? '')
  const [maximum, setMaximum] = useState(maxParam ?? '')
  const [stores, setStores] = useState<SearchStore[]>([])
  const [total, setTotal] = useState(0)
  const [totalPages, setTotalPages] = useState(1)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [filterError, setFilterError] = useState('')

  useEffect(() => {
    setMinimum(minParam ?? '')
    setMaximum(maxParam ?? '')
  }, [minParam, maxParam])

  useEffect(() => {
    if (!query) {
      setStores([])
      setTotal(0)
      setTotalPages(1)
      setLoading(false)
      setError('')
      return
    }

    let active = true
    setLoading(true)
    setError('')
    const minPrice = readPrice(minParam)
    const maxPrice = readPrice(maxParam)
    Promise.all([searchProducts(query, page, PAGE_SIZE, minPrice, maxPrice), getStores()])
      .then(async ([result, vendors]) => {
        if (result.items.some((product) => product.vendor_id === undefined)) {
          throw new Error('Search results are missing store information')
        }
        const vendorStores: SearchStore[] = vendors.map((vendor) => ({
          key: `vendor:${vendor.id}`, name: vendor.store_name, href: `/stores/${vendor.id}`,
          logo: vendor.logo_url, vendorId: vendor.id, products: [],
        }))
        const allStores: SearchStore[] = [
          ...Object.values(HOUSES).map((house) => ({ ...house, products: [] })),
          ...vendorStores,
        ]
        const byKey = new Map(allStores.map((store) => [store.key, store]))
        const groups = new Map<string, SearchStore>()
        const addProduct = (store: SearchStore, product: Product) => {
          if (!store.products.some((existing) => existing.id === product.id)) store.products.push(product)
          groups.set(store.key, store)
        }
        for (const product of result.items) {
          const key = product.vendor_id
            ? `vendor:${product.vendor_id}`
            : Object.values(HOUSES).find((house) => house.category === product.category_slug)?.key ?? 'house:other'
          let store = byKey.get(key)
          if (!store) {
            store = product.vendor_id
              ? { key, name: 'Partner store unavailable', products: [] }
              : { key, name: 'Moksha Collections', href: '/', products: [] }
            byKey.set(key, store)
          }
          addProduct(store, product)
        }
        if (page === 1) {
          const terms = query.toLocaleLowerCase().split(/\s+/)
          const matchingStores = allStores.filter((store) =>
            terms.every((term) => store.name.toLocaleLowerCase().includes(term)),
          )
          const previews = await Promise.all(matchingStores.map((store) =>
            getStoreSearchPreview({ vendorId: store.vendorId, category: store.category }, minPrice, maxPrice),
          ))
          matchingStores.forEach((store, index) => {
            if (previews[index].items.some((product) => store.vendorId
              ? product.vendor_id !== store.vendorId
              : product.vendor_id !== null || product.category_slug !== store.category)) {
              throw new Error('Store preview contains products from another store')
            }
            groups.set(store.key, store)
            previews[index].items.forEach((product) => addProduct(store, product))
          })
        }
        if (!active) return
        setStores([...groups.values()])
        setTotal(result.total)
        setTotalPages(result.total_pages)
      })
      .catch(() => {
        if (!active) return
        setStores([])
        setTotal(0)
        setTotalPages(1)
        setError('Search is temporarily unavailable. Please try again.')
      })
      .finally(() => active && setLoading(false))

    return () => {
      active = false
    }
  }, [query, page, minParam, maxParam])

  const applyFilters = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const min = readPrice(minimum || null)
    const max = readPrice(maximum || null)
    if (minimum && min === undefined || maximum && max === undefined) {
      setFilterError('Enter a valid price of 0 or more.')
      return
    }
    if (min !== undefined && max !== undefined && min > max) {
      setFilterError('Minimum price must not exceed maximum price.')
      return
    }

    const next = new URLSearchParams({ q: query })
    if (min !== undefined) next.set('min_price', String(min))
    if (max !== undefined) next.set('max_price', String(max))
    setFilterError('')
    setSearchParams(next, { replace: true })
  }

  const clearFilters = () => {
    setMinimum('')
    setMaximum('')
    setFilterError('')
    setSearchParams(query ? { q: query } : {}, { replace: true })
  }

  const goToPage = (nextPage: number) => {
    if (nextPage < 1 || nextPage > totalPages || nextPage === page) return
    const next = new URLSearchParams(searchParams)
    next.set('page', String(nextPage))
    setSearchParams(next, { replace: true })
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  return (
    <section className="search-results-page container">
      <div className="search-results-heading">
        <span className="eyebrow">Moksha Collections</span>
        <h1>Search results</h1>
        {query ? (
          <p>Showing matches for <strong>“{query}”</strong>{!loading && !error && ` · ${total} matching ${total === 1 ? 'product' : 'products'}`}</p>
        ) : (
          <p>Search by store, product name, colour, category or product code.</p>
        )}
        <SearchBox initialValue={query} />
      </div>

      <div className="search-results-layout">
        <aside className="search-filter-panel" aria-label="Filter results">
          <div className="search-filter-heading">
            <SlidersHorizontal size={18} aria-hidden="true" />
            <h2>Price range</h2>
          </div>
          <form onSubmit={applyFilters}>
            <label>
              Minimum (BHD)
              <input type="number" min="0" step="0.1" inputMode="decimal" value={minimum} onChange={(event) => setMinimum(event.target.value)} placeholder="0.000" />
            </label>
            <label>
              Maximum (BHD)
              <input type="number" min="0" step="0.1" inputMode="decimal" value={maximum} onChange={(event) => setMaximum(event.target.value)} placeholder="No limit" />
            </label>
            {filterError && <p className="search-filter-error" role="alert">{filterError}</p>}
            <button type="submit" className="btn btn-primary search-filter-apply">Apply filters</button>
            <button type="button" className="search-filter-clear" onClick={clearFilters}>Clear price range</button>
          </form>
        </aside>

        <div className="search-results-content" aria-live="polite">
          {!query ? (
            <div className="search-empty-state">
              <Search size={26} aria-hidden="true" />
              <h2>What are you looking for?</h2>
              <p>Type above to see suggestions, or pick a recent search.</p>
            </div>
          ) : loading ? (
            <p className="search-status">Searching the collection…</p>
          ) : error ? (
            <p className="search-status search-status-error" role="alert">{error}</p>
          ) : stores.length === 0 ? (
            <div className="search-empty-state">
              <Search size={26} aria-hidden="true" />
              <h2>No matching stores or products</h2>
              <p>Try a different name or code, or widen the price range.</p>
            </div>
          ) : (
            <>
              <div className="search-store-list">
                {stores.map((store) => (
                  <section key={store.key} className="search-store-row" aria-label={`${store.name} search results`}>
                    {store.href ? (
                      <Link className="search-store-link" to={store.href}>
                        <span className="search-store-logo">{store.logo ? <img src={store.logo} alt="" loading="lazy" /> : <span className="mc-mark">mc</span>}</span>
                        <strong>{store.name}</strong>
                        <span>Visit store →</span>
                      </Link>
                    ) : (
                      <div className="search-store-link">
                        <span className="search-store-logo"><span className="mc-mark">mc</span></span>
                        <strong>{store.name}</strong>
                      </div>
                    )}
                    {store.products.length ? (
                      <div className="search-store-products" aria-label={`Products from ${store.name}`}>
                        {store.products.map((product) => (
                          <Link key={product.id} to={`/product/${product.slug}`} className="search-product-card">
                            <div className="search-product-image-wrap">
                              {product.image_url ? <img src={product.image_url} alt="" loading="lazy" decoding="async" /> : <span className="mc-mark">mc</span>}
                            </div>
                            <div className="search-product-body">
                              <h3>{product.name}</h3>
                              <p className="search-product-price"><PriceTag price={product.price} originalPrice={product.original_price} /></p>
                            </div>
                          </Link>
                        ))}
                      </div>
                    ) : <p className="search-store-empty">No products available for these filters.</p>}
                  </section>
                ))}
              </div>
              {totalPages > 1 && (
                <nav className="search-pagination" aria-label="Search result pages">
                  <button type="button" className="btn btn-outline" disabled={page <= 1} onClick={() => goToPage(page - 1)}>Previous</button>
                  <span>Page {page} of {totalPages}</span>
                  <button type="button" className="btn btn-outline" disabled={page >= totalPages} onClick={() => goToPage(page + 1)}>Next</button>
                </nav>
              )}
            </>
          )}
        </div>
      </div>
    </section>
  )
}
