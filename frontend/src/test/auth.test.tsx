import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Link, MemoryRouter } from 'react-router-dom'
import App from '../App'
import { AuthProvider } from '../contexts/AuthContext'

const apiBaseUrl = 'http://api.test'
const accessToken = 'fake.jwt.token'
const profile = {
  id: '11111111-2222-4333-8444-555555555555',
  email: 'dev@example.test',
}

function jsonResponse(payload: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  } as Response
}

function renderApp(initialEntry: string, includeProtectedLink = false) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <AuthProvider>
        <App />
        {includeProtectedLink && <Link to="/dashboard">Open dashboard</Link>}
      </AuthProvider>
    </MemoryRouter>,
  )
}

function mockFetch(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) =>
      handler(String(input), init),
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function successfulLoginFetch() {
  return mockFetch((url) => {
    if (url === `${apiBaseUrl}/api/v1/auth/login`) {
      return jsonResponse({ access_token: accessToken, token_type: 'bearer' })
    }
    if (url === `${apiBaseUrl}/api/v1/users/me`) {
      return jsonResponse(profile)
    }
    return jsonResponse({ detail: 'Unexpected test request' }, 500)
  })
}

beforeEach(() => {
  vi.stubEnv('VITE_API_BASE_URL', apiBaseUrl)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  vi.restoreAllMocks()
})

describe('frontend authentication', () => {
  it('logs in, requests the current user with the bearer token, then opens the dashboard', async () => {
    const user = userEvent.setup()
    const fetchMock = successfulLoginFetch()
    renderApp('/login')

    await user.type(screen.getByLabelText('Email address'), profile.email)
    await user.type(screen.getByLabelText('Password'), 'Fake-Password-123!')
    await user.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByRole('heading', { name: 'Good to see you.' })).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[0][0]).toBe(`${apiBaseUrl}/api/v1/auth/login`)
    expect(fetchMock.mock.calls[0][1]?.method).toBe('POST')
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      email: profile.email,
      password: 'Fake-Password-123!',
    })
    expect(fetchMock.mock.calls[1][0]).toBe(`${apiBaseUrl}/api/v1/users/me`)
    expect(fetchMock.mock.calls[1][1]?.method).toBe('GET')
    expect(new Headers(fetchMock.mock.calls[1][1]?.headers).get('Authorization')).toBe(
      `Bearer ${accessToken}`,
    )
    expect(window.localStorage.length).toBe(0)
    expect(window.sessionStorage.length).toBe(0)
    expect(document.cookie).toBe('')
    expect(screen.getAllByText(profile.email).length).toBeGreaterThan(0)
  })

  it('shows an error for invalid credentials', async () => {
    const user = userEvent.setup()
    const fetchMock = mockFetch(() => jsonResponse({ detail: 'Invalid email or password' }, 401))
    renderApp('/login')

    await user.type(screen.getByLabelText('Email address'), profile.email)
    await user.type(screen.getByLabelText('Password'), 'wrong-password')
    await user.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password.')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('registers with only email and password, then redirects to login without authenticating', async () => {
    const user = userEvent.setup()
    const fetchMock = mockFetch((url) =>
      url === `${apiBaseUrl}/api/v1/auth/register`
        ? jsonResponse(profile, 201)
        : jsonResponse({ detail: 'Unexpected test request' }, 500),
    )
    renderApp('/register')

    expect(screen.queryByLabelText('Name')).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('Email address'), profile.email)
    await user.type(screen.getByLabelText('Password'), 'Fake-Password-123!')
    await user.click(screen.getByRole('button', { name: 'Create account' }))

    expect(await screen.findByRole('heading', { name: 'Sign in to DevMind' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Account created. Sign in with your new credentials.')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe(`${apiBaseUrl}/api/v1/auth/register`)
    expect(fetchMock.mock.calls[0][1]?.method).toBe('POST')
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      email: profile.email,
      password: 'Fake-Password-123!',
    })
  })

  it('redirects an unauthenticated visitor away from a protected route to login', async () => {
    renderApp('/repositories')

    expect(await screen.findByRole('heading', { name: 'Sign in to DevMind' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Repositories' })).not.toBeInTheDocument()
  })

  it('clears in-memory authentication on logout and protects the dashboard again', async () => {
    const user = userEvent.setup()
    const fetchMock = successfulLoginFetch()
    renderApp('/login', true)

    await user.type(screen.getByLabelText('Email address'), profile.email)
    await user.type(screen.getByLabelText('Password'), 'Fake-Password-123!')
    await user.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByRole('heading', { name: 'Good to see you.' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(await screen.findByRole('heading', { name: 'Sign in to DevMind' })).toBeInTheDocument()
    await user.click(screen.getByRole('link', { name: 'Open dashboard' }))

    expect(await screen.findByRole('heading', { name: 'Sign in to DevMind' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Good to see you.' })).not.toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('does not authenticate when current-user profile verification fails', async () => {
    const user = userEvent.setup()
    const fetchMock = mockFetch((url) => {
      if (url === `${apiBaseUrl}/api/v1/auth/login`) {
        return jsonResponse({ access_token: accessToken, token_type: 'bearer' })
      }
      if (url === `${apiBaseUrl}/api/v1/users/me`) {
        return jsonResponse({ detail: 'Invalid or missing access token' }, 401)
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    renderApp('/login', true)

    await user.type(screen.getByLabelText('Email address'), profile.email)
    await user.type(screen.getByLabelText('Password'), 'Fake-Password-123!')
    await user.click(screen.getByRole('button', { name: 'Continue' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Your sign-in could not be verified. Please sign in again.',
    )
    await user.click(screen.getByRole('link', { name: 'Open dashboard' }))
    expect(await screen.findByRole('heading', { name: 'Sign in to DevMind' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Good to see you.' })).not.toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('does not call the registration API for an all-whitespace password', async () => {
    const user = userEvent.setup()
    const fetchMock = mockFetch(() => jsonResponse(profile, 201))
    renderApp('/register')

    await user.type(screen.getByLabelText('Email address'), profile.email)
    await user.type(screen.getByLabelText('Password'), '            ')
    await user.click(screen.getByRole('button', { name: 'Create account' }))

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('cannot be all whitespace')
    })
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
