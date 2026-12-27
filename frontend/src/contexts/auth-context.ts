import { createContext } from 'react'
import type { AuthUser } from '../types'

export type AuthContextValue = {
  accessToken: string | null
  user: AuthUser | null
  isLoading: boolean
  login: (email: string, password: string) => Promise<void>
  logout: () => void
}

export const AuthContext = createContext<AuthContextValue | null>(null)
