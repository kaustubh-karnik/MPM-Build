"""Database schema.

Phase 0: users, login sessions, API tokens, encrypted secrets.
Phase 1: LLM providers, their models, role assignments (main/fast + fallbacks), usage.
Phase 2: projects, agent sessions (one git worktree each), their messages (the LLM
conversation), events (what the UI replays), approvals and checkpoints.
Later phases add MCP servers, integrations, deliveries, etc.
All timestamps are naive UTC (see `utcnow`) so SQLite and Postgres behave the same.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    sessions: Mapped[list[AuthSession]] = relationship(back_populates="user", cascade="all, delete-orphan")
    api_tokens: Mapped[list[ApiToken]] = relationship(back_populates="user", cascade="all, delete-orphan")


class AuthSession(Base):
    """Browser login session. Only the SHA-256 of the cookie value is stored."""

    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    user_agent: Mapped[str | None] = mapped_column(String(500))

    user: Mapped[User] = relationship(back_populates="sessions")


class ApiToken(Base):
    """Bearer tokens for the CLI, webhooks and MPM-as-MCP-server clients."""

    __tablename__ = "api_tokens"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    token_hint: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)

    user: Mapped[User] = relationship(back_populates="api_tokens")


class StoredSecret(Base):
    """An encrypted secret addressed by a stable name, e.g. 'provider:<id>:api_key'."""

    __tablename__ = "stored_secrets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    hint: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class LlmProvider(Base):
    """A configured LLM endpoint. The API key lives in StoredSecret `llm_provider:<id>:api_key`."""

    __tablename__ = "llm_providers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    preset: Mapped[str] = mapped_column(String(50))
    kind: Mapped[str] = mapped_column(String(20))  # openai | azure | anthropic
    base_url: Mapped[str] = mapped_column(String(500))
    # headers, azure_api_version, timeout_seconds, ...
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_test_error: Mapped[str | None] = mapped_column(Text)

    models: Mapped[list[LlmModel]] = relationship(
        back_populates="provider", cascade="all, delete-orphan", order_by="LlmModel.model_id"
    )


class LlmModel(Base):
    """A model offered by a provider, discovered from its API or added by hand."""

    __tablename__ = "llm_models"
    __table_args__ = (UniqueConstraint("provider_id", "model_id", name="uq_llm_models_provider_model"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    provider_id: Mapped[str] = mapped_column(ForeignKey("llm_providers.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[str] = mapped_column(String(300))  # exactly as the provider API expects it
    display_name: Mapped[str | None] = mapped_column(String(300))
    source: Mapped[str] = mapped_column(String(20), default="discovered")  # discovered | manual
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    context_window: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    # None = not probed yet.
    supports_tools: Mapped[bool | None] = mapped_column(Boolean)
    supports_streaming: Mapped[bool | None] = mapped_column(Boolean)
    supports_vision: Mapped[bool | None] = mapped_column(Boolean)
    # Sent as reasoning_effort (none|minimal|low|medium|high); None = don't send, the provider's default applies.
    reasoning_effort: Mapped[str | None] = mapped_column(String(20))
    # Send the model's own reasoning back with its earlier turns. None = auto (on, except OpenAI and Azure).
    carry_reasoning: Mapped[bool | None] = mapped_column(Boolean)
    # USD per million tokens; optional, used for cost tracking and budgets.
    input_price_per_mtok: Mapped[float | None] = mapped_column(Float)
    output_price_per_mtok: Mapped[float | None] = mapped_column(Float)
    last_probe_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_probe_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    provider: Mapped[LlmProvider] = relationship(back_populates="models")


class LlmRoleAssignment(Base):
    """Ordered model chain per role: position 0 is the primary, the rest are fallbacks."""

    __tablename__ = "llm_role_assignments"
    __table_args__ = (UniqueConstraint("role", "position", name="uq_llm_role_position"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    role: Mapped[str] = mapped_column(String(20), index=True)  # main | fast
    position: Mapped[int] = mapped_column(Integer)
    model_ref: Mapped[str] = mapped_column(ForeignKey("llm_models.id", ondelete="CASCADE"))

    model: Mapped[LlmModel] = relationship()


class LlmUsage(Base):
    """One row per LLM call attempt (successful or not): tokens, cost, latency, outcome."""

    __tablename__ = "llm_usage"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    provider_id: Mapped[str | None] = mapped_column(String(32), index=True)
    provider_name: Mapped[str] = mapped_column(String(200))
    model_id: Mapped[str] = mapped_column(String(300))
    role: Mapped[str | None] = mapped_column(String(20))
    purpose: Mapped[str | None] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    success: Mapped[bool] = mapped_column(Boolean)
    error_kind: Mapped[str | None] = mapped_column(String(40))


class Project(Base):
    """A git repository MPM works on: a folder under the projects mount, or a clone."""

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20))  # local | git
    repo_path: Mapped[str] = mapped_column(String(1000))  # absolute path of the main checkout
    remote_url: Mapped[str | None] = mapped_column(String(1000))
    base_branch: Mapped[str] = mapped_column(String(300))
    # Default permission mode for new sessions: plan | review | auto | full_auto.
    default_mode: Mapped[str] = mapped_column(String(20), default="review")
    # setup_command, test_command, sandbox_image, services (app/agent/services.py), network (on|packages|off), network_hosts, env (non-secret),
    # permission_rules [{tool, pattern, action}], instructions (extra system prompt).
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    profile: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # repo_profiler output (trimmed)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    sessions: Mapped[list[AgentSession]] = relationship(back_populates="project", cascade="all, delete-orphan")


class AgentSession(Base):
    """One conversation with the agent, working in its own worktree on its own branch."""

    __tablename__ = "agent_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300), default="New session")
    kind: Mapped[str] = mapped_column(String(20), default="chat")  # chat | task (Phase 3)
    mode: Mapped[str] = mapped_column(String(20), default="review")
    # idle | queued | running | awaiting_approval | awaiting_input | error | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(30), default="idle", index=True)
    status_detail: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    # A specific model (llm_models.id) instead of the Main role chain.
    model_ref: Mapped[str | None] = mapped_column(String(32))
    worktree_path: Mapped[str] = mapped_column(String(1000))
    branch: Mapped[str] = mapped_column(String(300))
    base_commit: Mapped[str] = mapped_column(String(64))
    sandbox_id: Mapped[str | None] = mapped_column(String(100))
    todos: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # Cached prompt context: repo map, instruction file text.
    context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    budget_usd: Mapped[float | None] = mapped_column(Float)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # Task sessions (kind == "task"): source, baseline and verification results, recovery attempts.
    task: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Publishing: pushed commit, pull request number/url, review comments already handled.
    delivery: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    project: Mapped[Project] = relationship(back_populates="sessions")


class Integration(Base):
    """Settings for an outside service (github, jira). Its token lives in stored_secrets as 'integration:<kind>'."""

    __tablename__ = "integrations"

    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class TaskQueueItem(Base):
    """A task waiting its turn. Tasks run one at a time per project, each in a fresh session from the latest base."""

    __tablename__ = "task_queue"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    prompt: Mapped[str] = mapped_column(Text)
    source: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    mode: Mapped[str | None] = mapped_column(String(20))
    model_ref: Mapped[str | None] = mapped_column(String(32))
    budget_usd: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)  # queued | started | cancelled | failed
    session_id: Mapped[str | None] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)


class MemorySuggestion(Base):
    """A lesson the agent proposes for the repo's memory file; the user accepts or rejects it."""

    __tablename__ = "memory_suggestions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    section: Mapped[str] = mapped_column(String(40))  # conventions | commands | gotchas | decisions
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    why: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(20), default="reflection")  # reflection | agent
    # Set when the lesson came from text MPM doesn't trust (issue bodies, web pages, tool output).
    untrusted: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending | accepted | rejected
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class AgentMessage(Base):
    """The LLM conversation in provider-neutral form. `id` orders messages."""

    __tablename__ = "agent_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))  # user | assistant | tool | summary
    content: Mapped[str | None] = mapped_column(Text)
    # Assistant only: the model's reasoning for this turn, sent back to providers that use it.
    reasoning: Mapped[str | None] = mapped_column(Text)
    tool_calls: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{id, name, arguments}]
    tool_call_id: Mapped[str | None] = mapped_column(String(100))
    name: Mapped[str | None] = mapped_column(String(100))
    # Messages folded into a summary stay for the UI history but leave the LLM context.
    compacted: Mapped[bool] = mapped_column(Boolean, default=False)
    # Tool results whose body was replaced by a short placeholder to save context (tier 1).
    # The full output stays on disk (read_output), so this is reversible.
    masked: Mapped[bool] = mapped_column(Boolean, default=False)
    ok: Mapped[bool | None] = mapped_column(Boolean)  # tool results: did the tool succeed
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AgentEvent(Base):
    """Append-only UI event log; clients replay it and tail it by id."""

    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(40))
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Approval(Base):
    """A tool call waiting for (or decided by) the user."""

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    tool_call_id: Mapped[str] = mapped_column(String(100), index=True)
    tool: Mapped[str] = mapped_column(String(100))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    reason: Mapped[str | None] = mapped_column(Text)  # why approval is needed
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | approved | denied
    note: Mapped[str | None] = mapped_column(Text)  # the user's reason when denying
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class Checkpoint(Base):
    """Worktree snapshot after a turn that changed files (a commit object under refs/mpm/)."""

    __tablename__ = "checkpoints"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    commit_sha: Mapped[str] = mapped_column(String(64))
    head_sha: Mapped[str] = mapped_column(String(64))  # branch HEAD when taken
    message_id: Mapped[int] = mapped_column(Integer)  # last agent_messages.id included
    event_id: Mapped[int] = mapped_column(Integer)  # last agent_events.id included
    label: Mapped[str] = mapped_column(String(300))
    files_changed: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
