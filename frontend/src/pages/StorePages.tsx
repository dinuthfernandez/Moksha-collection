import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Star } from 'lucide-react'
import { getStore, getStores, recordStoreVisit, type StoreProduct, type Store, type StoreCategory } from '../api/vendors'
import './Vendor.css'

const collections: Record<StoreCategory, { title: string; house: string; path: string; logo: string }> = {
  clothing: { title: 'Clothing', house: 'Aira', path: '/collections/aira', logo: '/assets/logo/aira-black.png' },
  accessories: { title: 'Accessories', house: 'Azhaku', path: '/collections/azhaku', logo: '/assets/logo/azhaku-black.png' },
  saree: { title: 'Sarees', house: 'Pallu & Pleats', path: '/collections/pallu-and-pleats', logo: '/assets/logo/saree.png' },
}

export function StoreChooser({ category }: { category: StoreCategory }) {
  const [stores, setStores] = useState<Store[] | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    getStores().then((items) => { if (active) setStores(items) }).catch((reason: unknown) => { if (active) setError(reason instanceof Error ? reason.message : 'Could not load stores') })
    return () => { active = false }
  }, [])
  const info = collections[category]
  return <div className="vendor-store-page container">
    <div className="vendor-page-heading"><span className="vendor-eyebrow">Explore the marketplace</span><h1>{info.title} stores</h1><p>Discover collections from Moksha and our partners.</p></div>
    <div className="vendor-store-grid"><Link className="vendor-store-card" to={info.path}><div className="vendor-store-logo"><img src={info.logo} alt="" /></div><h2>{info.house}</h2><p>By Moksha Collections</p><strong>Explore store →</strong></Link>
      {stores?.filter((store) => store.categories.includes(category)).map((store) => <Link className="vendor-store-card" to={`/stores/${store.id}`} key={store.id}><div className="vendor-store-logo"><img src={store.logo_url} alt="" /></div><h2>{store.store_name}</h2><p>{store.description}</p><strong>Explore store →</strong></Link>)}
    </div>
    {!stores && !error && <p>Loading stores…</p>}{error && <p className="vendor-error" role="alert">Could not load vendor stores: {error}</p>}
  </div>
}

function visitSession() {
  const key = 'moksha-store-visit-session'
  const now = Date.now()
  let stored: { id: string; last: number } | null = null
  try { stored = JSON.parse(sessionStorage.getItem(key) || 'null') }
  catch (error) { console.error('Could not read store visit session', error) }
  const id = stored && now - stored.last < 30 * 60 * 1000 ? stored.id : crypto.randomUUID()
  sessionStorage.setItem(key, JSON.stringify({ id, last: now }))
  return id
}

export function StorePage() {
  const { id } = useParams()
  const collectionRef = useRef<HTMLElement>(null)
  const [data, setData] = useState<{ store: Store; products: StoreProduct[] } | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!id) return
    let active = true
    setData(null); setError('')
    getStore(id).then((result) => {
      if (!active) return
      setData(result)
      void recordStoreVisit(id, visitSession()).catch((reason: unknown) => console.error('Could not record store visit', reason))
    }).catch((reason: unknown) => { if (active) setError(reason instanceof Error ? reason.message : 'Could not load store') })
    return () => { active = false }
  }, [id])
  return <div className="vendor-public-page">
    {error ? <div className="vendor-store-page container"><p className="vendor-error" role="alert">{error}</p></div>
      : !data ? <div className="vendor-store-page container"><p>Loading store…</p></div>
      : <>
        <section className="vendor-public-hero" aria-labelledby="vendor-store-title">
          <div className="vendor-public-hero-inner">
            <span className="vendor-eyebrow">Moksha partner</span>
            <div className="vendor-public-hero-logo"><img src={data.store.logo_url} alt="" /></div>
            <h1 id="vendor-store-title">{data.store.store_name}</h1>
            <p>{data.store.description}</p>
            <button type="button" className="btn btn-primary" onClick={() => collectionRef.current?.scrollIntoView({ block: 'start' })}>Shop now</button>
          </div>
        </section>
        <section className="vendor-store-page container vendor-public-collection" ref={collectionRef} aria-labelledby="vendor-collection-title">
          <h2 id="vendor-collection-title">Shop the collection</h2>
          {data.products.length ? <div className="vendor-store-grid">{data.products.map((product) => <Link to={`/product/${product.slug}`} className="vendor-store-card" key={product.id}>{product.image_url && <img className="vendor-public-product" src={product.image_url} alt="" />}<h3>{product.name}</h3><p>{Number(product.price).toFixed(3)} BHD</p><div className="vendor-product-rating">{!product.review_summary ? <span>Reviews unavailable</span> : product.review_summary.total ? <><Star size={16} fill="currentColor" aria-hidden="true" /><span>{product.review_summary.average_rating.toFixed(1)} out of 5 ({product.review_summary.total} {product.review_summary.total === 1 ? 'review' : 'reviews'})</span></> : <span>No reviews yet</span>}</div></Link>)}</div> : <p className="vendor-empty">This store has no live products yet.</p>}
        </section>
      </>}
  </div>
}
