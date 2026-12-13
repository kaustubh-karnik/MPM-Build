"""Projects API: browse the projects folder, add/clone repositories, project settings."""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import gitops, projects
from app.agent.permissions import MODES
from app.agent.sessions import delete_session_files
from app.agent.store import ACTIVE_STATUSES
from app.auth.deps import require_admin, require_user
from app.core.settings import get_mpm_settings
from app.db.models import Project, User, new_id
from app.db.session import get_db, session_scope

router = APIRouter(prefix="/api/projects", tags=["projects"])


class ProjectOut(BaseModel):
    id: str
    name: str
    source: str
    repoPath: str
    remoteUrl: str | None
    baseBranch: str
    defaultMode: str
    settings: dict[str, Any]
    profile: dict[str, Any]
    detectedTestCommand: str | None
    sessionCount: int
    createdAt: datetime
    updatedAt: datetime


class ProjectCreate(BaseModel):
    source: str = Field(pattern="^(local|git)$")
    path: str | None = None
    url: str | None = None
    branch: str | None = None
    name: str | None = Field(default=None, max_length=200)
    initGit: bool = False


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    baseBranch: str | None = None
    defaultMode: str | None = None
    settings: dict[str, Any] | None = None


def _out(project: Project, session_count: int = 0) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        name=project.name,
        source=project.source,
        repoPath=project.repo_path,
        remoteUrl=project.remote_url,
        baseBranch=project.base_branch,
        defaultMode=project.default_mode,
        settings=project.settings or {},
        profile=project.profile or {},
        detectedTestCommand=projects.detected_test_command(project.profile or {}, project.settings or {}),
        sessionCount=session_count,
        createdAt=project.created_at,
        updatedAt=project.updated_at,
    )


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"message": message})


def get_project_or_404(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail={"message": "Project not found"})
    return project


@router.get("/browse")
def browse(path: str | None = None, _admin: User = Depends(require_admin)):
    try:
        return projects.browse(path)
    except projects.ProjectError as exc:
        raise _bad_request(str(exc)) from exc


@router.get("", response_model=list[ProjectOut])
def list_projects(_user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Project).order_by(Project.updated_at.desc())).all()
    return [_out(p, len(p.sessions)) for p in rows]


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(payload: ProjectCreate, _admin: User = Depends(require_admin)):
    project_id = new_id()
    try:
        if payload.source == "local":
            if not payload.path:
                raise _bad_request("Choose a folder.")
            repo, branch = await asyncio.to_thread(projects.validate_local, payload.path, init_git=payload.initGit)
            if payload.branch:
                if not await asyncio.to_thread(gitops.branch_exists, repo, payload.branch):
                    raise _bad_request(f"Branch {payload.branch!r} doesn't exist in this repository.")
                branch = payload.branch
            remote = await asyncio.to_thread(gitops.remote_url, repo)
        else:
            if not payload.url:
                raise _bad_request("Enter a git URL.")
            repo, branch = await asyncio.to_thread(projects.clone_project, payload.url, project_id, payload.branch)
            remote = payload.url.strip()
    except (projects.ProjectError, gitops.GitError) as exc:
        raise _bad_request(str(exc)) from exc

    with session_scope() as db:
        duplicate = db.scalar(select(Project).where(Project.repo_path == str(repo)))
        if duplicate is not None:
            raise _bad_request(f"This repository is already the project {duplicate.name!r}.")

    profile = await asyncio.to_thread(projects.profile, repo)
    name = (payload.name or "").strip()
    if not name:
        name = Path(repo).name if payload.source == "local" else payload.url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    with session_scope() as db:
        project = Project(
            id=project_id, name=name, source=payload.source, repo_path=str(repo), remote_url=remote,
            base_branch=branch, default_mode="review", settings=projects.new_project_settings(), profile=profile,
        )  # fmt: skip
        db.add(project)
        db.flush()
        return _out(project)


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_id)
    return _out(project, len(project.sessions))


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, payload: ProjectUpdate, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_id)
    if payload.name is not None:
        if not payload.name.strip():
            raise _bad_request("Name can't be empty.")
        project.name = payload.name.strip()
    if payload.defaultMode is not None:
        if payload.defaultMode not in MODES:
            raise _bad_request(f"Mode must be one of {', '.join(MODES)}.")
        project.default_mode = payload.defaultMode
    if payload.baseBranch is not None:
        repo = Path(project.repo_path)
        exists = gitops.branch_exists(repo, payload.baseBranch) or bool(
            gitops.git(repo, "rev-parse", "--verify", "--quiet", f"origin/{payload.baseBranch}", check=False).strip()
        )
        if not exists:
            raise _bad_request(f"Branch {payload.baseBranch!r} not found.")
        project.base_branch = payload.baseBranch
    if payload.settings is not None:
        try:
            project.settings = projects.clean_settings(payload.settings)
        except projects.ProjectError as exc:
            raise _bad_request(str(exc)) from exc
    db.commit()
    return _out(project, len(project.sessions))


@router.post("/{project_id}/refresh", response_model=ProjectOut)
async def refresh_profile(project_id: str, _admin: User = Depends(require_admin)):
    with session_scope() as db:
        repo = Path(get_project_or_404(db, project_id).repo_path)
    profile = await asyncio.to_thread(projects.profile, repo)
    with session_scope() as db:
        project = get_project_or_404(db, project_id)
        project.profile = profile
        db.flush()
        return _out(project, len(project.sessions))


@router.get("/{project_id}/branches")
def branches(project_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_id)
    out = gitops.git(Path(project.repo_path), "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin", check=False)
    names = sorted({line.removeprefix("origin/") for line in out.splitlines() if line and not line.endswith("/HEAD")})
    return {"branches": names, "current": project.base_branch}


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: str, _admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    project = get_project_or_404(db, project_id)
    if any(s.status in ACTIVE_STATUSES for s in project.sessions):
        raise HTTPException(status_code=409, detail={"message": "Stop the running sessions first."})
    for session in list(project.sessions):
        delete_session_files(session, project, delete_branch=None)
    if project.source == "git":
        clone_root = (get_mpm_settings().resolved_workspaces_dir / "repos").resolve()
        repo = Path(project.repo_path).resolve()
        if clone_root in repo.parents:  # only ever delete MPM's own clones, never a user's folder
            shutil.rmtree(repo, ignore_errors=True)
    db.delete(project)
    db.commit()
    return Response(status_code=204)



@router.get("/{project_id}/memory")
def project_memory(project_id: str, _user: User = Depends(require_user), db: Session = Depends(get_db)):
    """The repo's memory file as it is on the base branch, plus suggestions waiting for a decision."""
    from app.agent import gitops, repo_memory, store

    project = get_project_or_404(db, project_id)
    repo, settings = Path(project.repo_path), dict(project.settings or {})
    content = None
    if repo.is_dir():
        ref = project.base_branch if gitops.branch_exists(repo, project.base_branch) else "HEAD"
        try:
            content = repo_memory.base_branch_index(repo, ref, settings)
        except gitops.GitError:
            content = None
    return {
        "path": repo_memory.index_path(settings),
        "content": content,
        "pending": store.list_suggestions(project_id=project_id, status="pending"),
    }
