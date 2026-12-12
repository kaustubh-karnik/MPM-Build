"use client";

import Link from "next/link";

export default function LandingPage() {
  return (
    <div className="landing-root">
      <nav className="landing-nav">
        <div className="landing-nav-container">
          <div className="landing-brand">
            <span className="landing-brand-icon">◈</span>
            <span className="landing-brand-text">MPM Build</span>
          </div>
          <div className="landing-nav-links">
            <a href="#features" className="landing-nav-link">
              Features
            </a>
            <a href="#how-it-works" className="landing-nav-link">
              How It Works
            </a>
            <a href="#technical" className="landing-nav-link">
              Technical
            </a>
            <Link href="/benchmarks" className="landing-nav-link">
              Benchmarks
            </Link>
            <Link href="/projects" className="landing-nav-cta">
              Launch App
            </Link>
          </div>
        </div>
      </nav>

      <section className="landing-hero">
        <div className="landing-hero-content">
          <div className="landing-hero-left">
            <p className="landing-hero-label">Self-hosted coding agent</p>
            <h1 className="landing-hero-title">
              <span>Read</span>
              <span>Fix</span>
              <span>Verify</span>
            </h1>
            <p className="landing-hero-subtitle">
              Bring any LLM. MPM works in its own branch and sandbox, runs your
              tests, and opens a pull request when you say so.
            </p>
            <div className="landing-hero-actions">
              <Link
                href="/projects"
                className="landing-btn landing-btn-primary"
              >
                Open projects
              </Link>
              <a
                href="#how-it-works"
                className="landing-btn landing-btn-secondary"
              >
                How it works
              </a>
            </div>
          </div>

          <div className="landing-hero-right">
            <div className="landing-hero-terminal">
              <div className="landing-terminal-header">
                <span className="landing-terminal-dot red"></span>
                <span className="landing-terminal-dot yellow"></span>
                <span className="landing-terminal-dot green"></span>
                <span className="landing-terminal-title">
                  task → pull request
                </span>
              </div>
              <div className="landing-terminal-body">
                <div className="landing-terminal-line">
                  <span className="landing-terminal-tag">[TASK]</span> #42
                  Coupon totals are too low
                </div>
                <div className="landing-terminal-line">
                  <span className="landing-terminal-tag">[BASELINE]</span> 5
                  passed, 1 failed
                </div>
                <div className="landing-terminal-line">
                  <span className="landing-terminal-tag">[AGENT]</span> read
                  shop/orders.py · edit: discount applied twice
                </div>
                <div className="landing-terminal-line">
                  <span className="landing-terminal-tag">[VERIFY]</span> 6
                  passed, 0 failed · nothing new broke
                </div>
                <div className="landing-terminal-line landing-terminal-success">
                  <span className="landing-terminal-tag">[READY]</span> ✓
                  Verified. Review the diff, then Create PR.
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      <section className="landing-stats-bar">
        <div className="landing-stats-container">
          <div className="landing-stat">
            <div className="landing-stat-value">Any</div>
            <div className="landing-stat-label">LLM, cloud or local</div>
          </div>
          <div className="landing-stat-divider"></div>
          <div className="landing-stat">
            <div className="landing-stat-value">1</div>
            <div className="landing-stat-label">Sandbox per session</div>
          </div>
          <div className="landing-stat-divider"></div>
          <div className="landing-stat">
            <div className="landing-stat-value">2×</div>
            <div className="landing-stat-label">Tests: before and after</div>
          </div>
          <div className="landing-stat-divider"></div>
          <div className="landing-stat">
            <div className="landing-stat-value">You</div>
            <div className="landing-stat-label">Click every push</div>
          </div>
        </div>
      </section>

      <section id="features" className="landing-features">
        <div className="landing-section-header">
          <h2>Capabilities</h2>
          <p>A coding agent you run on your own machine or server</p>
        </div>
        <div className="landing-features-grid">
          <FeatureCard
            title="Chat sessions"
            description="Ask, plan or fix. The agent reads code, edits files, runs commands and tests, and shows every diff, with checkpoints to rewind."
            icon="💬"
          />
          <FeatureCard
            title="Tasks"
            description="Start work from a description, GitHub issues or Jira tickets, one or many at a time. Each runs on a fresh branch from the latest base."
            icon="📋"
          />
          <FeatureCard
            title="Verification gate"
            description="Tests run before and after the change. If something that passed now fails, the evidence goes back to the agent."
            icon="✓"
          />
          <FeatureCard
            title="Pull requests"
            description="One click pushes the branch and opens a PR with the summary and test evidence. Review comments go back to the agent."
            icon="🔀"
          />
          <FeatureCard
            title="Isolation"
            description="Every session gets its own git worktree and container. Your checkout is never touched; tokens never reach the sandbox."
            icon="🛡"
          />
          <FeatureCard
            title="Project memory"
            description="Lessons worth keeping are suggested, approved by you, and saved in the repo, so the team reviews them like code."
            icon="📚"
          />
        </div>
      </section>

      <section id="how-it-works" className="landing-steps">
        <div className="landing-section-header">
          <h2>How it works</h2>
          <p>From a problem to a reviewed pull request</p>
        </div>
        <div className="landing-steps-container">
          <StepCard
            number="1"
            title="Connect"
            description="Add your LLM providers, point MPM at your repositories, and optionally connect GitHub and Jira."
          />
          <StepCard
            number="2"
            title="Work"
            description="Chat with the agent or hand it tasks. It works in a sandbox on its own branch and runs your tests."
          />
          <StepCard
            number="3"
            title="Review & publish"
            description="Check the diff and the verification result, then click Create PR. Follow up on review comments the same way."
          />
        </div>
      </section>

      <section id="technical" className="landing-specs">
        <div className="landing-section-header">
          <h2>Under the hood</h2>
          <p>Self-hosted with Docker Compose</p>
        </div>
        <div className="landing-specs-grid">
          <div className="landing-specs-column">
            <div className="landing-specs-table">
              <div className="landing-specs-row">
                <span className="landing-specs-key">Models</span>
                <span className="landing-specs-value">
                  OpenAI, Anthropic, Gemini, Ollama, any OpenAI-compatible
                </span>
              </div>
              <div className="landing-specs-row">
                <span className="landing-specs-key">Sandbox</span>
                <span className="landing-specs-value">
                  Docker, no capabilities, own worktree only
                </span>
              </div>
              <div className="landing-specs-row">
                <span className="landing-specs-key">Modes</span>
                <span className="landing-specs-value">
                  Plan / Review / Auto / Full auto
                </span>
              </div>
              <div className="landing-specs-row">
                <span className="landing-specs-key">Task sources</span>
                <span className="landing-specs-value">
                  Text / GitHub issues / Jira
                </span>
              </div>
              <div className="landing-specs-row">
                <span className="landing-specs-key">Recovery rounds</span>
                <span className="landing-specs-value">Up to 2 per task</span>
              </div>
              <div className="landing-specs-row">
                <span className="landing-specs-key">Stack</span>
                <span className="landing-specs-value">
                  FastAPI, PostgreSQL, Redis, Next.js
                </span>
              </div>
            </div>
          </div>
          <div className="landing-specs-column">
            <div className="landing-specs-code">
              <div className="landing-specs-code-header">Start it</div>
              <pre className="landing-specs-code-block">{`make env
make up
# open http://localhost:3000
# create the admin account
# Settings → Models: connect an LLM
# Projects: add a repository`}</pre>
            </div>
          </div>
        </div>
      </section>

      <footer className="landing-footer">
        <div className="landing-footer-content">
          <div className="landing-footer-col">
            <h4>Team</h4>
            <p>MPM Build</p>
          </div>
          <div className="landing-footer-col">
            <h4>Institution</h4>
            <p>
              Vivekanand Education Society&apos;s Institute of Technology
              (VESIT)
            </p>
          </div>
          <div className="landing-footer-col">
            <h4>Event</h4>
            <p>CIPHER VELORA 1.0 Hackathon</p>
          </div>
          <div className="landing-footer-col">
            <h4>Links</h4>
            <Link href="/projects">Projects</Link>
          </div>
        </div>
        <div className="landing-footer-bottom">
          <p>&copy; 2025 MPM Build. Self-hosted coding agent.</p>
        </div>
      </footer>
    </div>
  );
}

function FeatureCard({
  title,
  description,
  icon,
}: {
  title: string;
  description: string;
  icon: string;
}) {
  return (
    <div className="landing-feature-card">
      <div className="landing-feature-icon">{icon}</div>
      <h3 className="landing-feature-title">{title}</h3>
      <p className="landing-feature-description">{description}</p>
    </div>
  );
}

function StepCard({
  number,
  title,
  description,
}: {
  number: string;
  title: string;
  description: string;
}) {
  return (
    <div className="landing-step-card">
      <div className="landing-step-number">{number}</div>
      <h3 className="landing-step-title">{title}</h3>
      <p className="landing-step-description">{description}</p>
    </div>
  );
}
