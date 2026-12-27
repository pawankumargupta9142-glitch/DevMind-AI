import { useState } from 'react'
import {
  Bell,
  ChevronDown,
  Code2,
  FolderGit2,
  LayoutDashboard,
  Menu,
  Settings,
  Sparkles,
  LogOut,
  X,
} from 'lucide-react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import Brand from '../components/Brand'
import { useAuth } from '../hooks/useAuth'

const navigation = [
  { label: 'Overview', to: '/dashboard', icon: LayoutDashboard },
  { label: 'Repositories', to: '/repositories', icon: FolderGit2 },
  { label: 'Settings', to: '/settings', icon: Settings },
]

const pageNames: Record<string, string> = {
  '/dashboard': 'Overview',
  '/repositories': 'Repositories',
  '/settings': 'Settings',
}

export default function AppLayout() {
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const { user, logout } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const currentPage = pageNames[location.pathname] ?? 'Workspace'

  function handleLogout() {
    logout()
    navigate('/login', { replace: true })
  }

  return (
    <div className="app-shell">
      {sidebarOpen && (
        <button
          aria-label="Close navigation"
          className="mobile-backdrop"
          onClick={() => setSidebarOpen(false)}
          type="button"
        />
      )}
      <aside className={`sidebar${sidebarOpen ? ' sidebar-open' : ''}`}>
        <Brand />
        <div className="workspace-switcher">
          <span className="workspace-avatar" aria-hidden="true">
            <Code2 size={16} />
          </span>
          <span className="workspace-meta">
            <strong>Personal workspace</strong>
            <span>Preview environment</span>
          </span>
          <ChevronDown aria-hidden="true" color="#727e94" size={14} />
        </div>

        <p className="nav-section-label">Workspace</p>
        <nav aria-label="Workspace navigation" className="sidebar-nav">
          {navigation.map(({ label, to, icon: Icon }) => (
            <NavLink
              key={to}
              className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}
              onClick={() => setSidebarOpen(false)}
              to={to}
            >
              <Icon aria-hidden="true" size={16} strokeWidth={1.8} />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>

        <div className="sidebar-bottom">
          <div className="integration-card">
            <div className="integration-card-head">
              <Sparkles aria-hidden="true" size={14} />
              GitHub connection
            </div>
            <p>Connect an account and manage repository access from the Repositories page.</p>
            <NavLink className="coming-soon" to="/repositories">Manage GitHub</NavLink>
          </div>
          <div className="sidebar-user">
            <span className="user-avatar" aria-hidden="true">
              <Code2 size={14} />
            </span>
            <span className="workspace-meta">
              <strong>{user?.email ?? 'Account'}</strong>
              <span>Signed in</span>
            </span>
            <button aria-label="Sign out" className="icon-button" onClick={handleLogout} type="button">
              <LogOut size={15} />
            </button>
          </div>
        </div>
      </aside>

      <div className="main-shell">
        <header className="topbar">
          <div className="topbar-left">
            <button
              aria-label={sidebarOpen ? 'Close navigation' : 'Open navigation'}
              className="icon-button mobile-menu-button"
              onClick={() => setSidebarOpen((open) => !open)}
              type="button"
            >
              {sidebarOpen ? <X size={18} /> : <Menu size={18} />}
            </button>
            <span>Workspace</span>
            <span aria-hidden="true">/</span>
            <strong>{currentPage}</strong>
          </div>
          <div className="topbar-actions">
            <button aria-label="Notifications (not connected)" className="icon-button" type="button">
              <Bell size={16} />
            </button>
            <div className="topbar-user">
              <span className="user-avatar" aria-hidden="true">
                <Code2 size={13} />
              </span>
              <span className="topbar-user-meta">
                <strong>{user?.email ?? 'Account'}</strong>
                <span>Signed in</span>
              </span>
            </div>
          </div>
        </header>
        <main className="main-content">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
