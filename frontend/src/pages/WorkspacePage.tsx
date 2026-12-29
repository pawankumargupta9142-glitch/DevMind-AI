import { useCallback, useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import {
  approveCodeFixPreview,
  analyzeRepository,
  createCodeFixPreview,
  getRepository,
  getRepositoryFile,
  getRepositoryReadme,
  getRepositoryTree,
} from '../services/api'
import type {
  AnalysisFinding,
  CodeDiffPreviewResponse,
  GitHubRepository,
  RepositoryAnalysisResponse,
  RepositoryFileEntry,
} from '../types'

export default function WorkspacePage() {
  const { repositoryId = '' } = useParams()
  const { accessToken } = useAuth()

  const [repository, setRepository] = useState<GitHubRepository | null>(null)
  const [files, setFiles] = useState<RepositoryFileEntry[]>([])
  const [selectedFile, setSelectedFile] = useState('')
  const [fileContent, setFileContent] = useState('')
  const [analysis, setAnalysis] = useState<RepositoryAnalysisResponse | null>(null)
  const [preview, setPreview] = useState<CodeDiffPreviewResponse | null>(null)
  const [commitMessage, setCommitMessage] = useState('Fix: improve code based on DevMind AI analysis')
  const [loading, setLoading] = useState(true)
  const [fileLoading, setFileLoading] = useState(false)
  const [analyzing, setAnalyzing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [approving, setApproving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const loadWorkspace = useCallback(async () => {
    if (!accessToken || !repositoryId) return

    setLoading(true)
    setError('')

    try {
      const [repo, tree] = await Promise.all([
        getRepository(accessToken, repositoryId),
        getRepositoryTree(accessToken, repositoryId),
      ])

      setRepository(repo)
      setFiles(tree.files)

      try {
        const readme = await getRepositoryReadme(accessToken, repositoryId)
        setSelectedFile(readme.path)
        setFileContent(readme.content)
      } catch {
        setSelectedFile('')
        setFileContent('README is not available. Select a file from the explorer.')
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Workspace load nahi ho paya.')
    } finally {
      setLoading(false)
    }
  }, [accessToken, repositoryId])

  useEffect(() => {
    void loadWorkspace()
  }, [loadWorkspace])

  async function openFile(path: string) {
    if (!accessToken) return
    setSelectedFile(path)
    setFileLoading(true)
    setError('')

    try {
      const result = await getRepositoryFile(accessToken, repositoryId, path)
      setFileContent(result.content)
    } catch (err) {
      setFileContent('')
      setError(err instanceof Error ? err.message : 'File load nahi ho payi.')
    } finally {
      setFileLoading(false)
    }
  }

  async function runAnalysis() {
    if (!accessToken) return
    setAnalyzing(true)
    setError('')
    setNotice('')
    setPreview(null)

    try {
      const result = await analyzeRepository(accessToken, repositoryId, 25)
      setAnalysis(result)
      setNotice('AI analysis complete.')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'AI analysis fail ho gaya.')
    } finally {
      setAnalyzing(false)
    }
  }

  async function generatePreview(finding: AnalysisFinding) {
    if (!accessToken || !finding.file_path) return

    setPreviewing(true)
    setError('')
    setNotice('')
    setPreview(null)

    try {
      const result = await createCodeFixPreview(accessToken, repositoryId, {
        file_path: finding.file_path,
        finding_title: finding.title,
        severity: finding.severity,
        finding_description: finding.description,
        recommendation: finding.recommendation,
        evidence: finding.evidence,
        line_number: finding.line_number,
        confidence: finding.confidence,
      })
      setPreview(result)
      setCommitMessage(`Fix: ${finding.title}`)
      setNotice('Preview ready. Review the diff before approving.')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Fix preview generate nahi hua.')
    } finally {
      setPreviewing(false)
    }
  }

  async function approvePreview() {
    if (!accessToken || !preview || !commitMessage.trim()) return

    const confirmed = window.confirm(
      `This will commit changes to ${preview.branch} on GitHub. Do you want to continue?`,
    )
    if (!confirmed) return

    setApproving(true)
    setError('')
    setNotice('')

    try {
      const result = await approveCodeFixPreview(
        accessToken,
        repositoryId,
        preview.preview_id,
        commitMessage.trim(),
      )
      setNotice(`Commit successful: ${result.commit_sha}`)
      setPreview(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Commit approve nahi ho paya.')
    } finally {
      setApproving(false)
    }
  }

  const findingGroups = analysis
    ? [
        { title: 'Bugs', items: analysis.bugs },
        { title: 'Security issues', items: analysis.security_issues },
        { title: 'Performance issues', items: analysis.performance_issues },
        { title: 'Code quality', items: analysis.code_quality },
      ]
    : []

  if (loading) {
    return <section className="panel"><p>Workspace load ho raha hai...</p></section>
  }

  if (!repository) {
    return (
      <section className="panel">
        <p role="alert">{error || 'Repository nahi mili.'}</p>
        <button type="button" onClick={() => void loadWorkspace()}>Retry</button>
      </section>
    )
  }

  return (
    <div className="page-stack">
      <section className="panel">
        <div className="panel-heading">
          <div>
            <p>REPOSITORY WORKSPACE</p>
            <h2>{repository.full_name}</h2>
            <p>{repository.description || 'Explore and analyze your repository.'}</p>
            <p>Branch: {repository.default_branch} · Language: {repository.language || 'Unknown'}</p>
          </div>
          <a href={repository.html_url} target="_blank" rel="noreferrer">Open GitHub ↗</a>
        </div>
      </section>

      {error && <p className="github-error" role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2>AI Repository Analysis</h2>
            <p>Analyze up to 25 repository files.</p>
          </div>
          <button type="button" onClick={() => void runAnalysis()} disabled={analyzing}>
            {analyzing ? 'Analyzing...' : 'Run AI Analysis'}
          </button>
        </div>

        {analysis && (
          <>
            <h3>Overall score: {analysis.overall_score}/100</h3>
            <p>{analysis.project_summary}</p>
            <p><strong>Technologies:</strong> {analysis.technologies.join(', ') || 'Not detected'}</p>
            <p>Files analyzed: {analysis.files_analyzed} · Files omitted: {analysis.files_omitted}</p>

            {findingGroups.map((group) => (
              <div key={group.title}>
                <h3>{group.title} ({group.items.length})</h3>
                {group.items.length === 0 && <p>No findings in this category.</p>}
                {group.items.map((finding, index) => (
                  <article className="repository-row" key={`${group.title}-${index}`}>
                    <div className="repository-details">
                      <strong>{finding.title}</strong>
                      <p>{finding.severity.toUpperCase()} · {finding.description}</p>
                      {finding.file_path && (
                        <p>File: {finding.file_path}{finding.line_number ? `:${finding.line_number}` : ''}</p>
                      )}
                      <p><strong>Recommendation:</strong> {finding.recommendation}</p>
                      {finding.evidence && <pre>{finding.evidence}</pre>}
                      {finding.file_path && (
                        <button
                          type="button"
                          disabled={previewing}
                          onClick={() => void generatePreview(finding)}
                        >
                          {previewing ? 'Generating preview...' : 'Generate fix preview'}
                        </button>
                      )}
                    </div>
                  </article>
                ))}
              </div>
            ))}
          </>
        )}
      </section>

      {preview && (
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2>Review proposed fix</h2>
              <p>{preview.file_path} · Branch: {preview.branch}</p>
            </div>
            <span>Pending approval</span>
          </div>
          <p>{preview.explanation}</p>
          {preview.context_warnings.map((warning) => <p key={warning}>{warning}</p>)}
          <h3>Diff</h3>
          <pre className="workspace-diff"><code>{preview.diff}</code></pre>
          <label htmlFor="workspace-commit-message">Commit message</label>
          <input
            id="workspace-commit-message"
            value={commitMessage}
            onChange={(event) => setCommitMessage(event.target.value)}
          />
          <p>Approval will commit this preview to the repository's default branch.</p>
          <button
            type="button"
            disabled={approving || !commitMessage.trim()}
            onClick={() => void approvePreview()}
          >
            {approving ? 'Committing...' : 'Approve & commit to GitHub'}
          </button>
          <button type="button" onClick={() => setPreview(null)} disabled={approving}>
            Discard preview
          </button>
        </section>
      )}

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2>Repository files</h2>
            <p>{files.length} files available</p>
          </div>
        </div>
        <div className="workspace-grid">
          <aside className="workspace-file-list">
            {files.map((file) => (
              <button
                className={selectedFile === file.path ? 'workspace-file active' : 'workspace-file'}
                key={file.path}
                type="button"
                onClick={() => void openFile(file.path)}
              >
                {file.path}
              </button>
            ))}
          </aside>
          <div className="workspace-code">
            <strong>{selectedFile || 'Select a file'}</strong>
            {fileLoading ? <p>File load ho rahi hai...</p> : (
              <pre><code>{fileContent || 'File select karo.'}</code></pre>
            )}
          </div>
        </div>
      </section>
    </div>
  )
}
