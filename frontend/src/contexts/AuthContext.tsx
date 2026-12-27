import {
  useCallback,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { getCurrentUser, loginUser } from '../services/api'
import type { AuthUser } from '../types'
import { AuthContext } from './auth-context'

type AuthProviderProps = {
  children: ReactNode
}

export function AuthProvider({ children }: AuthProviderProps) {
  const [accessToken, setAccessToken] = useState<string | null>(null)
  const [user, setUser] = useState<AuthUser | null>(null)
  const [isLoading, setIsLoading] = useState(false)

  const login = useCallback(async (email: string, password: string) => {
    setIsLoading(true)
    setUser(null)
    try {
      const tokenResponse = await loginUser({ email, password })
      setAccessToken(tokenResponse.access_token)
      const currentUser = await getCurrentUser(tokenResponse.access_token)
      setUser(currentUser)
    } catch (error) {
      setAccessToken(null)
      setUser(null)
      throw error
    } finally {
      setIsLoading(false)
    }
  }, [])

  const logout = useCallback(() => {
    setAccessToken(null)
    setUser(null)
  }, [])

  const value = useMemo(
    () => ({ accessToken, user, isLoading, login, logout }),
    [accessToken, user, isLoading, login, logout],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
