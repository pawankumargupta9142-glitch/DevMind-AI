import { Route, Routes, useLocation } from 'react-router-dom'
import AppLayout from './layouts/AppLayout'
import AuthLayout from './layouts/AuthLayout'
import { usePageTitle } from './hooks/usePageTitle'
import { GuestRoute, ProtectedRoute } from './components/RouteGuards'
import DashboardPage from './pages/DashboardPage'
import LandingPage from './pages/LandingPage'
import LoginPage from './pages/LoginPage'
import NotFoundPage from './pages/NotFoundPage'
import RegisterPage from './pages/RegisterPage'
import RepositoriesPage from './pages/RepositoriesPage'
import SettingsPage from './pages/SettingsPage'
import WorkspacePage from './pages/WorkspacePage'
import GitHubOAuthCallbackPage from './pages/GitHubOAuthCallbackPage'

function App() {
  const { pathname } = useLocation()
  usePageTitle(
    {
      '/': 'DevMind AI - Your code, understood',
      '/login': 'Sign in - DevMind AI',
      '/register': 'Create account - DevMind AI',
      '/dashboard': 'Overview - DevMind AI',
      '/repositories': 'Repositories - DevMind AI',
      '/settings': 'Settings - DevMind AI',
      '/github/callback': 'GitHub connection - DevMind AI',
    }[pathname] ?? 'Page not found - DevMind AI',
  )

  return (
    <Routes>
      <Route path="/" element={<LandingPage />} />
      <Route path="/github/callback" element={<GitHubOAuthCallbackPage />} />
      <Route element={<GuestRoute />}>
        <Route element={<AuthLayout />}>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterPage />} />
        </Route>
      </Route>
      <Route element={<ProtectedRoute />}>
        <Route element={<AppLayout />}>
          <Route path="/dashboard" element={<DashboardPage />} />
          <Route path="/repositories" element={<RepositoriesPage />} />
          <Route path="/workspace/:repositoryId" element={<WorkspacePage />} />
          <Route path="/settings" element={<SettingsPage />} />
        </Route>
      </Route>
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

export default App
