import { useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ApiError, registerUser } from '../services/api'

export default function RegisterPage() {
  const navigate = useNavigate()
  const [isLoading, setIsLoading] = useState(false)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setErrorMessage(null)
    const formData = new FormData(event.currentTarget)
    const email = String(formData.get('email') ?? '').trim()
    const password = String(formData.get('password') ?? '')

    if (password.length < 12 || password.length > 128 || !password.trim()) {
      setErrorMessage('Password must be 12–128 characters and cannot be all whitespace.')
      return
    }

    setIsLoading(true)
    try {
      await registerUser({ email, password })
      navigate('/login', {
        replace: true,
        state: { registrationSuccess: 'Account created. Sign in with your new credentials.' },
      })
    } catch (error) {
      setErrorMessage(
        error instanceof ApiError
          ? error.message
          : 'Registration failed. Please try again.',
      )
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <section aria-labelledby="register-title" className="auth-card">
      <div className="auth-heading">
        <p className="eyebrow">Start building with context</p>
        <h1 id="register-title">Create your account</h1>
        <p>Create an account to get started with DevMind AI.</p>
      </div>
      <form className="auth-form" onSubmit={handleSubmit}>
        <label className="field-label">
          Email address
          <input autoComplete="email" className="field-input" name="email" placeholder="you@company.com" required type="email" />
        </label>
        <label className="field-label">
          Password
          <input autoComplete="new-password" className="field-input" maxLength={128} minLength={12} name="password" placeholder="12–128 characters" required type="password" />
        </label>
        <button className="button-primary auth-submit" disabled={isLoading} type="submit">
          {isLoading ? 'Creating account…' : 'Create account'}
        </button>
      </form>
      {errorMessage && <p className="auth-error" role="alert">{errorMessage}</p>}
      <p className="auth-footer">
        Already have an account? <Link to="/login">Sign in</Link>
      </p>
    </section>
  )
}
