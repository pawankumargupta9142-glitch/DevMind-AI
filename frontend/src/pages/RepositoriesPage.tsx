import { Link } from 'react-router-dom'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ArrowUpRight,
  GitBranch,
  LockKeyhole,
  Plus,
  RefreshCw,
  Unplug,
} from 'lucide-react'
import PageHeader from '../components/PageHeader'
import { EmptyState, LoadingState } from '../components/StatePanel'
import StatusBanner from '../components/StatusBanner'
import { useAuth } from '../hooks/useAuth'
import { getGitHubOAuthCallbackUrl } from '../lib/env'
import {
  isExpectedGitHubOAuthMessage,
} from '../lib/githubOAuthCallback'
import {
  connectGitHub,
  disconnectGitHub,
  exchangeGitHubOAuthHandoff,
  getGitHubConnection,
  listGitHubRepositories,
} from '../services/api'
import type { GitHubConnectionStatus, GitHubRepository } from '../types'

type PopupFlow = 'idle' | 'connecting' | 'waiting' | 'redeeming'

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : 'The GitHub request could not be completed.'
}

export default function RepositoriesPage() {
  const { accessToken } = useAuth()
  const [connection, setConnection] = useState<GitHubConnectionStatus | null>(null)
  const [repositories, setRepositories] = useState<GitHubRepository[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const [isDisconnecting, setIsDisconnecting] = useState(false)
  const [popupFlow, setPopupFlow] = useState<PopupFlow>('idle')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const popupRef = useRef<Window | null>(null)
  const closePollRef = useRef<number | null>(null)

  const stopPopupPolling = useCallback(() => {
    if (closePollRef.current !== null) {
      window.clearInterval(closePollRef.current)
      closePollRef.current = null
    }
  }, [])

  const closePopup = useCallback((expectedPopup?: Window) => {
    const popup = popupRef.current
    if (!popup || (expectedPopup && popup !== expectedPopup)) return
    stopPopupPolling()
    popupRef.current = null
    try {
      if (!popup.closed) popup.close()
    } catch {
      // The browser may already have discarded the popup browsing context.
    }
  }, [stopPopupPolling])

  const refreshGitHubData = useCallback(async () => {
    if (!accessToken) throw new Error('Your sign-in is no longer available. Sign in again.')
    const status = await getGitHubConnection(accessToken)
    setConnection(status)
    if (!status.connected) {
      setRepositories([])
      return
    }
    const items = await listGitHubRepositories(accessToken)
    setRepositories(items)
  }, [accessToken])

  useEffect(() => {
    let active = true
    void (async () => {
      try {
        if (!accessToken) throw new Error('Your sign-in is no longer available. Sign in again.')
        const status = await getGitHubConnection(accessToken)
        if (!active) return
        setConnection(status)
        if (!status.connected) {
          setRepositories([])
          return
        }
        const items = await listGitHubRepositories(accessToken)
        if (active) setRepositories(items)
      } catch (loadError) {
        if (active) setError(errorText(loadError))
      } finally {
        if (active) setIsLoading(false)
      }
    })()
    return () => {
      active = false
    }
  }, [accessToken])

  const handlePopupMessage = useCallback((event: MessageEvent<unknown>) => {
    const popup = popupRef.current
    let expectedOrigin: string
    try {
      expectedOrigin = new URL(getGitHubOAuthCallbackUrl()).origin
    } catch {
      return
    }
    if (!isExpectedGitHubOAuthMessage(event, expectedOrigin, popup)) return

    const message = event.data
    closePopup(popup ?? undefined)
    if (message.result === 'denied') {
      setPopupFlow('idle')
      setNotice('GitHub authorization was cancelled. No connection was changed.')
      return
    }
    if (message.result === 'error') {
      setPopupFlow('idle')
      setError('GitHub could not complete authorization. No connection was changed.')
      return
    }

    if (!('handoffCode' in message)) return
    setPopupFlow('redeeming')
    setError('')
    setNotice('')
    void (async () => {
      try {
        if (!accessToken) throw new Error('Your sign-in is no longer available. Sign in again.')
        const redeemed = await exchangeGitHubOAuthHandoff(accessToken, message.handoffCode)
        if (!redeemed.connected) throw new Error('GitHub did not confirm the connection.')
        await refreshGitHubData()
        setNotice(`Connected to GitHub as @${redeemed.github_login}.`)
      } catch (redeemError) {
        setError(errorText(redeemError))
      } finally {
        setPopupFlow('idle')
      }
    })()
  }, [accessToken, closePopup, refreshGitHubData])

  useEffect(() => {
    window.addEventListener('message', handlePopupMessage)
    return () => window.removeEventListener('message', handlePopupMessage)
  }, [handlePopupMessage])

  useEffect(() => () => {
    closePopup()
  }, [closePopup])

  async function handleConnect() {
    setError('')
    setNotice('')
    let popup: Window | null = null
    try {
      getGitHubOAuthCallbackUrl()
      popup = window.open('about:blank', 'devmind-github-oauth', 'popup,width=620,height=760')
    } catch {
      setError('The GitHub OAuth callback URL is not configured correctly.')
      return
    }
    if (!popup) {
      setError('The GitHub window was blocked. Allow popups for this site and try again.')
      return
    }

    popupRef.current = popup
    setPopupFlow('connecting')
    closePollRef.current = window.setInterval(() => {
      if (popupRef.current === popup && popup.closed) {
        stopPopupPolling()
        popupRef.current = null
        setPopupFlow('idle')
        setNotice('GitHub connection was cancelled because the popup was closed.')
      }
    }, 300)

    try {
      if (!accessToken) throw new Error('Your sign-in is no longer available. Sign in again.')
      const response = await connectGitHub(accessToken)
      if (popupRef.current !== popup || popup.closed) return
      const authorizationUrl = new URL(response.authorization_url)
      if (
        authorizationUrl.protocol !== 'https:' ||
        authorizationUrl.hostname !== 'github.com' ||
        authorizationUrl.pathname !== '/login/oauth/authorize' ||
        authorizationUrl.searchParams.get('state') !== response.state
      ) {
        throw new Error('The service returned an invalid GitHub authorization URL.')
      }
      popup.location.href = authorizationUrl.href
      setPopupFlow('waiting')
    } catch (connectError) {
      closePopup(popup)
      setPopupFlow('idle')
      setError(errorText(connectError))
    }
  }

  async function handleDisconnect() {
    setIsDisconnecting(true)
    setError('')
    setNotice('')
    try {
      if (!accessToken) throw new Error('Your sign-in is no longer available. Sign in again.')
      const result = await disconnectGitHub(accessToken)
      if (!result.disconnected) throw new Error('GitHub did not confirm the disconnection.')
      setConnection({ connected: false, github_login: null })
      setRepositories([])
      setNotice(
        result.token_revoked
          ? 'GitHub was disconnected and token revocation was confirmed.'
          : 'DevMind disconnected GitHub, but GitHub token revocation was not confirmed. You may revoke the app from your GitHub settings.',
      )
    } catch (disconnectError) {
      setError(errorText(disconnectError))
    } finally {
      setIsDisconnecting(false)
    }
  }

  const isConnecting = popupFlow !== 'idle'

  return (
    <>
      <PageHeader
        action={
          connection?.connected ? (
            <button
              className="button-secondary"
              disabled={isDisconnecting || isConnecting}
              onClick={() => void handleDisconnect()}
              type="button"
            >
              <Unplug aria-hidden="true" size={14} />
              {isDisconnecting ? 'Disconnecting...' : 'Disconnect GitHub'}
            </button>
          ) : (
            <button
              className="button-primary"
              disabled={isLoading || isConnecting}
              onClick={() => void handleConnect()}
              type="button"
            >
              <Plus aria-hidden="true" size={14} />
              {popupFlow === 'connecting' ? 'Preparing GitHub...' : 'Connect GitHub'}
            </button>
          )
        }
        description="Connect your GitHub account to browse repositories and bring project context into DevMind."
        eyebrow="Your code, in context"
        title="Repositories"
      />
      {connection?.connected && (
        <StatusBanner>
          <strong>Connected as @{connection.github_login}.</strong> DevMind can list repositories available to this GitHub account.
        </StatusBanner>
      )}
      {notice && <p className="github-notice" role="status">{notice}</p>}
      {error && (
        <div className="github-error" role="alert">
          <span>{error}</span>
          <button
            aria-label="Dismiss error"
            className="github-dismiss"
            onClick={() => setError('')}
            type="button"
          >
            Dismiss
          </button>
        </div>
      )}
      {popupFlow === 'waiting' && (
        <p className="github-flow-status" role="status">
          Complete GitHub authorization in the popup. This page will update when you return.
        </p>
      )}
      {popupFlow === 'redeeming' && (
        <p className="github-flow-status" role="status">
          Verifying the one-time GitHub handoff and refreshing repositories...
        </p>
      )}
      <section aria-label="Repository list" className="panel" style={{ marginTop: 20 }}>
        <div className="panel-heading">
          <div>
            <h2>All repositories</h2>
            <p>Repositories accessible to your connected GitHub account.</p>
          </div>
          {connection?.connected ? (
            <button
              aria-label="Refresh repositories"
              className="icon-button"
              disabled={isLoading}
              onClick={() => {
                setIsLoading(true)
                setError('')
                void refreshGitHubData()
                  .catch((refreshError: unknown) => setError(errorText(refreshError)))
                  .finally(() => setIsLoading(false))
              }}
              type="button"
            >
              <RefreshCw aria-hidden="true" size={15} />
            </button>
          ) : (
            <GitBranch aria-hidden="true" color="#858fa4" size={16} />
          )}
        </div>
        {isLoading ? (
          <LoadingState title="Loading repositories" description="Checking your GitHub connection and repository access." />
        ) : !connection?.connected ? (
          <EmptyState
            description="Connect GitHub to securely authorize DevMind and list repositories your account can access."
            title="Connect GitHub to get started"
          />
        ) : repositories.length === 0 ? (
          <EmptyState
            description="The connected GitHub account has no repositories available to this integration."
            title="No repositories found"
          />
        ) : (
          <div className="repository-list">
            {repositories.map((repository) => (
              <article className="repository-row" key={repository.id}>
                <div aria-hidden="true" className="repository-icon">
                  {repository.is_private ? <LockKeyhole size={15} /> : <GitBranch size={15} />}
                </div>
                <div className="repository-details">
                  <Link to={`/workspace/${repository.id}`}>
                    {repository.full_name}
                    <ArrowUpRight aria-hidden="true" size={13} />
                  </Link>
                  <p>{repository.description || 'No description provided.'}</p>
                </div>
                <span className="repository-language">{repository.language || '-'}</span>
              </article>
            ))}
          </div>
        )}
      </section>
    </>
  )
}
