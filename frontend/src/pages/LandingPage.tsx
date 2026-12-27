import {
  ArrowRight,
  Bug,
  Code2,
  GitBranch,
  Lightbulb,
  Search,
  ShieldCheck,
  Sparkles,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import Brand from '../components/Brand'

const features = [
  {
    icon: Search,
    title: 'Understand the whole codebase',
    description: 'Build context across files and modules instead of answering from a single snippet.',
  },
  {
    icon: Bug,
    title: 'Find issues with useful context',
    description: 'Surface code quality signals and explain what may be worth a closer look.',
  },
  {
    icon: ShieldCheck,
    title: 'Keep developers in control',
    description: 'Review proposed changes before they become part of your working branch.',
  },
]

export default function LandingPage() {
  return (
    <div className="landing-page">
      <header className="landing-nav">
        <Brand />
        <nav aria-label="Main navigation" className="landing-links">
          <a className="landing-anchor-link" href="#capabilities">Capabilities</a>
          <Link className="button-secondary" to="/login">
            Sign in
          </Link>
          <Link className="button-primary" to="/register">
            Get started <ArrowRight aria-hidden="true" size={14} />
          </Link>
        </nav>
      </header>

      <main>
        <section className="landing-hero">
          <div className="hero-copy">
            <span className="hero-badge">
              <span aria-hidden="true" />
              Your AI workspace for software development
            </span>
            <h1 className="hero-title">
              Your codebase,
              <br />
              <em>finally understood.</em>
            </h1>
            <p className="hero-description">
              DevMind AI is designed to help developers explore repositories, reason about code,
              and move from questions to thoughtful improvements.
            </p>
            <div className="hero-cta">
              <Link className="button-primary" to="/dashboard">
                Explore the workspace <ArrowRight aria-hidden="true" size={14} />
              </Link>
              <a className="button-secondary" href="#capabilities">
                See what it can do
              </a>
            </div>
            <p className="hero-note">This frontend preview is not connected to authentication or live project data.</p>
          </div>

          <div aria-label="Illustrative code insight preview" className="hero-visual">
            <div className="mock-window-bar">
              <div aria-hidden="true" className="window-dots">
                <span />
                <span />
                <span />
              </div>
              <span className="mock-window-title">Repository insight · Preview</span>
              <Code2 aria-hidden="true" color="#748098" size={14} />
            </div>
            <div className="mock-repo-label">
              <GitBranch aria-hidden="true" color="#a995f6" size={14} />
              project / <span>src/services/analysis.ts</span>
            </div>
            <div className="code-window">
              <div><span className="code-muted">01&nbsp; </span><span className="code-purple">export async function</span> analyzeProject(</div>
              <div><span className="code-muted">02&nbsp; </span>&nbsp;&nbsp;source: <span className="code-blue">string</span>,</div>
              <div><span className="code-muted">03&nbsp; </span>): <span className="code-blue">Promise</span>&lt;Insight[]&gt; {'{'}</div>
              <div><span className="code-muted">04&nbsp; </span>&nbsp;&nbsp;<span className="code-purple">const</span> context = <span className="code-purple">await</span> buildContext(source)</div>
              <div><span className="code-muted">05&nbsp; </span>&nbsp;&nbsp;<span className="code-purple">return</span> reviewWithEvidence(context)</div>
              <div><span className="code-muted">06&nbsp; </span>{'}'}</div>
            </div>
            <div className="insight-card">
              <span className="insight-icon" aria-hidden="true">
                <Lightbulb size={14} />
              </span>
              <div>
                <strong>Designed for context, not guesswork</strong>
                <p>Connect explanations to relevant files and evidence from your project.</p>
              </div>
            </div>
            <div className="preview-label">Illustrative interface · No repository is connected</div>
          </div>
        </section>

        <section className="landing-section" id="capabilities">
          <div className="section-heading">
            <p className="eyebrow">Built around your workflow</p>
            <h2>More context. Better decisions.</h2>
            <p>
              A developer-focused workspace concept for understanding code and preparing
              improvements with reviewability in mind.
            </p>
          </div>
          <div className="feature-grid">
            {features.map(({ icon: Icon, title, description }) => (
              <article className="feature-card" key={title}>
                <span className="feature-card-icon" aria-hidden="true">
                  <Icon size={16} />
                </span>
                <h3>{title}</h3>
                <p>{description}</p>
              </article>
            ))}
          </div>
        </section>
      </main>

      <footer className="landing-footer">
        <Brand />
        <span><Sparkles aria-hidden="true" size={12} /> DevMind AI frontend foundation preview</span>
      </footer>
    </div>
  )
}
