export function getApiBaseUrl(): string {
  return import.meta.env.VITE_API_BASE_URL?.replace(/\/+$/, '') ?? ''
}

export function getGitHubOAuthCallbackUrl(): string {
  const callbackUrl =
    import.meta.env.VITE_GITHUB_OAUTH_CALLBACK_URL?.trim() ||
    'http://localhost:5173/github/callback'
  let parsed: URL
  try {
    parsed = new URL(callbackUrl)
  } catch {
    throw new Error('GitHub OAuth callback URL must be an absolute URL.')
  }

  const isLocalHttp =
    parsed.protocol === 'http:' &&
    (parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1')
  if (
    (parsed.protocol !== 'https:' && !isLocalHttp) ||
    parsed.username ||
    parsed.password ||
    parsed.pathname !== '/github/callback' ||
    parsed.search ||
    parsed.hash
  ) {
    throw new Error(
      'GitHub OAuth callback URL must use HTTPS and end at /github/callback (HTTP is allowed for localhost).',
    )
  }
  return parsed.href
}
