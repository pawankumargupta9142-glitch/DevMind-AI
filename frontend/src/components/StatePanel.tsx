import { AlertTriangle, FolderOpen, LoaderCircle } from 'lucide-react'
import type { ReactNode } from 'react'

type StatePanelProps = {
  title: string
  description: string
  action?: ReactNode
}

export function EmptyState({ title, description, action }: StatePanelProps) {
  return (
    <div className="empty-state">
      <span className="empty-state-icon" aria-hidden="true">
        <FolderOpen size={20} />
      </span>
      <h3>{title}</h3>
      <p>{description}</p>
      {action}
    </div>
  )
}

export function ErrorState({ title, description, action }: StatePanelProps) {
  return (
    <div className="empty-state" role="alert">
      <span className="empty-state-icon" aria-hidden="true">
        <AlertTriangle size={20} />
      </span>
      <h3>{title}</h3>
      <p>{description}</p>
      {action}
    </div>
  )
}

export function LoadingState({ title, description }: Omit<StatePanelProps, 'action'>) {
  return (
    <div className="empty-state" role="status">
      <span className="empty-state-icon" aria-hidden="true">
        <LoaderCircle className="animate-spin" size={20} />
      </span>
      <h3>{title}</h3>
      <p>{description}</p>
    </div>
  )
}
