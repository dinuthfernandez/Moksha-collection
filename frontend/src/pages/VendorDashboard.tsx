import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { BarChart3, ClipboardList, LogOut, Package, Plus, Store } from 'lucide-react'
import { getVendorDashboard, imageData, recordVendorStockSale, sendProductRequest, vendorLogout, vendorToken, type StoreCategory, type VendorDashboardData } from '../api/vendors'
import VisitsChart from '../components/vendor/VisitsChart'
import './Vendor.css'

type Variant = { key: string; color: string; size: string; quantity: number; sku: string; image: File | null }
const newVariant = (): Variant => ({ key: crypto.randomUUID(), color: '', size: '', quantity: 0, sku: '', image: null })

export default function VendorDashboard() {
  const navigate = useNavigate()
  const [data, setData] = useState<VendorDashboardData | null>(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [saleQuantities, setSaleQuantities] = useState<Record<string, string>>({})
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [material, setMaterial] = useState('')
  const [category, setCategory] = useState<StoreCategory | ''>('')
  const [cost, setCost] = useState('')
  const [price, setPrice] = useState('')
  const [variants, setVariants] = useState<Variant[]>([newVariant()])
  const load = useCallback(async () => {
    try {
      const next = await getVendorDashboard()
      setData(next)
      setCategory((current) => current || next.vendor.categories[0] || '')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not load dashboard') }
  }, [])
  useEffect(() => { if (vendorToken()) void load() }, [load])
  if (!vendorToken()) return <Navigate to="/vendor/login" replace />
  const logout = () => { vendorLogout(); navigate('/vendor/login', { replace: true }) }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(''); setMessage('')
    if (variants.some((variant) => !variant.image)) { setError('Select one image for every variant.'); return }
    if (variants.reduce((total, variant) => total + (variant.image?.size ?? 0), 0) > 25 * 1024 * 1024) { setError('Variant photos must total no more than 25 MB.'); return }
    setBusy(true)
    const form = event.currentTarget
    try {
      const requestVariants = await Promise.all(variants.map(async ({ key: _key, image, ...variant }) => {
        if (!image) throw new Error('Select one image for every variant.')
        return { ...variant, image: await imageData(image) }
      }))
      await sendProductRequest({ name, description, material, category, cost_price: cost, selling_price: price, variants: requestVariants })
      setName(''); setDescription(''); setMaterial(''); setCost(''); setPrice(''); setVariants([newVariant()])
      form.reset()
      setMessage('Product request submitted for review.')
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not submit request') }
    finally { setBusy(false) }
  }
  async function recordSale(productId: string) {
    setError(''); setMessage('')
    const quantity = Number(saleQuantities[productId])
    if (!Number.isInteger(quantity) || quantity < 1) { setError('Enter a whole number greater than zero.'); return }
    const key = `moksha-vendor-stock-sale:${productId}`
    setBusy(true)
    try {
      const saved = sessionStorage.getItem(key)
      const pending: { id: string; quantity: number } = saved ? JSON.parse(saved) : { id: crypto.randomUUID(), quantity }
      if (pending.quantity !== quantity) throw new Error('Retry the previous quantity first; its result is not yet confirmed.')
      if (!saved) sessionStorage.setItem(key, JSON.stringify(pending))
      const result = await recordVendorStockSale(productId, quantity, pending.id)
      sessionStorage.removeItem(key)
      setSaleQuantities((current) => ({ ...current, [productId]: '' }))
      setMessage(result.status === 'completed'
        ? 'Stock updated in Zoho Creator.'
        : 'Stock update queued. Please wait for synchronization before making another change.')
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not update stock') }
    finally { setBusy(false) }
  }
  const updateVariant = (index: number, patch: Partial<Variant>) => setVariants((current) => current.map((item, i) => i === index ? { ...item, ...patch } : item))
  return <div className="vendor-shell">
    <header className="vendor-topbar"><Link to="/" className="vendor-brand">MOKSHA <span>PARTNERS</span></Link><button className="vendor-logout" onClick={logout}><LogOut size={17} /> Sign out</button></header>
    <main className="vendor-main">
      {error && <p className="vendor-error" role="alert">{error}</p>}{message && <p className="vendor-success" role="status">{message}</p>}
      {!data ? <section className="vendor-card">{error ? <><p>Dashboard unavailable.</p><button className="vendor-button" onClick={() => void load()}>Try again</button></> : 'Loading your workspace…'}</section> : <>
        <div className="vendor-welcome"><div><span className="vendor-eyebrow">Your partner workspace</span><h1>Hello, {data.vendor.store_name}</h1><p>Everything happening with your store.</p></div><img src={data.vendor.logo_url} alt={`${data.vendor.store_name} logo`} /></div>
        <div className="vendor-stat-grid">
          <a href="#vendor-orders" className="vendor-stat"><ClipboardList /><span>Order items</span><strong>{data.orders.length}</strong></a>
          <a href="#vendor-products" className="vendor-stat"><Package /><span>Live products</span><strong>{data.products.length}</strong></a>
          <a href="#vendor-requests" className="vendor-stat"><Plus /><span>Product requests</span><strong>{data.requests.length}</strong></a>
          <a href="#vendor-visits" className="vendor-stat"><BarChart3 /><span>Store visits</span><strong>{data.visits.total.toLocaleString()}</strong></a>
        </div>
        <div id="vendor-visits"><VisitsChart stats={data.visits} /></div>
        <div className="vendor-layout">
          <section className="vendor-card" id="vendor-orders"><div className="vendor-section-head"><h2>Orders</h2><ClipboardList size={20} /></div>
            <p className="vendor-muted">Only items belonging to your store appear here. Order integration will be connected in a later stage.</p>
            {data.orders.length ? <div className="vendor-list">{data.orders.map((item) => <article key={item.id}><strong>{item.product_name}</strong><span>Order {item.order_id} · Qty {item.quantity} · {item.orders?.status ?? 'Status unavailable'}</span></article>)}</div> : <p className="vendor-empty">No vendor orders yet.</p>}
          </section>
          <section className="vendor-card" id="vendor-products"><div className="vendor-section-head"><h2>Live products</h2><Store size={20} /></div>
            <p className="vendor-muted">Approved products will appear here after the stock and website integration stages.</p>
            {data.products.length ? <div className="vendor-list">{data.products.map((item) => <article key={item.id}>
              <strong>{item.name}</strong><span>{Number(item.price).toFixed(3)} BHD · {item.stock_quantity} available</span>
              <form className="vendor-form" onSubmit={(event) => { event.preventDefault(); void recordSale(item.id) }}>
                <label>Sold outside website<input type="number" min="1" step="1" value={saleQuantities[item.id] ?? ''} onChange={(event) => setSaleQuantities((current) => ({ ...current, [item.id]: event.target.value }))} required /></label>
                <button className="vendor-button" disabled={busy}>Reduce stock</button>
              </form>
            </article>)}</div> : <p className="vendor-empty">No live products yet.</p>}
          </section>
        </div>
        <section className="vendor-card" id="vendor-requests"><div className="vendor-section-head"><div><span className="vendor-eyebrow">Grow your collection</span><h2>Request a product</h2></div></div>
          <p className="vendor-muted">Moksha staff will review your request. It will not be published automatically.</p>
          <form className="vendor-form" onSubmit={(event) => void submit(event)}>
            <div className="vendor-form-grid">
              <label>Product name<input required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} /></label>
              <label>Category<select required value={category} onChange={(e) => setCategory(e.target.value as StoreCategory)}>{data.vendor.categories.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
              <label>Material<input required maxLength={200} value={material} onChange={(e) => setMaterial(e.target.value)} /></label>
              <label>Cost price (BHD)<input required type="number" min="0" max="9999999.999" step="0.001" value={cost} onChange={(e) => setCost(e.target.value)} /></label>
              <label>Selling price (BHD)<input required type="number" min="0" max="9999999.999" step="0.001" value={price} onChange={(e) => setPrice(e.target.value)} /></label>
            </div>
            <label>Description<textarea required maxLength={5000} value={description} onChange={(e) => setDescription(e.target.value)} /></label>
            <fieldset><legend>Variants and stock</legend><p className="vendor-muted">Add a row for each colour and size. Each variant needs one photo; all photos together can be up to 25 MB. Leave colour or size blank if not applicable.</p>
              {variants.map((variant, index) => <div className="vendor-variant" key={variant.key}>
                <label>Colour<input maxLength={100} value={variant.color} onChange={(e) => updateVariant(index, { color: e.target.value })} /></label>
                <label>Size<input maxLength={100} value={variant.size} onChange={(e) => updateVariant(index, { size: e.target.value })} /></label>
                <label>Quantity<input required type="number" min="0" max="1000000" step="1" value={variant.quantity} onChange={(e) => updateVariant(index, { quantity: Number(e.target.value) })} /></label>
                <label>SKU (optional)<input maxLength={100} value={variant.sku} onChange={(e) => updateVariant(index, { sku: e.target.value })} /></label>
                <label>Variant photo<input required type="file" accept="image/jpeg,image/png,image/webp" onChange={(e) => updateVariant(index, { image: e.target.files?.[0] ?? null })} /><small>One image, up to 5 MB.</small></label>
                {variants.length > 1 && <button type="button" className="vendor-text-button" onClick={() => setVariants((current) => current.filter((_, i) => i !== index))}>Remove</button>}
              </div>)}
              <button type="button" className="vendor-text-button" onClick={() => setVariants((current) => [...current, newVariant()])} disabled={variants.length >= 100}>+ Add variant</button>
            </fieldset>
            <button className="vendor-button" disabled={busy}>{busy ? 'Submitting…' : 'Send request'}</button>
          </form>
        </section>
        <section className="vendor-card"><h2>Request history</h2>{data.requests.length ? <div className="vendor-list">{data.requests.map((request) => <article key={request.id}><strong>{request.name}</strong><span>{request.status.replace('_', ' ')} · {new Date(request.created_at).toLocaleDateString()}</span>{request.status === 'rejected' && <p className="vendor-reason">Reason: {request.rejection_reason}</p>}</article>)}</div> : <p className="vendor-empty">No product requests yet.</p>}</section>
      </>}
    </main>
  </div>
}
