import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { createAdminVendor, deleteAdminVendor, getAdminVendors, imageData, setAdminVendorVisibility, type AdminVendor, type StoreCategory } from '../../api/vendors'
import VisitsChart from '../../components/vendor/VisitsChart'
import '../Vendor.css'
import './AdminVendorRequests.css'

const categories: StoreCategory[] = ['clothing', 'accessories', 'saree']

export default function AdminVendors() {
  const [vendors, setVendors] = useState<AdminVendor[]>([])
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [selected, setSelected] = useState<StoreCategory[]>([])
  const [logo, setLogo] = useState<File | null>(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [storeBusy, setStoreBusy] = useState<string | null>(null)
  const deletingStores = useRef(new Set<string>())

  async function load() {
    try {
      const updated = await getAdminVendors()
      const remainingIds = new Set(updated.map((vendor) => vendor.id))
      if ([...deletingStores.current].some((id) => !remainingIds.has(id))) {
        setMessage('Store deleted. Orders and invoices were kept.')
      }
      deletingStores.current = new Set(updated.filter((vendor) => vendor.is_deleting).map((vendor) => vendor.id))
      setVendors(updated)
    }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not load vendors') }
    finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [])
  useEffect(() => {
    if (!vendors.some((vendor) => vendor.is_deleting)) return
    const timer = window.setInterval(() => { void load() }, 15000)
    return () => window.clearInterval(timer)
  }, [vendors])

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(''); setMessage('')
    if (!logo || !selected.length) { setError('Choose a logo and at least one store category.'); return }
    setBusy(true)
    const form = event.currentTarget
    try {
      await createAdminVendor({ username, password, store_name: name, description, categories: selected, logo: await imageData(logo) })
      setUsername(''); setPassword(''); setName(''); setDescription(''); setSelected([]); setLogo(null); form.reset()
      setMessage('Vendor account created. Share the username and password securely.')
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not create vendor') }
    finally { setBusy(false) }
  }

  async function visibility(vendor: AdminVendor) {
    setError(''); setMessage(''); setStoreBusy(vendor.id)
    try {
      await setAdminVendorVisibility(vendor.id, !vendor.is_visible)
      setMessage(vendor.is_visible ? 'Store hidden from customers.' : 'Store visible to customers.')
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not change store visibility') }
    finally { setStoreBusy(null) }
  }

  async function remove(vendor: AdminVendor) {
    if (!window.confirm(`Permanently delete ${vendor.store_name} and its Creator stock records? Customer orders and invoices will be kept. This cannot be undone.`)) return
    setError(''); setMessage(''); setStoreBusy(vendor.id)
    try {
      const result = await deleteAdminVendor(vendor.id)
      setMessage(result.status === 'deleted'
        ? 'Store deleted. Orders and invoices were kept.'
        : 'Deletion is in progress. The store is hidden and will be removed after a safety wait of at least two minutes. This page updates automatically.')
      await load()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not delete the store') }
    finally { setStoreBusy(null) }
  }

  return <div className="vendor-admin">
    <header className="vendor-page-heading"><span className="vendor-eyebrow">Moksha partners</span><h1>Vendors</h1><p>Create store accounts and review their traffic.</p><Link className="vendor-button vendor-request-link" to="/mokshacollectionadminpanel/vendors/requests">Review product requests →</Link></header>
    {error && <p className="vendor-error" role="alert">{error}</p>}
    {message && <p className="vendor-success" role="status">{message}</p>}
    <section className="vendor-card"><h2>Create a vendor</h2>
      <form className="vendor-form" onSubmit={(event) => void create(event)}>
        <div className="vendor-form-grid">
          <label>Store name<input required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label>Username<input required minLength={3} maxLength={40} pattern="[A-Za-z0-9._-]+" autoComplete="off" value={username} onChange={(e) => setUsername(e.target.value)} /></label>
          <label>Password<input required type="password" minLength={12} maxLength={72} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} /><small>At least 12 characters. Share securely.</small></label>
          <label>Store logo<input required type="file" accept="image/jpeg,image/png,image/webp" onChange={(e) => setLogo(e.target.files?.[0] ?? null)} /><small>JPEG, PNG or WebP; up to 5 MB.</small></label>
        </div>
        <label>Store description<textarea required maxLength={2000} value={description} onChange={(e) => setDescription(e.target.value)} /></label>
        <fieldset><legend>Store categories</legend><div className="vendor-checkboxes">{categories.map((category) => <label key={category}><input type="checkbox" checked={selected.includes(category)} onChange={(e) => setSelected(e.target.checked ? [...selected, category] : selected.filter((item) => item !== category))} /> {category}</label>)}</div></fieldset>
        <button className="vendor-button" disabled={busy}>{busy ? 'Creating…' : 'Create vendor account'}</button>
      </form>
    </section>
    <section><h2>Vendor stores</h2>{loading ? <p>Loading vendors…</p> : vendors.length === 0 ? <p>No vendors created yet.</p> : vendors.map((vendor) => <article className="vendor-admin-store" key={vendor.id}><div className="vendor-store-title"><img src={vendor.logo_url} alt="" /><div><h3>{vendor.store_name}</h3><p>{vendor.username} · {vendor.categories.join(', ')} · {vendor.is_deleting ? 'Deletion in progress' : vendor.is_visible ? 'Visible' : 'Hidden'}</p></div></div>{!vendor.management_available && <p className="vendor-error">Store controls require database migration 039.</p>}{vendor.deletion_error && <p className="vendor-error">Deletion needs attention. It will retry automatically; contact an administrator if it continues to fail.</p>}<div className="vendor-store-actions"><button type="button" className="vendor-button" disabled={storeBusy !== null || vendor.is_deleting || !vendor.management_available} onClick={() => void visibility(vendor)}>{vendor.is_visible ? 'Hide store' : 'Show store'}</button><button type="button" className="vendor-button vendor-delete-button" disabled={storeBusy !== null || !vendor.management_available} onClick={() => void remove(vendor)}>{storeBusy === vendor.id ? 'Please wait…' : vendor.is_deleting ? 'Retry deletion' : 'Delete store'}</button></div><VisitsChart stats={vendor.visits} /></article>)}</section>
  </div>
}
