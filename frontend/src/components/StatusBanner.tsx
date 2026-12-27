import { Info } from 'lucide-react'
import type { ReactNode } from 'react'

type StatusBannerProps = {
  children: ReactNode
}

export default function StatusBanner({ children }: StatusBannerProps) {
  return (
    <div className="status-banner" role="status">
      <Info aria-hidden="true" size={15} />
      <div>{children}</div>
    </div>
  )
}
