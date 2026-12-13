.PHONY: help install lock sandbox-image up down logs ps build env test test-backend eval lint lint-backend lint-frontend install-backend install-backend-global install-backend-venv install-frontend install-all run-backend run-frontend run-all benchmark-list benchmark-export

ifeq ($(OS),Windows_NT)
BACKEND_VENV_PYTHON := backend/.venv/Scripts/python.exe
PYTHON := python
else
BACKEND_VENV_PYTHON := backend/.venv/bin/python
PYTHON := python3
endif

help:
	@echo "Docker (recommended):"
	@echo "  make env                    Create .env from .env.example with generated secrets"
	@echo "  make install                Download a released version and start it (http://localhost:3000)"
	@echo "  make up                     Build and start MPM from this folder instead"
	@echo "  make sandbox-image          Build the image agent sandboxes run in (make up does this)"
	@echo "  make down / logs / ps       Stop / follow logs / list services"
	@echo ""
	@echo "Benchmarks (recorded runs shown at /benchmarks):"
	@echo "  make benchmark-list         Projects and their finished task sessions"
	@echo "  make benchmark-export PROJECT=<name> NAME=\"ShopStack incidents\" [ID=shopstack] [SINCE=2026-12-12]"
	@echo "                              Save them to frontend/nextjs/benchmarks/<ID>.json (ID defaults to PROJECT), then make up"
	@echo ""
	@echo "Checks:"
	@echo "  make test                   Backend tests"
	@echo "  make lint                   Backend (ruff) + frontend (tsc, eslint)"
	@echo "  make eval                   Agent evals with the scripted model, checked against evals/baseline.json"
	@echo "  make lock [UPGRADE=1]       Write exact Python versions to backend/requirements*.txt (after editing the .in files)"
	@echo "  make eval MODEL=openai:gpt-5.5 KEY=OPENAI_API_KEY RUNS=3   ... with a real model (KEY names an env var)"
	@echo ""
	@echo "Local development without Docker:"
	@echo "  make install-backend        Install backend libs globally and in backend/.venv"
	@echo "  make install-backend-global Install backend libs globally"
	@echo "  make install-backend-venv   Create backend/.venv and install backend libs"
	@echo "  make install-frontend       Install frontend libs (frontend/nextjs)"
	@echo "  make install-all            Install backend + frontend libs"
	@echo "  make run-backend            Start FastAPI backend"
	@echo "  make run-frontend           Start Next.js frontend"
	@echo "  make run-all                Start backend + frontend together"

install-backend: install-backend-global install-backend-venv

install-backend-global:
	python -m pip install --upgrade pip
	python -m pip install -r backend/requirements.txt

install-backend-venv:
	python -m venv backend/.venv
	$(BACKEND_VENV_PYTHON) -m pip install --upgrade pip
	$(BACKEND_VENV_PYTHON) -m pip install -r backend/requirements-dev.txt

install-frontend:
	cd frontend/nextjs && npm install

install-all: install-backend install-frontend

# ---------------------------------------------------------------- Docker
build:
	docker compose build

sandbox-image:
	docker compose --profile build build sandbox-image

WEB_PORT = $(shell sed -n 's/^MPM_WEB_PORT=//p' .env)

# The published images (compose.release.yml). The sandbox image isn't a running service, so it is pulled by name.
RELEASE = docker compose -f docker-compose.yml -f compose.release.yml

install:
	$(RELEASE) --profile build pull sandbox-image
	$(RELEASE) up -d --remove-orphans
	@echo "MPM is starting: http://localhost:$(or $(WEB_PORT),3000)"

up: sandbox-image
	docker compose up -d --build --remove-orphans
	@echo "MPM is starting: http://localhost:$(or $(WEB_PORT),3000)"

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

# Snapshots of real task runs for the /benchmarks pages (see backend/app/benchmarks.py).
BENCH_ID = $(if $(ID),$(ID),$(PROJECT))

benchmark-list:
	docker compose exec -T api python -m app.benchmarks list

benchmark-export:
	@test -n "$(PROJECT)" || (echo "PROJECT=<project name or id> is required" && exit 1)
	docker compose exec -T -e MPM_GIT_COMMIT=$(shell git rev-parse HEAD) api python -m app.benchmarks export \
		--project "$(PROJECT)" --id "$(BENCH_ID)" $(if $(NAME),--name "$(NAME)") $(if $(SINCE),--since "$(SINCE)") \
		> frontend/nextjs/benchmarks/$(BENCH_ID).json
	@echo "Saved frontend/nextjs/benchmarks/$(BENCH_ID).json. Run make up to rebuild the web app, then open /benchmarks."

# Creates .env with a random Postgres password and master key (never overwrites).
env:
	$(PYTHON) scripts/make_env.py

# ---------------------------------------------------------------- Checks
test: test-backend

LOCK_PYTHON ?= $(BACKEND_VENV_PYTHON)
LOCK = $(LOCK_PYTHON) -m uv pip compile --quiet --universal --python-version 3.12 --generate-hashes --custom-compile-command "make lock" $(if $(UPGRADE),--upgrade)

lock:
	$(LOCK) backend/requirements.in -o backend/requirements.txt
	$(LOCK) backend/requirements-dev.in -o backend/requirements-dev.txt

lint: lint-backend lint-frontend

MODEL ?= scripted
RUNS ?= 1
EVAL_ARGS = --model $(MODEL) --runs $(RUNS) $(if $(KEY),--api-key-env $(KEY)) $(if $(BASE_URL),--base-url $(BASE_URL)) $(if $(TASKS),--tasks $(TASKS)) $(if $(filter scripted,$(MODEL)),--check)

ifeq ($(OS),Windows_NT)
test-backend:
	powershell -NoProfile -Command "Set-Location backend; ./.venv/Scripts/python.exe -m pytest -q"

eval:
	powershell -NoProfile -Command "Set-Location backend; ./.venv/Scripts/python.exe -m evals.run $(EVAL_ARGS)"

lint-backend:
	powershell -NoProfile -Command "Set-Location backend; ./.venv/Scripts/python.exe -m ruff check ."
else
test-backend:
	cd backend && .venv/bin/python -m pytest -q

eval:
	cd backend && .venv/bin/python -m evals.run $(EVAL_ARGS)

lint-backend:
	cd backend && .venv/bin/python -m ruff check .
endif

lint-frontend:
	cd frontend/nextjs && npm run typecheck && npm run lint

ifeq ($(OS),Windows_NT)
run-backend:
	powershell -NoProfile -Command "Set-Location backend; if (Test-Path .venv/Scripts/python.exe) { ./.venv/Scripts/python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload } else { python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload }"

run-frontend:
	powershell -NoProfile -Command "Set-Location frontend/nextjs; npm run dev"

run-all:
	powershell -NoProfile -Command "Start-Process powershell -ArgumentList '-NoExit','-Command','Set-Location ''backend''; if (Test-Path .venv/Scripts/python.exe) { ./.venv/Scripts/python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload } else { python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload }'; Start-Process powershell -ArgumentList '-NoExit','-Command','Set-Location ''frontend/nextjs''; npm run dev'; Write-Host 'Backend and frontend launched in separate terminals.'"
else
run-backend:
	cd backend && if [ -x .venv/bin/python ]; then .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload; else python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload; fi

run-frontend:
	cd frontend/nextjs && npm run dev

run-all:
	( cd backend && if [ -x .venv/bin/python ]; then .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload; else python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload; fi ) &
	cd frontend/nextjs && npm run dev
endif
