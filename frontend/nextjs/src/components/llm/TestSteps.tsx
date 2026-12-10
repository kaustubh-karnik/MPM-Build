import { TestStep } from "@/lib/llm";

export function TestSteps({ steps }: { steps: TestStep[] }) {
  if (!steps.length) return null;
  return (
    <ul className="llm-steps">
      {steps.map((step) => (
        <li key={step.name} className={`llm-step llm-step--${step.ok === null ? "skip" : step.ok ? "ok" : "fail"}`}>
          <span className="llm-step__icon" aria-hidden>
            {step.ok === null ? "–" : step.ok ? "✓" : "✗"}
          </span>
          <span className="llm-step__name">{step.name}</span>
          {step.detail && <span className="llm-step__detail">{step.detail}</span>}
          {step.ms > 0 && <span className="llm-step__ms">{step.ms} ms</span>}
        </li>
      ))}
    </ul>
  );
}

export function CapabilityBadge({ value, label }: { value: boolean | null; label: string }) {
  const state = value === null ? "unknown" : value ? "yes" : "no";
  const title =
    value === null ? `${label}: not tested yet (run Probe)` : value ? `${label}: supported` : `${label}: not supported`;
  return (
    <span className={`llm-badge llm-badge--${state}`} title={title}>
      {label}
      {value === null ? " ?" : value ? " ✓" : " ✗"}
    </span>
  );
}
