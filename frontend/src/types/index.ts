export type ApiConfiguration = {
  baseUrl: string
}

export type AuthUser = {
  id: string
  email: string
}

export type AccessTokenResponse = {
  access_token: string
  token_type: 'bearer'
}

export type RegisterRequest = {
  email: string
  password: string
}

export type LoginRequest = RegisterRequest

export type RegisterResponse = AuthUser

export type GitHubConnectResponse = {
  authorization_url: string
  state: string
}

export type GitHubConnectionStatus = {
  connected: boolean
  github_login: string | null
}

export type GitHubOAuthExchangeResponse = {
  connected: true
  github_login: string
}

export type GitHubDisconnectResponse = {
  disconnected: true
  token_revoked: boolean
}

export type GitHubRepository = {
  id: string
  github_repository_id: number
  full_name: string
  name: string
  html_url: string
  is_private: boolean
  description: string | null
  default_branch: string
  language: string | null
  github_updated_at: string | null
}
