import { useState, type FormEvent } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { vendorLogin, vendorToken } from '../api/vendors'
import PasswordInput from '../components/ui/PasswordInput'
import './Vendor.css'

export default function VendorLogin() {
  const navigate = useNavigate()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  if (vendorToken()) return <Navigate to="/vendor/dashboard" replace />
  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await vendorLogin(username, password)
      navigate('/vendor/dashboard', { replace: true })
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Sign in failed')
    } finally { setBusy(false) }
  }
  return <main className="vendor-login"><div className="vendor-login-card">
    <Link to="/" className="vendor-brand">MOKSHA <span>COLLECTIONS</span></Link>
    <span className="vendor-eyebrow">Partner workspace</span>
    <h1>Welcome back.</h1><p>Your store, all in one place.</p>
    <form className="vendor-form" onSubmit={(event) => void submit(event)}>
      {error && <p className="vendor-error" role="alert">{error}</p>}
      <label>Username<input autoComplete="username" required maxLength={40} value={username} onChange={(event) => setUsername(event.target.value)} /></label>
      <label>Password<PasswordInput required value={password} onChange={(event) => setPassword(event.target.value)} /></label>
      <button className="vendor-button" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
    <p className="vendor-muted">Your account is created by Moksha staff. Contact them if you need help signing in.</p>
  </div></main>
}
