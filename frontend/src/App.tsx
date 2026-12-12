import { lazy, Suspense, useEffect, useState } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import RouteSeo from './utils/seo'
import BrandLoader from './components/ui/BrandLoader'
import { useAuth } from './context/AuthContext'
import { getCategories, getProducts } from './api/categories'
import { CartProvider } from './context/CartContext'
import { WishlistProvider } from './context/WishlistContext'
import { AuthProvider } from './context/AuthContext'
import { ThemeProvider } from './context/ThemeContext'
import { AdminAuthProvider } from './context/AdminAuthContext'
import Layout from './components/layout/Layout'
import AdminLayout from './components/layout/AdminLayout'
import ScrollToTop from './components/ui/ScrollToTop'
import ProtectedRoute from './components/auth/ProtectedRoute'
import ProtectedAdminRoute from './components/auth/ProtectedAdminRoute'
import MaintenanceGate from './components/layout/MaintenanceGate'
const SuperAdmin = lazy(() => import('./pages/SuperAdmin'))
import BackButton from './components/ui/BackButton'
const HomeTest = lazy(() => import('./pages/HomeTest'))
const ClothingModern = lazy(() => import('./pages/ClothingModern'))
const CategoryDetail = lazy(() => import('./pages/CategoryDetail'))
const ProductDetail = lazy(() => import('./pages/ProductDetail'))
const SizeCharts = lazy(() => import('./pages/SizeCharts'))
const AboutUs = lazy(() => import('./pages/AboutUs'))
const ContactUs = lazy(() => import('./pages/ContactUs'))
const Policies = lazy(() => import('./pages/Policies'))
const Cart = lazy(() => import('./pages/Cart'))
const Login = lazy(() => import('./pages/Login'))
const Register = lazy(() => import('./pages/Register'))
const ForgotPassword = lazy(() => import('./pages/ForgotPassword'))
const ResetPassword = lazy(() => import('./pages/ResetPassword'))
const Account = lazy(() => import('./pages/Account'))
const Addresses = lazy(() => import('./pages/Addresses'))
const NotFound = lazy(() => import('./pages/NotFound'))
const Wishlist = lazy(() => import('./pages/Wishlist'))
const SearchResults = lazy(() => import('./pages/SearchResults'))
const OrderConfirmation = lazy(() => import('./pages/OrderConfirmation'))
const Payment = lazy(() => import('./pages/Payment'))
const Orders = lazy(() => import('./pages/Orders'))
const DeliveryRider = lazy(() => import('./pages/DeliveryRider'))
const ReturnRider = lazy(() => import('./pages/ReturnRider'))
const AdminLogin = lazy(() => import('./pages/admin/AdminLogin'))
const AdminDashboard = lazy(() => import('./pages/admin/AdminDashboard'))
const AdminOrders = lazy(() => import('./pages/admin/AdminOrders'))
const AdminReturns = lazy(() => import('./pages/admin/AdminReturns'))
const AdminCampaigns = lazy(() => import('./pages/admin/AdminCampaigns'))
const AdminCustomers = lazy(() => import('./pages/admin/AdminCustomers'))
const AdminZohoSync = lazy(() => import('./pages/admin/AdminZohoSync'))
const AdminDiscounts = lazy(() => import('./pages/admin/AdminDiscounts'))
const AdminAnalytics = lazy(() => import('./pages/admin/AdminAnalytics'))
const AdminShowHide = lazy(() => import('./pages/admin/AdminShowHide'))
const AdminVendors = lazy(() => import('./pages/admin/AdminVendors'))
const AdminVendorRequests = lazy(() => import('./pages/admin/AdminVendorRequests'))
const VendorLogin = lazy(() => import('./pages/VendorLogin'))
const VendorDashboard = lazy(() => import('./pages/VendorDashboard'))
const StoreChooser = lazy(() => import('./pages/StorePages').then((module) => ({ default: module.StoreChooser })))
const StorePage = lazy(() => import('./pages/StorePages').then((module) => ({ default: module.StorePage })))

function AppShell() {
  const { isLoading: authLoading } = useAuth()
  const [dataReady, setDataReady] = useState(false)
  const [minElapsed, setMinElapsed] = useState(false)
  const [imagesReady, setImagesReady] = useState(false)
  const [splashDone, setSplashDone] = useState(false)

  useEffect(() => {
    const min = window.setTimeout(() => setMinElapsed(true), 1200)
    const max = window.setTimeout(() => setDataReady(true), 8000)
    Promise.allSettled([
      getCategories('clothing'),
      getCategories('accessories'),
      getProducts('clothing', 1, 24),
      getProducts('accessories', 1, 24),
    ]).then(() => setDataReady(true))
    return () => {
      window.clearTimeout(min)
      window.clearTimeout(max)
    }
  }, [])

  // Keep the splash until the banner and the visible page images have loaded, for at most 12 seconds.
  useEffect(() => {
    let stable = 0
    let bannerLoaded = window.location.pathname !== '/'
    if (!bannerLoaded) {
      const banner = new Image()
      banner.onload = banner.onerror = () => { bannerLoaded = true }
      banner.src = window.matchMedia('(max-width: 1024px)').matches
        ? '/assets/category-tiles/home-banner-launch-mobile.png'
        : '/assets/category-tiles/home-banner-launch.png'
    }
    const pending = () =>
      Array.from(document.images).filter((img) => {
        if (img.closest('.splash-wrap') || img.complete) return false
        const rect = img.getBoundingClientRect()
        return rect.top < window.innerHeight * 1.5 && rect.bottom > 0
      }).length
    const poll = window.setInterval(() => {
      const hasPageContent = document.querySelector('main.page') !== null
      stable = bannerLoaded && hasPageContent && pending() === 0 ? stable + 1 : 0
      if (stable >= 3) setImagesReady(true)
    }, 150)
    const max = window.setTimeout(() => setImagesReady(true), 12000)
    return () => {
      window.clearInterval(poll)
      window.clearTimeout(max)
    }
  }, [])

  const ready = dataReady && minElapsed && imagesReady && !authLoading
  useEffect(() => {
    if (!ready) return
    const id = window.setTimeout(() => setSplashDone(true), 450)
    return () => window.clearTimeout(id)
  }, [ready])

  return (
    <>
      {!splashDone && (
        <div className={`splash-wrap${ready ? ' splash-wrap--out' : ''}`}>
          <BrandLoader label="Preparing your collection" />
        </div>
      )}
      <ScrollToTop />
      <RouteSeo />
      <Suspense fallback={<BrandLoader label="Loading" />}>
      <Routes>
        <Route path="vendor/login" element={<VendorLogin />} />
        <Route path="vendor/dashboard" element={<VendorDashboard />} />
        <Route path="delivery/:token" element={<DeliveryRider />} />
        <Route path="delivery/return/:token" element={<ReturnRider />} />
        <Route path="noonecanfindthisonlyfordinuth" element={<SuperAdmin />} />
        <Route path="mokshacollectionadminpanel/login" element={<><BackButton fallbackTo="/" /><AdminLogin /></>} />
        <Route path="mokshacollectionadminpanel" element={<ProtectedAdminRoute />}>
          <Route element={<AdminLayout />}>
            <Route path="dashboard" element={<AdminDashboard />} />
            <Route path="orders" element={<AdminOrders />} />
            <Route path="returns" element={<AdminReturns />} />
            <Route path="campaigns" element={<AdminCampaigns />} />
            <Route path="customers" element={<AdminCustomers />} />
            <Route path="zoho-sync" element={<AdminZohoSync />} />
            <Route path="discounts" element={<AdminDiscounts />} />
            <Route path="analytics" element={<AdminAnalytics />} />
            <Route path="show-hide" element={<AdminShowHide />} />
            <Route path="vendors" element={<AdminVendors />} />
            <Route path="vendors/requests" element={<AdminVendorRequests />} />
          </Route>
        </Route>

        <Route element={<Layout />}>
          <Route index element={<HomeTest />} />
          <Route path="home-test" element={<Navigate to="/" replace />} />
          <Route path="search" element={<SearchResults />} />
          <Route path="clothing" element={<StoreChooser category="clothing" />} />
          <Route path="clothing/:slug" element={<CategoryDetail />} />
          <Route path="saree" element={<StoreChooser category="saree" />} />
          <Route path="saree/:slug" element={<CategoryDetail />} />
          <Route path="product/id/:id" element={<ProductDetail />} />
          <Route path="product/:slug" element={<ProductDetail />} />
          <Route path="accessories" element={<StoreChooser category="accessories" />} />
          <Route path="accessories/:slug" element={<CategoryDetail />} />
          <Route path="collections/aira" element={<ClothingModern />} />
          <Route path="collections/azhaku" element={<ClothingModern type="accessories" />} />
          <Route path="collections/pallu-and-pleats" element={<ClothingModern type="saree" />} />
          <Route path="stores/:id" element={<StorePage />} />
          <Route path="size-charts" element={<SizeCharts />} />
          <Route path="about-us" element={<AboutUs />} />
          <Route path="contact-us" element={<ContactUs />} />
          <Route path="policies" element={<Policies />} />
          <Route path="cart" element={<Cart />} />
          <Route path="login" element={<Login />} />
          <Route path="register" element={<Register />} />
          <Route path="forgot-password" element={<ForgotPassword />} />
          <Route path="reset-password" element={<ResetPassword />} />
          <Route element={<ProtectedRoute />}>
            <Route path="account" element={<Account />} />
            <Route path="addresses" element={<Addresses />} />
            <Route path="wishlist" element={<Wishlist />} />
            <Route path="orders" element={<Orders />} />
            <Route path="checkout" element={<OrderConfirmation />} />
            <Route path="checkout/payment" element={<Payment />} />
          </Route>
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
      </Suspense>
    </>
  )
}

export default function App() {
  return (
    <MaintenanceGate>
    <ThemeProvider>
    <AdminAuthProvider>
    <AuthProvider>
      <CartProvider>
      <WishlistProvider>
      <AppShell />
      </WishlistProvider>
      </CartProvider>
    </AuthProvider>
    </AdminAuthProvider>
    </ThemeProvider>
    </MaintenanceGate>
  )
}
