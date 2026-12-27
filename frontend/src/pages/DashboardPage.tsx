import { Activity, ArrowRight, FolderGit2, MessagesSquare, ScanSearch } from 'lucide-react'
import { Link } from 'react-router-dom'
import PageHeader from '../components/PageHeader'
import { EmptyState } from '../components/StatePanel'
import StatusBanner from '../components/StatusBanner'

const metrics = [
  { label: 'Repositories', value: '0', note: 'Connect a repository to get started', icon: FolderGit2 },
  { label: 'Conversations', value: '0', note: 'Project-aware chat is not connected', icon: MessagesSquare },
  { label: 'Analyses', value: '0', note: 'No analysis reports yet', icon: ScanSearch },
]

export default function DashboardPage() {
  return (
    <>
      <PageHeader
        description="A clear starting point for your codebase work."
        eyebrow="Workspace overview"
        title="Good to see you."
      />
      <StatusBanner>
        <strong>Frontend preview:</strong> this workspace is not connected to the backend. Counts and activity are empty UI states, not live account data.
      </StatusBanner>
      <section aria-label="Workspace overview metrics" className="metric-grid">
        {metrics.map(({ label, value, note, icon: Icon }) => (
          <article className="metric-card" key={label}>
            <div className="metric-heading">
              <span>{label}</span>
              <span className="metric-icon"><Icon aria-hidden="true" size={15} /></span>
            </div>
            <div className="metric-value">{value}</div>
            <p className="metric-note">{note}</p>
          </article>
        ))}
      </section>
      <section aria-labelledby="activity-title" className="panel">
        <div className="panel-heading">
          <div>
            <h2 id="activity-title">Recent activity</h2>
            <p>Project events will appear here after API integration.</p>
          </div>
          <Activity aria-hidden="true" color="#858fa4" size={16} />
        </div>
        <EmptyState
          action={
            <Link className="button-secondary" to="/repositories">
              Explore repositories <ArrowRight aria-hidden="true" size={13} />
            </Link>
          }
          description="Connect a repository to begin exploring code with DevMind AI. Repository connection is not available in this UI preview."
          title="Your workspace is ready for its first project"
        />
      </section>
    </>
  )
}
