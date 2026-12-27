import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { LoadingState } from './StatePanel'
import { useAuth } from '../hooks/useAuth'

export function ProtectedRoute() {
  const { user, isLoading } = useAuth()
  const location = useLocation()

  if (isLoading) {
    return <LoadingState title="Signing you in" description="Loading your account profile." />
  }
  if (!user) {
    return (
      <Navigate
        replace
        state={{
          from: {
            pathname: location.pathname,
            search: location.search,
            hash: location.hash,
          },
        }}
        to="/login"
      />
    )
  }
  return <Outlet />
}

export function GuestRoute() {
  const { user } = useAuth()
  return user ? <Navigate replace to="/dashboard" /> : <Outlet />
}
