"use client";

import { FormEvent, useRef, useState } from "react";

import { PlaygroundDone, Provider, runPlayground } from "@/lib/llm";

export function Playground({ providers }: { providers: Provider[] }) {
  const [target, setTarget] = useState("role:main");
  const [prompt, setPrompt] = useState("In one sentence, what does a unit test check?");
  const [output, setOutput] = useState("");
  const [reasoning, setReasoning] = useState("");
  const [notes, setNotes] = useState<string[]>([]);
  const [done, setDone] = useState<PlaygroundDone | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const models = providers.flatMap((p) => p.models.filter((m) => m.enabled).map((m) => ({ ...m, providerName: p.name })));

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOutput("");
    setReasoning("");
    setNotes([]);
    setDone(null);
    setError(null);
    setRunning(true);
    const controller = new AbortController();
    abortRef.current = controller;
    const body = target.startsWith("role:") ? { prompt, role: target.slice(5) } : { prompt, modelId: target.slice(6) };
    try {
      await runPlayground(
        body,
        {
          onText: (text) => setOutput((prev) => prev + text),
          onReasoning: (text) => setReasoning((prev) => prev + text),
          onFallback: (next, reason) => setNotes((prev) => [...prev, `${reason}; trying ${next}`]),
          onDone: setDone,
          onError: setError,
        },
        controller.signal,
      );
    } catch (err: unknown) {
      if (!(err instanceof DOMException && err.name === "AbortError")) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setRunning(false);
    }
  }

  return (
    <form className="llm-playground" onSubmit={submit}>
      <div className="llm-inline-form">
        <select className="auth-input" value={target} onChange={(e) => setTarget(e.target.value)}>
          <option value="role:main">Role: Main (with fallbacks)</option>
          <option value="role:fast">Role: Fast (with fallbacks)</option>
          {models.map((m) => (
            <option key={m.id} value={`model:${m.id}`}>
              {m.providerName} / {m.modelId}
            </option>
          ))}
        </select>
        {running ? (
          <button type="button" className="llm-button" onClick={() => abortRef.current?.abort()}>
            Stop
          </button>
        ) : (
          <button className="auth-button" type="submit" disabled={!prompt.trim()}>
            Send
          </button>
        )}
      </div>
      <textarea className="auth-input llm-playground__prompt" rows={3} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
      {notes.map((note) => (
        <p key={note} className="llm-note">
          {note}
        </p>
      ))}
      {reasoning && (
        <details className="llm-reasoning">
          <summary>Reasoning</summary>
          <pre>{reasoning}</pre>
        </details>
      )}
      {(output || running) && <pre className="llm-output">{output || "…"}</pre>}
      {done && (
        <p className="llm-note">
          {done.provider} / {done.model} · {done.latencyMs} ms
          {done.inputTokens !== null && ` · ${done.inputTokens} in / ${done.outputTokens} out tokens`}
          {done.costUsd !== null && ` · $${done.costUsd.toFixed(5)}`}
        </p>
      )}
      {error && <p className="auth-error">{error}</p>}
    </form>
  );
}
