import { BrainCircuit } from 'lucide-react'
import { Link } from 'react-router-dom'

type BrandProps = {
  linked?: boolean
}

export default function Brand({ linked = true }: BrandProps) {
  const contents = (
    <>
      <span className="brand-mark" aria-hidden="true">
        <BrainCircuit size={19} strokeWidth={1.8} />
      </span>
      <span className="brand-wordmark">
        DevMind <span>AI</span>
      </span>
    </>
  )

  return linked ? (
    <Link aria-label="DevMind AI home" className="brand" to="/">
      {contents}
    </Link>
  ) : (
    <div aria-label="DevMind AI" className="brand">
      {contents}
    </div>
  )
}
