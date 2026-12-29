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

export type RepositoryFileEntry = {
  path: string
  size: number
}

export type RepositoryTreeResponse = {
  repository_id: string
  files: RepositoryFileEntry[]
}

export type RepositoryFileResponse = {
  repository_id: string
  path: string
  content: string
}

export type AnalysisFinding = {
  title: string
  severity: 'critical' | 'high' | 'medium' | 'low' | 'info'
  description: string
  file_path: string | null
  line_number: number | null
  evidence: string | null
  recommendation: string
  confidence: number
}

export type ImprovementRecommendation = {
  title: string
  priority: 'high' | 'medium' | 'low'
  description: string
}

export type RepositoryAnalysisResponse = {
  repository_id: string
  project_summary: string
  technologies: string[]
  bugs: AnalysisFinding[]
  security_issues: AnalysisFinding[]
  performance_issues: AnalysisFinding[]
  code_quality: AnalysisFinding[]
  recommendations: ImprovementRecommendation[]
  overall_score: number
  files_analyzed: number
  files_omitted: number
  omitted_files: string[]
}

export type CodeFixRequest = {
  file_path: string
  finding_title: string
  severity: AnalysisFinding['severity']
  finding_description: string
  recommendation: string
  evidence?: string | null
  line_number?: number | null
  confidence: number
}

export type CodeDiffPreviewResponse = {
  preview_id: string
  repository_id: string
  branch: string
  file_path: string
  related_finding_title: string
  original_code: string
  suggested_code: string
  explanation: string
  diff: string
  added_lines: string[]
  removed_lines: string[]
  related_files: string[]
  omitted_related_files: string[]
  context_warnings: string[]
  status: 'pending'
  created_at: string
  expires_at: string
}

export type CodeFixApprovalResponse = {
  preview_id: string
  repository_id: string
  file_path: string
  status: 'approved'
  commit_sha: string
  branch: string
}
