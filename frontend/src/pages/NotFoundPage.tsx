import { ArrowLeft } from 'lucide-react'
import { Link } from 'react-router-dom'
import Brand from '../components/Brand'

export default function NotFoundPage() {
  return (
    <main className="not-found">
      <Brand />
      <h1>Page not found</h1>
      <p>The page you requested doesn't exist in this workspace.</p>
      <Link className="button-primary" to="/">
        <ArrowLeft aria-hidden="true" size={14} /> Back to home
      </Link>
    </main>
  )
}
