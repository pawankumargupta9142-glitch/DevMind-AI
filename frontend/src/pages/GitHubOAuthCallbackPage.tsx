import { useEffect, useRef, useState } from 'react'
import { GitBranch } from 'lucide-react'
import { getGitHubOAuthCallbackUrl } from '../lib/env'
import {
  getCapturedGitHubOAuthCallbackResult,
  type GitHubOAuthPopupMessage,
} from '../lib/githubOAuthCallback'

type CallbackView = {
  title: string
  description: string
  isError?: boolean
}

const initialView: CallbackView = {
  title: 'Completing GitHub connection',
  description: 'Sending a one-time handoff to the DevMind window that opened this page.',
}

export default function GitHubOAuthCallbackPage() {
  const [view, setView] = useState(initialView)
  const hasDispatched = useRef(false)

  useEffect(() => {
    if (hasDispatched.current) return
    hasDispatched.current = true
    const updateView = (nextView: CallbackView) => {
      window.queueMicrotask(() => setView(nextView))
    }

    const result = getCapturedGitHubOAuthCallbackResult()
    if (!result || result.kind === 'invalid') {
      updateView({
        title: 'Unable to complete GitHub connection',
        description: 'The callback did not contain a valid one-time result. Return to DevMind and try again.',
        isError: true,
      })
      return
    }

    let targetOrigin: string
    try {
      const callbackUrl = new URL(getGitHubOAuthCallbackUrl())
      targetOrigin = callbackUrl.origin
      if (
        window.location.origin !== targetOrigin ||
        window.location.pathname !== callbackUrl.pathname
      ) {
        throw new Error('Callback URL does not match the configured frontend origin.')
      }
    } catch {
      updateView({
        title: 'Unable to complete GitHub connection',
        description: 'This callback is not on the configured DevMind origin.',
        isError: true,
      })
      return
    }

    const opener = window.opener
    if (!opener || opener.closed) {
      updateView({
        title: 'DevMind window unavailable',
        description: 'Return to DevMind and start GitHub connection again from the Repositories page.',
        isError: true,
      })
      return
    }

    let message: GitHubOAuthPopupMessage
    if (result.kind === 'handoff') {
      message = {
        type: 'devmind.github.oauth.result.v1',
        result: 'handoff',
        handoffCode: result.handoffCode,
      }
    } else {
      message = {
        type: 'devmind.github.oauth.result.v1',
        result: result.kind,
      }
    }

    try {
      opener.postMessage(message, targetOrigin)
      updateView(
        result.kind === 'handoff'
          ? {
              title: 'GitHub connection ready',
              description: 'The secure handoff was sent to DevMind. This window will close when the connection is confirmed.',
            }
          : result.kind === 'denied'
            ? {
                title: 'GitHub connection cancelled',
                description: 'Authorization was declined. You can close this window and try again at any time.',
              }
            : {
                title: 'GitHub connection could not be completed',
                description: 'No GitHub connection was created. Close this window and try again from DevMind.',
                isError: true,
              },
      )
    } catch {
      updateView({
        title: 'Unable to contact DevMind',
        description: 'The secure handoff could not be delivered. Return to DevMind and try again.',
        isError: true,
      })
    }
  }, [])

  return (
    <main className="oauth-callback-shell">
      <section aria-live="polite" className="oauth-callback-card" role={view.isError ? 'alert' : 'status'}>
        <span aria-hidden="true" className="oauth-callback-icon">
          <GitBranch size={21} />
        </span>
        <h1>{view.title}</h1>
        <p>{view.description}</p>
        <button
          className="button-secondary"
          onClick={() => window.close()}
          type="button"
        >
          Close this window
        </button>
      </section>
    </main>
  )
}
