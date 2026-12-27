export type GitHubOAuthCallbackResult =
  | { kind: 'handoff'; handoffCode: string }
  | { kind: 'denied' }
  | { kind: 'error' }
  | { kind: 'invalid' }

export type GitHubOAuthPopupMessage =
  | { type: 'devmind.github.oauth.result.v1'; result: 'handoff'; handoffCode: string }
  | { type: 'devmind.github.oauth.result.v1'; result: 'denied' | 'error' }

let capturedResult: GitHubOAuthCallbackResult | null = null

export function captureGitHubOAuthCallbackResult(): GitHubOAuthCallbackResult | null {
  if (window.location.pathname !== '/github/callback') return null

  const fragment = window.location.hash
  if (fragment) {
    window.history.replaceState(
      window.history.state,
      '',
      `${window.location.pathname}${window.location.search}`,
    )
  }

  const params = new URLSearchParams(fragment.startsWith('#') ? fragment.slice(1) : fragment)
  const handoffCodes = params.getAll('handoff')
  const results = params.getAll('result')
  if (handoffCodes.length === 1 && results.length === 0 && handoffCodes[0]) {
    capturedResult = { kind: 'handoff', handoffCode: handoffCodes[0] }
  } else if (handoffCodes.length === 0 && results.length === 1) {
    capturedResult =
      results[0] === 'denied'
        ? { kind: 'denied' }
        : results[0] === 'error'
          ? { kind: 'error' }
          : { kind: 'invalid' }
  } else {
    capturedResult = { kind: 'invalid' }
  }
  return capturedResult
}

export function getCapturedGitHubOAuthCallbackResult():
  | GitHubOAuthCallbackResult
  | null {
  return capturedResult
}

export function isGitHubOAuthPopupMessage(
  value: unknown,
): value is GitHubOAuthPopupMessage {
  if (typeof value !== 'object' || value === null) return false
  const message = value as Record<string, unknown>
  if (message.type !== 'devmind.github.oauth.result.v1') return false
  if (message.result === 'handoff') {
    return (
      typeof message.handoffCode === 'string' &&
      message.handoffCode.length >= 32 &&
      Object.keys(message).length === 3
    )
  }
  return (
    (message.result === 'denied' || message.result === 'error') &&
    Object.keys(message).length === 2
  )
}

export function isExpectedGitHubOAuthMessage(
  event: MessageEvent<unknown>,
  expectedOrigin: string,
  expectedPopup: Window | null,
): event is MessageEvent<GitHubOAuthPopupMessage> {
  return (
    event.origin === expectedOrigin &&
    expectedPopup !== null &&
    event.source === expectedPopup &&
    isGitHubOAuthPopupMessage(event.data)
  )
}
