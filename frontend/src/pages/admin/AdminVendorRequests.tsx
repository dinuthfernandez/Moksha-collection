import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import {
  getAdminProductRequest, getAdminProductRequests, reviewAdminProductRequest, getAdminVendorStockIssues, retryAdminVendorStockConflict,
  type AdminProductRequestDetail, type AdminRequestPage, type AdminVendorStockIssues, type RequestStatus,
} from '../../api/vendors'
import { AdminApiError } from '../../api/adminClient'
import '../Vendor.css'
import './AdminVendorRequests.css'

const labels: Record<RequestStatus, string> = {
  pending: 'Pending review',
  approved: 'Approved',
  rejected: 'Rejected',
  changes_requested: 'Changes requested',
}

export default function AdminVendorRequests() {
  const [filter, setFilter] = useState<RequestStatus | 'all'>('pending')
  const [page, setPage] = useState(1)
  const [list, setList] = useState<AdminRequestPage | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [detail, setDetail] = useState<AdminProductRequestDetail | null>(null)
  const [reason, setReason] = useState('')
  const [rejecting, setRejecting] = useState(false)
  const [loadingList, setLoadingList] = useState(true)
  const [loadingDetail, setLoadingDetail] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [listVersion, setListVersion] = useState(0)
  const [detailVersion, setDetailVersion] = useState(0)
  const [stockIssues, setStockIssues] = useState<AdminVendorStockIssues | null>(null)
  const [stockError, setStockError] = useState('')
  const [stockVersion, setStockVersion] = useState(0)
  const [retryingStock, setRetryingStock] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    getAdminVendorStockIssues()
      .then((result) => { if (active) { setStockIssues(result); setStockError('') } })
      .catch((cause: unknown) => { if (active) setStockError(cause instanceof Error ? cause.message : 'Could not load stock issues') })
    return () => { active = false }
  }, [stockVersion])

  useEffect(() => {
    let active = true
    setLoadingList(true)
    getAdminProductRequests(filter, page)
      .then((result) => { if (active) setList(result) })
      .catch((cause: unknown) => { if (active) { setList(null); setError(cause instanceof Error ? cause.message : 'Could not load requests') } })
      .finally(() => { if (active) setLoadingList(false) })
    return () => { active = false }
  }, [filter, page, listVersion])

  useEffect(() => {
    if (!selected) return
    let active = true
    setLoadingDetail(true)
    setDetail(null)
    getAdminProductRequest(selected)
      .then((result) => { if (active) setDetail(result) })
      .catch((cause: unknown) => { if (active) setError(cause instanceof Error ? cause.message : 'Could not load request details') })
      .finally(() => { if (active) setLoadingDetail(false) })
    return () => { active = false }
  }, [selected, detailVersion])

  const selectRequest = (id: string) => {
    setSelected(id); setReason(''); setRejecting(false); setError(''); setMessage('')
  }

  const review = async (decision: 'approved' | 'rejected') => {
    if (!detail) return
    if (decision === 'rejected' && !reason.trim()) { setError('Please enter a rejection reason.'); return }
    if (decision === 'approved' && !window.confirm('Approve this request? It will not be published to the website.')) return
    setBusy(true); setError(''); setMessage('')
    try {
      await reviewAdminProductRequest(detail.id, decision, decision === 'rejected' ? reason.trim() : undefined)
      setDetail({ ...detail, status: decision, rejection_reason: decision === 'rejected' ? reason.trim() : null })
      setRejecting(false)
      setMessage(decision === 'approved' ? 'Request approved and queued for Creator stock. The product is not published.' : 'Request rejected. The vendor can see the reason.')
      if (decision === 'approved') setDetailVersion((value) => value + 1)
      if (filter === 'pending' && page > 1 && list?.items.length === 1) setPage((value) => value - 1)
      else setListVersion((value) => value + 1)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Could not review request')
      setListVersion((value) => value + 1)
      if (cause instanceof AdminApiError && cause.status === 409) setDetailVersion((value) => value + 1)
    } finally { setBusy(false) }
  }

  const retryStock = async (id: string) => {
    if (!window.confirm('Only retry after checking the Creator stock and the website operation. Retry does not override an unexpected Creator quantity. Continue?')) return
    setRetryingStock(id); setStockError('')
    try {
      await retryAdminVendorStockConflict(id)
      setStockVersion((value) => value + 1)
    } catch (cause) {
      setStockError(cause instanceof Error ? cause.message : 'Could not retry stock synchronization')
    } finally { setRetryingStock(null) }
  }

  return <div className="vendor-admin vendor-requests-page">
    <header className="vendor-page-heading"><span className="vendor-eyebrow">Moksha partners</span><h1>Product requests</h1><p>Review vendor submissions. Approval does not publish products to the website.</p><Link className="vendor-request-back" to="/mokshacollectionadminpanel/vendors">← Vendor accounts</Link></header>
    {error && <p className="vendor-error" role="alert">{error}</p>}
    {message && <p className="vendor-success" role="status">{message}</p>}
    {(stockIssues?.enabled || stockError) && <section className="vendor-card" aria-labelledby="stock-issues-heading">
      <div className="vendor-section-head"><h2 id="stock-issues-heading">Vendor stock synchronization</h2><button type="button" className="vendor-text-button" onClick={() => setStockVersion((value) => value + 1)}>Refresh</button></div>
      {stockError && <p className="vendor-error" role="alert">{stockError}</p>}
      <p className="vendor-muted">Pending changes retry automatically. Conflicts need review: compare the Creator quantity with the previous and desired quantities before retrying.</p>
      {stockIssues && !stockIssues.operations.length && !stockIssues.restocks.length && !stockIssues.invoices.length && <p className="vendor-empty">No outstanding stock changes or invoices.</p>}
      {stockIssues?.operations.map((operation) => <div className="vendor-review-reason" key={operation.id}>
        <strong>{operation.products?.name ?? operation.product_id} · {operation.status}</strong>
        <p>Creator record {operation.creator_record_id} · previous {operation.previous_stock} · desired {operation.desired_stock}</p>
        {operation.last_error && <p className="vendor-error">{operation.last_error}</p>}
        {operation.status === 'conflict' && <button type="button" className="vendor-review-reject" disabled={retryingStock !== null} onClick={() => void retryStock(operation.id)}>{retryingStock === operation.id ? 'Retrying…' : 'Retry after review'}</button>}
      </div>)}
      {stockIssues?.restocks.map((job) => <div className="vendor-review-reason" key={job.order_item_id}>
        <strong>Restock · {job.order_items?.product_name ?? job.order_item_id} · {job.status}</strong>
        {job.order_items && <p>Order {job.order_items.order_id}</p>}
        {job.last_error && <p className="vendor-error">{job.last_error}</p>}
      </div>)}
      {stockIssues?.invoices.map((job) => <div className="vendor-review-reason" key={job.order_id}>
        <strong>Invoice pending · Order {job.order_id}</strong>
        {job.last_error && <p className="vendor-error">{job.last_error}</p>}
      </div>)}
      <p className="vendor-muted">Showing up to 100 outstanding operations, restocks and invoices per category.</p>
    </section>}
    <div className="vendor-review-layout">
      <section className="vendor-card vendor-review-list" aria-labelledby="requests-heading">
        <div className="vendor-section-head"><h2 id="requests-heading">Requests</h2><label className="vendor-review-filter">Status<select value={filter} onChange={(event) => { setFilter(event.target.value as RequestStatus | 'all'); setPage(1); setSelected(null); setDetail(null); setError(''); setMessage('') }}><option value="pending">Pending</option><option value="approved">Approved</option><option value="rejected">Rejected</option><option value="changes_requested">Changes requested</option><option value="all">All requests</option></select></label></div>
        {loadingList ? <p className="vendor-muted">Loading requests…</p> : !list ? <button className="vendor-text-button" onClick={() => { setError(''); setListVersion((value) => value + 1) }}>Retry loading requests</button> : list.items.length === 0 ? <p className="vendor-empty">No requests in this view.</p> : <div className="vendor-review-items">{list.items.map((item) => <button type="button" className={`vendor-review-item${selected === item.id ? ' is-selected' : ''}`} key={item.id} onClick={() => selectRequest(item.id)} aria-pressed={selected === item.id}><strong>{item.name}</strong><span>{item.vendors?.store_name ?? 'Vendor unavailable'} · {item.category}</span><small>{labels[item.status]} · {new Date(item.created_at).toLocaleDateString()}</small></button>)}</div>}
        {list && (page > 1 || list.total > list.page_size) && <div className="vendor-review-pagination"><button type="button" disabled={page === 1 || loadingList} onClick={() => setPage((value) => value - 1)}>Previous</button><span>Page {page} of {Math.max(1, Math.ceil(list.total / list.page_size))}</span><button type="button" disabled={page * list.page_size >= list.total || loadingList} onClick={() => setPage((value) => value + 1)}>Next</button></div>}
      </section>
      <section className="vendor-card vendor-review-detail" aria-live="polite">
        {!selected ? <p className="vendor-empty">Select a request to review its details.</p> : loadingDetail ? <p className="vendor-muted">Loading request details…</p> : !detail ? <button className="vendor-text-button" onClick={() => { setError(''); setDetailVersion((value) => value + 1) }}>Retry loading details</button> : <>
          <div className="vendor-review-detail-head"><div><span className="vendor-eyebrow">{detail.vendors?.store_name ?? 'Vendor unavailable'}</span><h2>{detail.name}</h2></div><span className="vendor-review-status">{labels[detail.status]}</span></div>
          <p className="vendor-muted">Submitted {new Date(detail.created_at).toLocaleString()} · Request {detail.id}</p>
          <div className="vendor-review-images">{detail.image_urls.map((url, index) => <a key={`${detail.id}-${index}`} href={url} target="_blank" rel="noreferrer"><img src={url} alt={`${detail.name} image ${index + 1}`} /></a>)}</div>
          <button type="button" className="vendor-text-button" onClick={() => setDetailVersion((value) => value + 1)}>Refresh images</button>
          <dl className="vendor-review-facts"><div><dt>Category</dt><dd>{detail.category}</dd></div><div><dt>Material</dt><dd>{detail.material}</dd></div><div><dt>Cost price</dt><dd>{Number(detail.cost_price).toFixed(3)} BHD</dd></div><div><dt>Selling price</dt><dd>{Number(detail.selling_price).toFixed(3)} BHD</dd></div></dl>
          <h3>Description</h3><p className="vendor-review-description">{detail.description}</p>
          <h3>Variants and requested stock</h3><div className="vendor-review-variants">{detail.variants.map((variant, index) => <div key={index}><strong>{variant.color || 'Any colour'} · {variant.size || 'Any size'}</strong><span>Qty {variant.quantity}{variant.sku ? ` · SKU ${variant.sku}` : ''}{variant.image_url && <> · <a href={variant.image_url} target="_blank" rel="noreferrer">View variant photo</a></>}</span></div>)}</div>
          {detail.status === 'rejected' && <p className="vendor-review-reason"><strong>Rejection reason:</strong> {detail.rejection_reason}</p>}
          {detail.status === 'approved' && <div>
            <p className="vendor-muted">Not published to the website. Creator stock transfer:</p>
            {!detail.creator_stock_jobs.length ? <p className="vendor-error">No stock transfer is queued for this request.</p> :
              <div className="vendor-review-variants">{detail.creator_stock_jobs.map((job) => <div key={job.variant_index}><strong>Variant {job.variant_index + 1}</strong><span>{job.status}{job.last_error ? `: ${job.last_error}` : ''}</span></div>)}</div>}
            <p className="vendor-muted">Failed transfers retry automatically. Refresh to check the latest status.</p>
            <button type="button" className="vendor-text-button" onClick={() => setDetailVersion((value) => value + 1)}>Refresh transfer status</button>
          </div>}
          {detail.status === 'pending' && <div className="vendor-review-actions"><button type="button" className="vendor-button" disabled={busy} onClick={() => void review('approved')}>Approve request</button><button type="button" className="vendor-review-reject" disabled={busy} onClick={() => setRejecting((value) => !value)}>{rejecting ? 'Cancel rejection' : 'Reject request'}</button></div>}
          {detail.status === 'pending' && rejecting && <form className="vendor-form" onSubmit={(event: FormEvent) => { event.preventDefault(); void review('rejected') }}><label>Reason for rejection<textarea required maxLength={2000} value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Explain what needs to be corrected" /></label><button className="vendor-review-reject" disabled={busy}>{busy ? 'Saving…' : 'Confirm rejection'}</button></form>}
        </>}
      </section>
    </div>
  </div>
}
