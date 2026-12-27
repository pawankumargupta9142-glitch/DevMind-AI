import { useState, type FormEvent } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ApiError } from '../services/api'
import { useAuth } from '../hooks/useAuth'

export default function LoginPage() {
  const { login, isLoading } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [successMessage] = useState(
    typeof location.state?.registrationSuccess === 'string'
      ? location.state.registrationSuccess
      : null,
  )

  const requestedDestination = location.state?.from
  const destination =
    requestedDestination &&
    typeof requestedDestination.pathname === 'string' &&
    requestedDestination.pathname.startsWith('/') &&
    !requestedDestination.pathname.startsWith('//')
      ? `${requestedDestination.pathname}${requestedDestination.search ?? ''}${requestedDestination.hash ?? ''}`
      : '/dashboard'

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setErrorMessage(null)
    const formData = new FormData(event.currentTarget)
    const email = String(formData.get('email') ?? '').trim()
    const password = String(formData.get('password') ?? '')

    try {
      await login(email, password)
      navigate(destination, { replace: true })
    } catch (error) {
      setErrorMessage(
        error instanceof ApiError
          ? error.message
          : 'Sign-in failed. Please try again.',
      )
    }
  }

  return (
    <section aria-labelledby="login-title" className="auth-card">
      <div className="auth-heading">
        <p className="eyebrow">Welcome back</p>
        <h1 id="login-title">Sign in to DevMind</h1>
        <p>Sign in to continue to your developer workspace.</p>
      </div>
      <form className="auth-form" onSubmit={handleSubmit}>
        <label className="field-label">
          Email address
          <input autoComplete="email" className="field-input" name="email" placeholder="you@company.com" required type="email" />
        </label>
        <label className="field-label">
          Password
          <input autoComplete="current-password" className="field-input" name="password" placeholder="Enter your password" required type="password" />
        </label>
        <button className="button-primary auth-submit" disabled={isLoading} type="submit">
          {isLoading ? 'Signing in…' : 'Continue'}
        </button>
      </form>
      {successMessage && (
        <p className="auth-notice" role="status">
          {successMessage}
        </p>
      )}
      {errorMessage && <p className="auth-error" role="alert">{errorMessage}</p>}
      <p className="auth-footer">
        New to DevMind? <Link to="/register">Create an account</Link>
      </p>
    </section>
  )
}
