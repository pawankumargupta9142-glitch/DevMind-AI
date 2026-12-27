import { Outlet } from 'react-router-dom'
import Brand from '../components/Brand'

export default function AuthLayout() {
  return (
    <main className="auth-shell">
      <div>
        <div className="auth-brand">
          <Brand />
        </div>
        <Outlet />
      </div>
    </main>
  )
}
