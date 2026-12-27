import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import App from '../App'
import { AuthContext } from '../contexts/auth-context'
import type { AuthContextValue } from '../contexts/auth-context'
import GitHubOAuthCallbackPage from '../pages/GitHubOAuthCallbackPage'
import {
  captureGitHubOAuthCallbackResult,
  type GitHubOAuthPopupMessage,
} from '../lib/githubOAuthCallback'

const apiBaseUrl = 'http://api.test'
const accessToken = 'memory-only-test-jwt'
const callbackOrigin = window.location.origin
const callbackUrl = `${callbackOrigin}/github/callback`
const handoffCode = 'opaque-handoff-code-12345678901234567890'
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

function renderWorkspace() {
  const authValue: AuthContextValue = {
    accessToken,
    user: profile,
    isLoading: false,
    login: vi.fn(),
    logout: vi.fn(),
  }
  return render(
    <MemoryRouter initialEntries={['/repositories']}>
      <AuthContext.Provider value={authValue}>
        <App />
      </AuthContext.Provider>
    </MemoryRouter>,
  )
}

function createPopup() {
  const popup = {
    closed: false,
    close: vi.fn(() => {
      popup.closed = true
    }),
    location: { href: 'about:blank' },
  }
  return popup as unknown as Window
}

function sendPopupMessage(
  popup: Window,
  message: GitHubOAuthPopupMessage,
  origin = callbackOrigin,
) {
  window.dispatchEvent(
    new MessageEvent('message', {
      origin,
      source: popup,
      data: message,
    }),
  )
}

function handoffMessage(): GitHubOAuthPopupMessage {
  return {
    type: 'devmind.github.oauth.result.v1',
    result: 'handoff',
    handoffCode,
  }
}

function prepareCallbackFragment(fragment: string) {
  window.history.replaceState(null, '', `/github/callback${fragment}`)
  return captureGitHubOAuthCallbackResult()
}

beforeEach(() => {
  vi.stubEnv('VITE_API_BASE_URL', apiBaseUrl)
  vi.stubEnv('VITE_GITHUB_OAUTH_CALLBACK_URL', callbackUrl)
})

afterEach(() => {
  cleanup()
  window.history.replaceState(null, '', '/')
  Object.defineProperty(window, 'opener', { configurable: true, value: null })
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
  vi.restoreAllMocks()
})

describe('GitHub OAuth callback popup', () => {
  it('removes the handoff fragment immediately and posts only the one-time handoff to the exact origin', async () => {
    const opener = { closed: false, postMessage: vi.fn() }
    Object.defineProperty(window, 'opener', { configurable: true, value: opener })
    prepareCallbackFragment(`#handoff=${handoffCode}`)

    expect(window.location.hash).toBe('')
    expect(window.location.pathname).toBe('/github/callback')
    render(
      <MemoryRouter initialEntries={['/github/callback']}>
        <GitHubOAuthCallbackPage />
      </MemoryRouter>,
    )

    await screen.findByText(/secure handoff was sent/i)
    expect(opener.postMessage).toHaveBeenCalledWith(
      {
        type: 'devmind.github.oauth.result.v1',
        result: 'handoff',
        handoffCode,
      },
      callbackOrigin,
    )
    expect(JSON.stringify(opener.postMessage.mock.calls[0][0])).not.toContain(accessToken)
  })

  it.each([
    ['denied', '#result=denied', 'denied'],
    ['error', '#result=error', 'error'],
  ] as const)(
    'sends a fixed %s result without forwarding provider details',
    async (_name, fragment, result) => {
      const opener = { closed: false, postMessage: vi.fn() }
      Object.defineProperty(window, 'opener', { configurable: true, value: opener })
      prepareCallbackFragment(fragment)
      render(
        <MemoryRouter initialEntries={['/github/callback']}>
          <GitHubOAuthCallbackPage />
        </MemoryRouter>,
      )

      await screen.findByRole(result === 'error' ? 'alert' : 'status')
      expect(opener.postMessage).toHaveBeenCalledWith(
        { type: 'devmind.github.oauth.result.v1', result },
        callbackOrigin,
      )
    },
  )

  it('does not send a result when the opener is unavailable', async () => {
    prepareCallbackFragment(`#handoff=${handoffCode}`)
    render(
      <MemoryRouter initialEntries={['/github/callback']}>
        <GitHubOAuthCallbackPage />
      </MemoryRouter>,
    )
    expect(await screen.findByRole('alert')).toHaveTextContent('DevMind window unavailable')
  })
})

describe('GitHub account connection', () => {
  it('opens the popup before connecting, rejects wrong origins and sources, redeems securely, and refreshes repositories', async () => {
    const popup = createPopup()
    const openMock = vi.spyOn(window, 'open').mockReturnValue(popup)
    const authorizationUrl = new URL('https://github.com/login/oauth/authorize')
    authorizationUrl.searchParams.set('client_id', 'fake-client-id')
    authorizationUrl.searchParams.set('state', 'signed-state')
    const fetchMock = mockFetch((url) => {
      if (url === `${apiBaseUrl}/api/v1/github/connection`) {
        return jsonResponse(
          fetchMock.mock.calls.filter(([calledUrl]) => calledUrl === url).length === 1
            ? { connected: false, github_login: null }
            : { connected: true, github_login: 'octocat' },
        )
      }
      if (url === `${apiBaseUrl}/api/v1/github/connect`) {
        expect(openMock).toHaveBeenCalled()
        expect(popup.location.href).toBe('about:blank')
        return jsonResponse({
          authorization_url: authorizationUrl.href,
          state: 'signed-state',
        })
      }
      if (url === `${apiBaseUrl}/api/v1/github/oauth/exchange`) {
        return jsonResponse({ connected: true, github_login: 'octocat' })
      }
      if (url === `${apiBaseUrl}/api/v1/github/repositories`) {
        return jsonResponse([])
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    const user = userEvent.setup()
    renderWorkspace()

    await user.click(await screen.findByRole('button', { name: 'Connect GitHub' }))
    await waitFor(() => expect(popup.location.href).toBe(authorizationUrl.href))
    expect(openMock).toHaveBeenCalledWith(
      'about:blank',
      'devmind-github-oauth',
      'popup,width=620,height=760',
    )
    expect(new Headers(fetchMock.mock.calls[0][1]?.headers).get('Authorization')).toBe(
      `Bearer ${accessToken}`,
    )

    sendPopupMessage(popup, handoffMessage(), 'https://attacker.example')
    sendPopupMessage(createPopup(), handoffMessage())
    window.dispatchEvent(
      new MessageEvent('message', {
        origin: callbackOrigin,
        source: popup,
        data: { ...handoffMessage(), unexpected: true },
      }),
    )
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(fetchMock.mock.calls.some(([url]) => url === `${apiBaseUrl}/api/v1/github/oauth/exchange`)).toBe(false)

    sendPopupMessage(popup, handoffMessage())
    expect(await screen.findByText('Connected to GitHub as @octocat.')).toBeInTheDocument()
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      `${apiBaseUrl}/api/v1/github/connection`,
      `${apiBaseUrl}/api/v1/github/connect`,
      `${apiBaseUrl}/api/v1/github/oauth/exchange`,
      `${apiBaseUrl}/api/v1/github/connection`,
      `${apiBaseUrl}/api/v1/github/repositories`,
    ])
    const exchangeCall = fetchMock.mock.calls[2]
    expect(exchangeCall[1]?.method).toBe('POST')
    expect(JSON.parse(String(exchangeCall[1]?.body))).toEqual({ handoff_code: handoffCode })
    expect(new Headers(exchangeCall[1]?.headers).get('Authorization')).toBe(
      `Bearer ${accessToken}`,
    )
    expect(popup.close).toHaveBeenCalled()
    expect(window.localStorage.length).toBe(0)
    expect(window.sessionStorage.length).toBe(0)
  })

  it('reports when the browser blocks the popup without calling the API', async () => {
    vi.spyOn(window, 'open').mockReturnValue(null)
    const fetchMock = mockFetch(() =>
      jsonResponse({ connected: false, github_login: null }),
    )
    const user = userEvent.setup()
    renderWorkspace()

    await user.click(await screen.findByRole('button', { name: 'Connect GitHub' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The GitHub window was blocked')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('reports popup closure as cancellation', async () => {
    const popup = createPopup()
    vi.spyOn(window, 'open').mockReturnValue(popup)
    const authorizationUrl = 'https://github.com/login/oauth/authorize?state=signed-state'
    mockFetch((url) => {
      if (url.endsWith('/github/connection')) {
        return jsonResponse({ connected: false, github_login: null })
      }
      if (url.endsWith('/github/connect')) {
        return jsonResponse({ authorization_url: authorizationUrl, state: 'signed-state' })
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    const user = userEvent.setup()
    renderWorkspace()

    await user.click(await screen.findByRole('button', { name: 'Connect GitHub' }))
    await waitFor(() => expect(popup.location.href).toBe(authorizationUrl))
    ;(popup as unknown as { closed: boolean }).closed = true
    expect(await screen.findByText(/popup was closed/i)).toBeInTheDocument()
  })

  it.each([
    ['denied', 'GitHub authorization was cancelled. No connection was changed.'],
    ['error', 'GitHub could not complete authorization. No connection was changed.'],
  ] as const)('handles the popup %s result', async (result, expectedNotice) => {
    const popup = createPopup()
    vi.spyOn(window, 'open').mockReturnValue(popup)
    mockFetch((url) => {
      if (url.endsWith('/github/connection')) {
        return jsonResponse({ connected: false, github_login: null })
      }
      if (url.endsWith('/github/connect')) {
        return jsonResponse({
          authorization_url: 'https://github.com/login/oauth/authorize?state=signed-state',
          state: 'signed-state',
        })
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    const user = userEvent.setup()
    renderWorkspace()
    await user.click(await screen.findByRole('button', { name: 'Connect GitHub' }))
    await waitFor(() => expect(popup.location.href).toContain('github.com/login/oauth/authorize'))

    sendPopupMessage(popup, {
      type: 'devmind.github.oauth.result.v1',
      result,
    })

    expect(await screen.findByText(expectedNotice)).toBeInTheDocument()
    expect(popup.close).toHaveBeenCalled()
  })

  it('loads connected status and repositories, then reports unconfirmed token revocation on disconnect', async () => {
    const fetchMock = mockFetch((url) => {
      if (url.endsWith('/github/connection')) {
        return jsonResponse({ connected: true, github_login: 'octocat' })
      }
      if (url.endsWith('/github/repositories')) {
        return jsonResponse([
          {
            id: 'repository-uuid',
            github_repository_id: 123,
            full_name: 'octocat/hello-world',
            name: 'hello-world',
            html_url: 'https://github.com/octocat/hello-world',
            is_private: false,
            description: 'Demo repository',
            default_branch: 'main',
            language: 'TypeScript',
            github_updated_at: null,
          },
        ])
      }
      if (url.endsWith('/github/disconnect')) {
        return jsonResponse({ disconnected: true, token_revoked: false })
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    const user = userEvent.setup()
    renderWorkspace()

    expect(await screen.findByText('octocat/hello-world')).toBeInTheDocument()
    expect(screen.getByText('Connected as @octocat.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Disconnect GitHub' }))

    expect(await screen.findByText(/token revocation was not confirmed/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Connect GitHub' })).toBeInTheDocument()
    const disconnectCall = fetchMock.mock.calls.find(([url]) => String(url).endsWith('/github/disconnect'))
    expect(disconnectCall?.[1]?.method).toBe('DELETE')
    expect(new Headers(disconnectCall?.[1]?.headers).get('Authorization')).toBe(
      `Bearer ${accessToken}`,
    )
  })

  it('surfaces GitHub API errors without leaving a false connected state', async () => {
    const fetchMock = mockFetch((url) => {
      if (url.endsWith('/github/connection')) {
        return jsonResponse({ detail: 'Unavailable' }, 503)
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    renderWorkspace()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The service is temporarily unavailable. Please try again later.',
    )
    expect(screen.getByRole('button', { name: 'Connect GitHub' })).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('surfaces handoff redemption failures and does not display a connected account', async () => {
    const popup = createPopup()
    vi.spyOn(window, 'open').mockReturnValue(popup)
    const fetchMock = mockFetch((url) => {
      if (url.endsWith('/github/connection')) {
        return jsonResponse({ connected: false, github_login: null })
      }
      if (url.endsWith('/github/connect')) {
        return jsonResponse({
          authorization_url: 'https://github.com/login/oauth/authorize?state=signed-state',
          state: 'signed-state',
        })
      }
      if (url.endsWith('/github/oauth/exchange')) {
        return jsonResponse({ detail: 'Handoff rejected' }, 400)
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    const user = userEvent.setup()
    renderWorkspace()
    await user.click(await screen.findByRole('button', { name: 'Connect GitHub' }))
    await waitFor(() => expect(popup.location.href).toContain('github.com/login/oauth/authorize'))
    sendPopupMessage(popup, handoffMessage())

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Handoff rejected',
    )
    expect(screen.queryByText(/connected as @/i)).not.toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/github/repositories'))).toBe(false)
  })

  it('surfaces disconnect API errors and keeps the connection visible', async () => {
    mockFetch((url) => {
      if (url.endsWith('/github/connection')) {
        return jsonResponse({ connected: true, github_login: 'octocat' })
      }
      if (url.endsWith('/github/repositories')) return jsonResponse([])
      if (url.endsWith('/github/disconnect')) {
        return jsonResponse({ detail: 'Unavailable' }, 503)
      }
      return jsonResponse({ detail: 'Unexpected test request' }, 500)
    })
    const user = userEvent.setup()
    renderWorkspace()
    await user.click(await screen.findByRole('button', { name: 'Disconnect GitHub' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The service is temporarily unavailable. Please try again later.',
    )
    expect(screen.getByText('Connected as @octocat.')).toBeInTheDocument()
  })
})
