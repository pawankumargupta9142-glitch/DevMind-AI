import { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  ArrowRight,
  FolderGit2,
  GitBranch,
  RefreshCw,
  ScanSearch,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import PageHeader from '../components/PageHeader'
import { EmptyState, LoadingState } from '../components/StatePanel'
import StatusBanner from '../components/StatusBanner'
import { useAuth } from '../hooks/useAuth'
import {
  getGitHubConnection,
  listGitHubRepositories,
} from '../services/api'
import type {
  GitHubConnectionStatus,
  GitHubRepository,
} from '../types'

function errorText(error: unknown): string {
  return error instanceof Error
    ? error.message
    : 'Unable to load dashboard data.'
}

export default function DashboardPage() {
  const { accessToken, user } = useAuth()

  const [connection, setConnection] =
    useState<GitHubConnectionStatus | null>(null)
  const [repositories, setRepositories] =
    useState<GitHubRepository[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState('')

  const loadDashboard = useCallback(async () => {
    if (!accessToken) {
      throw new Error('Please sign in again to load your dashboard.')
    }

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

    async function load() {
      setIsLoading(true)
      setError('')

      try {
        await loadDashboard()
      } catch (loadError) {
        if (active) setError(errorText(loadError))
      } finally {
        if (active) setIsLoading(false)
      }
    }

    void load()

    return () => {
      active = false
    }
  }, [loadDashboard])

  async function handleRefresh() {
    setIsLoading(true)
    setError('')

    try {
      await loadDashboard()
    } catch (refreshError) {
      setError(errorText(refreshError))
    } finally {
      setIsLoading(false)
    }
  }

  const metrics = [
    {
      label: 'Repositories',
      value: isLoading ? '…' : String(repositories.length),
      note: 'Live GitHub repository count',
      icon: FolderGit2,
    },
    {
      label: 'GitHub connection',
      value: isLoading
        ? '…'
        : connection?.connected
          ? 'Connected'
          : 'Not connected',
      note: connection?.connected
        ? `Account: @${connection.github_login}`
        : 'Connect GitHub to import projects',
      icon: GitBranch,
    },
    {
      label: 'Analysis reports',
      value: '—',
      note: 'Analysis history is not available yet',
      icon: ScanSearch,
    },
  ]

  return (
    <>
      <PageHeader
        description={`Welcome${user?.email ? `, ${user.email}` : ''}. Your project overview and GitHub connection.`}
        eyebrow="Workspace overview"
        title="Good to see you."
        action={
          <button
            className="button-secondary"
            disabled={isLoading}
            onClick={() => void handleRefresh()}
            type="button"
          >
            <RefreshCw aria-hidden="true" size={14} />
            Refresh
          </button>
        }
      />

      {connection?.connected && (
        <StatusBanner>
          <strong>GitHub connected.</strong> Repository information is loaded from your account.
        </StatusBanner>
      )}

      {error && (
        <div className="github-error" role="alert">
          <span>{error}</span>
          <button
            className="github-dismiss"
            onClick={() => setError('')}
            type="button"
          >
            Dismiss
          </button>
        </div>
      )}

      <section
        aria-label="Workspace overview metrics"
        className="metric-grid"
      >
        {metrics.map(({ label, value, note, icon: Icon }) => (
          <article className="metric-card" key={label}>
            <div className="metric-heading">
              <span>{label}</span>
              <span className="metric-icon">
                <Icon aria-hidden="true" size={15} />
              </span>
            </div>
            <div className="metric-value">{value}</div>
            <p className="metric-note">{note}</p>
          </article>
        ))}
      </section>

      <section aria-labelledby="activity-title" className="panel">
        <div className="panel-heading">
          <div>
            <h2 id="activity-title">Your repositories</h2>
            <p>Repositories available through your GitHub connection.</p>
          </div>
          <Activity aria-hidden="true" color="#858fa4" size={16} />
        </div>

        {isLoading ? (
          <LoadingState
            title="Loading your workspace"
            description="Fetching your GitHub connection and repositories."
          />
        ) : !error && !connection?.connected ? (
          <EmptyState
            title="Connect your GitHub account"
            description="Authorize GitHub to see your repositories and start analysing your code."
            action={
              <Link className="button-secondary" to="/repositories">
                Connect GitHub <ArrowRight aria-hidden="true" size={13} />
              </Link>
            }
          />
        ) : !error && repositories.length === 0 ? (
          <EmptyState
            title="No repositories found"
            description="Your GitHub account is connected, but no accessible repositories were returned."
            action={
              <Link className="button-secondary" to="/repositories">
                View repositories <ArrowRight aria-hidden="true" size={13} />
              </Link>
            }
          />
        ) : !error ? (
          <div className="repository-list">
            {repositories.slice(0, 5).map((repository) => (
              <article className="repository-row" key={repository.id}>
                <div aria-hidden="true" className="repository-icon">
                  <GitBranch size={15} />
                </div>
                <div className="repository-details">
                  <Link to={`/workspace/${repository.id}`}>
                    {repository.full_name}
                    <ArrowRight aria-hidden="true" size={13} />
                  </Link>
                  <p>{repository.description || 'No description provided.'}</p>
                </div>
                <span className="repository-language">
                  {repository.language || '—'}
                </span>
              </article>
            ))}

            <div style={{ padding: '16px 0 4px' }}>
              <Link className="button-secondary" to="/repositories">
                View all repositories <ArrowRight aria-hidden="true" size={13} />
              </Link>
            </div>
          </div>
        ) : (
          <EmptyState
            title="Dashboard data could not be loaded"
            description="Check your connection and try refreshing the dashboard."
            action={
              <button
                className="button-secondary"
                onClick={() => void handleRefresh()}
                type="button"
              >
                Retry
              </button>
            }
          />
        )}
      </section>
    </>
  )
}
