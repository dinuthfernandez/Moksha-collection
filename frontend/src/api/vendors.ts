import { adminApi } from './adminClient'

const BASE = import.meta.env.VITE_API_BASE_URL || '/api'
const TOKEN = 'moksha-vendor-token'

export type StoreCategory = 'clothing' | 'accessories' | 'saree'
export interface Store {
  id: string
  store_name: string
  description: string
  logo_url: string
  categories: StoreCategory[]
}
export interface VisitStats {
  total: number
  daily: { date: string; visits: number }[]
}
export interface Product {
  id: string
  name: string
  slug: string
  price: number
  image_url: string | null
  stock_quantity: number
}
export interface StoreProduct extends Product {
  review_summary?: { total: number; average_rating: number }
}
export interface VendorDashboardData {
  vendor: Store
  visits: VisitStats
  products: Product[]
  requests: { id: string; name: string; status: string; rejection_reason: string | null; created_at: string }[]
  orders: { id: string; order_id: string; product_name: string; quantity: number; price: number; orders: { status: string; created_at: string } | null }[]
}
export interface AdminVendor extends Store {
  username: string
  is_active: boolean
  is_visible: boolean
  is_deleting: boolean
  deletion_error: string | null
  management_available: boolean
  visits: VisitStats
}
export type RequestStatus = 'pending' | 'approved' | 'rejected' | 'changes_requested'
export interface AdminProductRequest {
  id: string
  name: string
  category: StoreCategory
  status: RequestStatus
  created_at: string
  vendors: { store_name: string } | null
}
export interface AdminProductRequestDetail extends AdminProductRequest {
  vendor_id: string
  description: string
  material: string
  cost_price: number | string
  selling_price: number | string
  variants: { color: string; size: string; quantity: number; sku: string; image_url?: string | null }[]
  image_urls: string[]
  creator_stock_jobs: { variant_index: number; status: 'pending' | 'processing' | 'failed' | 'completed'; last_error: string | null }[]
  rejection_reason: string | null
  updated_at: string
}
export interface AdminRequestPage {
  items: AdminProductRequest[]
  total: number
  page: number
  page_size: number
}
export interface AdminVendorStockIssues {
  enabled: boolean
  operations: {
    id: string; product_id: string; creator_record_id: string; previous_stock: number; desired_stock: number
    status: 'pending' | 'processing' | 'conflict'; last_error: string | null; attempts: number; updated_at: string
    products: { name: string; creator_request_id: string } | null
  }[]
  restocks: {
    order_item_id: string; status: 'pending' | 'processing'; last_error: string | null; attempts: number; updated_at: string
    order_items: { order_id: string; product_name: string } | null
  }[]
  invoices: { order_id: string; last_error: string | null; attempts: number; updated_at: string }[]
}

async function request<T>(path: string, options: RequestInit = {}, authenticated = false): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = sessionStorage.getItem(TOKEN)
  if (authenticated && token) headers.Authorization = `Bearer ${token}`
  const response = await fetch(`${BASE}${path}`, { ...options, headers })
  if (!response.ok) {
    let message = `Request failed (${response.status})`
    try {
      const body: { detail?: unknown } = await response.json()
      if (typeof body.detail === 'string') message = body.detail
      else if (response.status === 422) message = 'Please check the entered information and try again.'
    } catch (error) {
      console.error('Could not read server error', error)
    }
    if (response.status === 401 && authenticated) sessionStorage.removeItem(TOKEN)
    throw new Error(message)
  }
  return response.json() as Promise<T>
}

export function vendorToken() { return sessionStorage.getItem(TOKEN) }
export function vendorLogout() { sessionStorage.removeItem(TOKEN) }
export async function vendorLogin(username: string, password: string) {
  const result = await request<{ access_token: string }>('/vendor/login', { method: 'POST', body: JSON.stringify({ username, password }) })
  sessionStorage.setItem(TOKEN, result.access_token)
}
export function getVendorDashboard() { return request<VendorDashboardData>('/vendor/dashboard', {}, true) }
export function recordVendorStockSale(productId: string, quantity: number, requestId: string) {
  return request<{ status: 'completed' | 'pending'; operation_id: string }>(
    `/vendor/products/${encodeURIComponent(productId)}/stock-sale`,
    { method: 'POST', body: JSON.stringify({ quantity, request_id: requestId }) },
    true,
  )
}
export function sendProductRequest(data: unknown) {
  return request<{ id: string }>('/vendor/requests', { method: 'POST', body: JSON.stringify(data) }, true)
}
export function getAdminVendors() { return adminApi.get<AdminVendor[]>('/admin/vendors') }
export function createAdminVendor(data: unknown) { return adminApi.post<{ id: string }>('/admin/vendors', data) }
export function setAdminVendorVisibility(id: string, visible: boolean) {
  return adminApi.put<{ visible: boolean }>(`/admin/vendors/${encodeURIComponent(id)}/visibility`, { visible })
}
export function deleteAdminVendor(id: string) {
  return adminApi.delete<{ status: 'waiting' | 'processing' | 'deleted' }>(`/admin/vendors/${encodeURIComponent(id)}`)
}
export function getAdminProductRequests(status: RequestStatus | 'all', page: number) {
  return adminApi.get<AdminRequestPage>(`/admin/vendor-requests?status=${status}&page=${page}`)
}
export function getAdminProductRequest(id: string) {
  return adminApi.get<AdminProductRequestDetail>(`/admin/vendor-requests/${encodeURIComponent(id)}`)
}
export function reviewAdminProductRequest(id: string, decision: 'approved' | 'rejected', reason?: string) {
  return adminApi.post<{ id: string; status: RequestStatus }>(`/admin/vendor-requests/${encodeURIComponent(id)}/review`, { decision, reason })
}
export function getAdminVendorStockIssues() {
  return adminApi.get<AdminVendorStockIssues>('/admin/vendor-stock-issues')
}
export function retryAdminVendorStockConflict(id: string) {
  return adminApi.post<{ status: 'pending' }>(`/admin/vendor-stock-issues/${encodeURIComponent(id)}/retry`)
}
export function getStores() { return request<Store[]>('/stores') }
export function getStore(id: string) { return request<{ store: Store; products: StoreProduct[] }>(`/stores/${encodeURIComponent(id)}`) }
export function recordStoreVisit(id: string, sessionId: string) {
  return request<{ recorded: boolean }>(`/stores/${encodeURIComponent(id)}/visits`, { method: 'POST', body: JSON.stringify({ session_id: sessionId }) })
}
export function imageData(file: File): Promise<string> {
  if (file.size > 5 * 1024 * 1024) return Promise.reject(new Error('Each image must be 5 MB or less.'))
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => typeof reader.result === 'string' ? resolve(reader.result) : reject(new Error('Could not read image'))
    reader.onerror = () => reject(new Error('Could not read image'))
    reader.readAsDataURL(file)
  })
}
