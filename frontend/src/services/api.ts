import { getApiBaseUrl } from '../lib/env'
import type {
  AccessTokenResponse,
  ApiConfiguration,
  AuthUser,
  LoginRequest,
  RegisterRequest,
  RegisterResponse,
  GitHubConnectResponse,
  GitHubConnectionStatus,
  GitHubDisconnectResponse,
  GitHubOAuthExchangeResponse,
  GitHubRepository,
  RepositoryTreeResponse,
  RepositoryFileResponse,
  RepositoryAnalysisResponse,
  AnalysisFinding,
  CodeFixRequest,
  CodeDiffPreviewResponse,
  CodeFixApprovalResponse,
} from '../types'

export const apiConfiguration: ApiConfiguration = {
  get baseUrl() {
    return getApiBaseUrl()
  },
}

const authBase = '/api/v1/auth'

export class ApiError extends Error {
  readonly status?: number

  constructor(message: string, status?: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function errorMessage(status: number, payload: unknown, path: string): string {
  if (status === 401 && path === `${authBase}/login`) return 'Invalid email or password.'
  if (status === 401) return 'Your sign-in could not be verified. Please sign in again.'
  if (status === 409) return 'An account with this email already exists.'
  if (status === 422) return 'Please check the email and password requirements.'
  if (status >= 500) return 'The service is temporarily unavailable. Please try again later.'

  if (isRecord(payload) && typeof payload.detail === 'string') {
    return payload.detail
  }
  return 'The request could not be completed.'
}

async function requestJson<T>(
  path: string,
  options: {
    method: 'GET' | 'POST' | 'DELETE'
    body?: unknown
    accessToken?: string
  },
  isExpectedResponse: (value: unknown) => value is T,
): Promise<T> {
  if (!apiConfiguration.baseUrl) {
    throw new ApiError('API base URL is not configured. Set VITE_API_BASE_URL and restart the frontend.')
  }

  const headers = new Headers({ Accept: 'application/json' })
  if (options.body !== undefined) headers.set('Content-Type', 'application/json')
  if (options.accessToken) headers.set('Authorization', `Bearer ${options.accessToken}`)

  let response: Response
  try {
    response = await fetch(`${apiConfiguration.baseUrl}${path}`, {
      method: options.method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    })
  } catch {
    throw new ApiError('Unable to reach the service. Check your connection and try again.')
  }

  let payload: unknown
  try {
    payload = await response.json()
  } catch {
    if (!response.ok) {
      throw new ApiError(errorMessage(response.status, null, path), response.status)
    }
    throw new ApiError('The service returned an invalid response.', response.status)
  }

  if (!response.ok) {
    throw new ApiError(errorMessage(response.status, payload, path), response.status)
  }
  if (!isExpectedResponse(payload)) {
    throw new ApiError('The service returned an unexpected response.', response.status)
  }
  return payload
}

function isAuthUser(value: unknown): value is AuthUser {
  return (
    isRecord(value) &&
    typeof value.id === 'string' &&
    typeof value.email === 'string'
  )
}

function isAccessTokenResponse(value: unknown): value is AccessTokenResponse {
  return (
    isRecord(value) &&
    typeof value.access_token === 'string' &&
    value.access_token.length > 0 &&
    value.token_type === 'bearer'
  )
}

function isGitHubConnectResponse(value: unknown): value is GitHubConnectResponse {
  if (
    !isRecord(value) ||
    typeof value.authorization_url !== 'string' ||
    typeof value.state !== 'string' ||
    value.state.length === 0
  ) {
    return false
  }

  try {
    const authorizationUrl = new URL(value.authorization_url)
    return (
      authorizationUrl.protocol === 'https:' &&
      authorizationUrl.hostname === 'github.com' &&
      authorizationUrl.pathname === '/login/oauth/authorize' &&
      authorizationUrl.searchParams.get('state') === value.state
    )
  } catch {
    return false
  }
}

function isGitHubConnectionStatus(value: unknown): value is GitHubConnectionStatus {
  return (
    isRecord(value) &&
    typeof value.connected === 'boolean' &&
    (typeof value.github_login === 'string' || value.github_login === null) &&
    (value.connected ? typeof value.github_login === 'string' : value.github_login === null)
  )
}

function isGitHubOAuthExchangeResponse(
  value: unknown,
): value is GitHubOAuthExchangeResponse {
  return (
    isRecord(value) &&
    value.connected === true &&
    typeof value.github_login === 'string'
  )
}

function isGitHubDisconnectResponse(value: unknown): value is GitHubDisconnectResponse {
  return (
    isRecord(value) &&
    value.disconnected === true &&
    typeof value.token_revoked === 'boolean'
  )
}

function isGitHubRepository(value: unknown): value is GitHubRepository {
  if (!(
    isRecord(value) &&
    typeof value.id === 'string' &&
    typeof value.github_repository_id === 'number' &&
    typeof value.full_name === 'string' &&
    typeof value.name === 'string' &&
    typeof value.html_url === 'string' &&
    typeof value.is_private === 'boolean' &&
    (typeof value.description === 'string' || value.description === null) &&
    typeof value.default_branch === 'string' &&
    (typeof value.language === 'string' || value.language === null) &&
    (typeof value.github_updated_at === 'string' || value.github_updated_at === null)
  )) {
    return false
  }
  try {
    const repositoryUrl = new URL(value.html_url)
    return repositoryUrl.protocol === 'https:' && repositoryUrl.hostname === 'github.com'
  } catch {
    return false
  }
}

function isGitHubRepositoryList(value: unknown): value is GitHubRepository[] {
  return Array.isArray(value) && value.every(isGitHubRepository)
}

export function registerUser(payload: RegisterRequest): Promise<RegisterResponse> {
  return requestJson(`${authBase}/register`, {
    method: 'POST',
    body: payload,
  }, isAuthUser)
}

export function loginUser(payload: LoginRequest): Promise<AccessTokenResponse> {
  return requestJson(`${authBase}/login`, {
    method: 'POST',
    body: payload,
  }, isAccessTokenResponse)
}

export function getCurrentUser(accessToken: string): Promise<AuthUser> {
  return requestJson('/api/v1/users/me', {
    method: 'GET',
    accessToken,
  }, isAuthUser).catch((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) {
      throw new ApiError('Your sign-in could not be verified. Please sign in again.', 401)
    }
    throw error
  })
}

export function connectGitHub(accessToken: string): Promise<GitHubConnectResponse> {
  return requestJson('/api/v1/github/connect', {
    method: 'POST',
    accessToken,
  }, isGitHubConnectResponse)
}

export function exchangeGitHubOAuthHandoff(
  accessToken: string,
  handoffCode: string,
): Promise<GitHubOAuthExchangeResponse> {
  return requestJson('/api/v1/github/oauth/exchange', {
    method: 'POST',
    body: { handoff_code: handoffCode },
    accessToken,
  }, isGitHubOAuthExchangeResponse)
}

export function getGitHubConnection(
  accessToken: string,
): Promise<GitHubConnectionStatus> {
  return requestJson('/api/v1/github/connection', {
    method: 'GET',
    accessToken,
  }, isGitHubConnectionStatus)
}

export function listGitHubRepositories(
  accessToken: string,
): Promise<GitHubRepository[]> {
  return requestJson('/api/v1/github/repositories', {
    method: 'GET',
    accessToken,
  }, isGitHubRepositoryList)
}

export function disconnectGitHub(
  accessToken: string,
): Promise<GitHubDisconnectResponse> {
  return requestJson('/api/v1/github/disconnect', {
    method: 'DELETE',
    accessToken,
  }, isGitHubDisconnectResponse)
}



function isRepositoryFileEntry(value: unknown): boolean {
  return isRecord(value) &&
    typeof value.path === 'string' &&
    typeof value.size === 'number'
}

function isRepositoryTreeResponse(value: unknown): value is RepositoryTreeResponse {
  return isRecord(value) &&
    typeof value.repository_id === 'string' &&
    Array.isArray(value.files) &&
    value.files.every(isRepositoryFileEntry)
}

function isRepositoryFileResponse(value: unknown): value is RepositoryFileResponse {
  return isRecord(value) &&
    typeof value.repository_id === 'string' &&
    typeof value.path === 'string' &&
    typeof value.content === 'string'
}

function isAnalysisFinding(value: unknown): value is AnalysisFinding {
  return isRecord(value) &&
    typeof value.title === 'string' &&
    ['critical', 'high', 'medium', 'low', 'info'].includes(String(value.severity)) &&
    typeof value.description === 'string' &&
    (typeof value.file_path === 'string' || value.file_path === null) &&
    (typeof value.line_number === 'number' || value.line_number === null) &&
    (typeof value.evidence === 'string' || value.evidence === null) &&
    typeof value.recommendation === 'string' &&
    typeof value.confidence === 'number'
}

function isRepositoryAnalysisResponse(value: unknown): value is RepositoryAnalysisResponse {
  if (!isRecord(value)) return false
  const findingLists = [
    value.bugs,
    value.security_issues,
    value.performance_issues,
    value.code_quality,
  ]
  return typeof value.repository_id === 'string' &&
    typeof value.project_summary === 'string' &&
    Array.isArray(value.technologies) &&
    value.technologies.every((item) => typeof item === 'string') &&
    findingLists.every((items) => Array.isArray(items) && items.every(isAnalysisFinding)) &&
    Array.isArray(value.recommendations) &&
    value.recommendations.every((item) =>
      isRecord(item) &&
      typeof item.title === 'string' &&
      ['high', 'medium', 'low'].includes(String(item.priority)) &&
      typeof item.description === 'string'
    ) &&
    typeof value.overall_score === 'number' &&
    typeof value.files_analyzed === 'number' &&
    typeof value.files_omitted === 'number' &&
    Array.isArray(value.omitted_files) &&
    value.omitted_files.every((item) => typeof item === 'string')
}

function isCodeDiffPreviewResponse(value: unknown): value is CodeDiffPreviewResponse {
  return isRecord(value) &&
    typeof value.preview_id === 'string' &&
    typeof value.repository_id === 'string' &&
    typeof value.branch === 'string' &&
    typeof value.file_path === 'string' &&
    typeof value.related_finding_title === 'string' &&
    typeof value.original_code === 'string' &&
    typeof value.suggested_code === 'string' &&
    typeof value.explanation === 'string' &&
    typeof value.diff === 'string' &&
    Array.isArray(value.added_lines) &&
    Array.isArray(value.removed_lines) &&
    Array.isArray(value.related_files) &&
    Array.isArray(value.omitted_related_files) &&
    Array.isArray(value.context_warnings) &&
    value.status === 'pending' &&
    typeof value.created_at === 'string' &&
    typeof value.expires_at === 'string'
}

function isCodeFixApprovalResponse(value: unknown): value is CodeFixApprovalResponse {
  return isRecord(value) &&
    typeof value.preview_id === 'string' &&
    typeof value.repository_id === 'string' &&
    typeof value.file_path === 'string' &&
    value.status === 'approved' &&
    typeof value.commit_sha === 'string' &&
    typeof value.branch === 'string'
}

export function getRepository(
  accessToken: string,
  repositoryId: string,
): Promise<GitHubRepository> {
  return requestJson(`/api/v1/repositories/${encodeURIComponent(repositoryId)}`, {
    method: 'GET',
    accessToken,
  }, isGitHubRepository)
}

export function getRepositoryTree(
  accessToken: string,
  repositoryId: string,
): Promise<RepositoryTreeResponse> {
  return requestJson(`/api/v1/repositories/${encodeURIComponent(repositoryId)}/tree`, {
    method: 'GET',
    accessToken,
  }, isRepositoryTreeResponse)
}

export function getRepositoryReadme(
  accessToken: string,
  repositoryId: string,
): Promise<RepositoryFileResponse> {
  return requestJson(`/api/v1/repositories/${encodeURIComponent(repositoryId)}/readme`, {
    method: 'GET',
    accessToken,
  }, isRepositoryFileResponse)
}

export function getRepositoryFile(
  accessToken: string,
  repositoryId: string,
  filePath: string,
): Promise<RepositoryFileResponse> {
  const query = new URLSearchParams({ path: filePath })
  return requestJson(
    `/api/v1/repositories/${encodeURIComponent(repositoryId)}/files/content?${query.toString()}`,
    { method: 'GET', accessToken },
    isRepositoryFileResponse,
  )
}

export function analyzeRepository(
  accessToken: string,
  repositoryId: string,
  maxFiles = 25,
): Promise<RepositoryAnalysisResponse> {
  return requestJson(`/api/v1/repositories/${encodeURIComponent(repositoryId)}/analyze`, {
    method: 'POST',
    body: { max_files: maxFiles },
    accessToken,
  }, isRepositoryAnalysisResponse)
}

export function createCodeFixPreview(
  accessToken: string,
  repositoryId: string,
  payload: CodeFixRequest,
): Promise<CodeDiffPreviewResponse> {
  return requestJson(
    `/api/v1/repositories/${encodeURIComponent(repositoryId)}/fix-code/preview`,
    { method: 'POST', body: payload, accessToken },
    isCodeDiffPreviewResponse,
  )
}

export function approveCodeFixPreview(
  accessToken: string,
  repositoryId: string,
  previewId: string,
  commitMessage: string,
): Promise<CodeFixApprovalResponse> {
  return requestJson(
    `/api/v1/repositories/${encodeURIComponent(repositoryId)}/fix-code/previews/${encodeURIComponent(previewId)}/approve`,
    {
      method: 'POST',
      body: { commit_message: commitMessage },
      accessToken,
    },
    isCodeFixApprovalResponse,
  )
}
