import Link from "next/link";
import { ReactNode } from "react";

/** Header and frame for the /benchmarks pages. Public: no login, no API calls. */
export function BenchShell({ crumbs, children, wide = false }: { crumbs: { label: string; href?: string }[]; children: ReactNode; wide?: boolean }) {
  return (
    <div className="projects">
      <header className="projects__top">
        <Link href="/" className="projects__brand">
          ◈ MPM
        </Link>
        {crumbs.map((crumb) => (
          <span key={crumb.label} className="bench-crumb">
            <span className="ws__crumb">/</span>
            {crumb.href ? <Link href={crumb.href}>{crumb.label}</Link> : <span className="ws__project">{crumb.label}</span>}
          </span>
        ))}
        <nav className="projects__nav">
          <Link href="/benchmarks">Benchmarks</Link>
          <Link href="/projects">Projects</Link>
        </nav>
      </header>
      {wide ? children : <main className="settings-page projects__main bench-main">{children}</main>}
    </div>
  );
}

/** Says where the numbers come from: a recorded run, and whether the file still matches its digest. */
export function ProvenanceBadge({ verified }: { verified: boolean }) {
  return verified ? (
    <span className="llm-badge llm-badge--yes" title="The SHA-256 digest stored in the snapshot matches its content.">
      Recorded run · digest verified
    </span>
  ) : (
    <span className="llm-badge llm-badge--no" title="The snapshot was changed after it was exported.">
      Digest mismatch: edited after export
    </span>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="bench-stat">
      <p className="bench-stat__label">{label}</p>
      <p className="bench-stat__value">{value}</p>
      {hint && <p className="bench-stat__hint">{hint}</p>}
    </div>
  );
}
