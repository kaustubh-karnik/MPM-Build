"""Ranked repo map, the repo_map tool, and the syntax check after edits."""

import asyncio
import shutil
from pathlib import Path

import pytest

from app.agent import lint, repomap
from app.agent.sandbox import LocalSandbox
from app.agent.tools import files, misc
from app.agent.tools.base import ToolContext

FIXTURES = Path(__file__).parent / "fixtures"


def _ctx(root: Path) -> ToolContext:
    async def emit(_t, _d):
        return 0

    async def cancelled():
        return False

    return ToolContext("s", root, "HEAD", {}, {}, LocalSandbox(), emit, cancelled)


def _layered_repo(root: Path) -> Path:
    """core.py is used by everything, helpers.py by one file, cli.py by nobody."""
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "core.py").write_text(
        "class Engine:\n    def __init__(self, size: int):\n        self.size = size\n\n"
        "    def run(self, job):\n        return job\n\n    def _secret(self):\n        pass\n\n\n"
        "def make_engine(size: int = 3) -> Engine:\n    return Engine(size)\n\n\nTIMEOUT_SECONDS = 30\n",
        encoding="utf-8",
    )
    (root / "pkg" / "helpers.py").write_text(
        "from pkg.core import Engine, make_engine\n\n\ndef format_job(job):\n    return str(job)\n\n\n"
        "def boot():\n    return make_engine(Engine(1).size)\n",
        encoding="utf-8",
    )
    for name in ("api", "worker", "jobs"):
        (root / "pkg" / f"{name}.py").write_text(
            f"from pkg.core import make_engine, Engine\n\n\ndef handle_{name}(job):\n"
            f"    engine: Engine = make_engine()\n    return engine.run(job)\n",
            encoding="utf-8",
        )
    (root / "pkg" / "cli.py").write_text(
        "from pkg.helpers import format_job\n\n\ndef main():\n    print(format_job(1))\n", encoding="utf-8"
    )
    (root / "web").mkdir()
    (root / "web" / "cart.ts").write_text(
        "export interface CartItem { price: number }\n\nexport function cartTotal(items: CartItem[]): number {\n"
        "  return items.reduce((s, i) => s + i.price, 0);\n}\n\nexport const addItem = (items: CartItem[], item: CartItem) => [...items, item];\n",
        encoding="utf-8",
    )
    (root / "web" / "page.ts").write_text("import { cartTotal, CartItem } from './cart';\nconst xs: CartItem[] = [];\nconsole.log(cartTotal(xs));\n", encoding="utf-8")
    return root


def test_most_depended_on_file_ranks_first(tmp_path):
    root = _layered_repo(tmp_path)
    infos = repomap.scan_repo(root, [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()])
    scores = repomap.rank(infos)
    order = sorted(scores, key=lambda p: -scores[p])
    assert order[0] == "pkg/core.py"
    assert scores["pkg/helpers.py"] > scores["pkg/cli.py"]
    assert scores["web/cart.ts"] > scores["web/page.ts"]

    names = {d.name for d in infos["web/cart.ts"].defs}
    assert {"CartItem", "cartTotal", "addItem"} <= names

    text, _ = repomap.render(infos, scores, 1024)
    assert text.splitlines()[0] == "pkg/core.py:"
    assert "class Engine:" in text and "def make_engine(size: int = 3) -> Engine:" in text
    assert "_secret" not in text, "private helpers nobody else uses are left out"
    assert "TIMEOUT_SECONDS" not in text, "constants nobody else uses are left out"
    assert "    2│ def __init__(self, size: int):" in text, "methods are indented under their class"


def test_budget_and_focus(tmp_path):
    root = _layered_repo(tmp_path)
    small = repomap.build_repo_map(root, max_tokens=100)
    assert "pkg/core.py:" in small and "more source files not shown" in small
    assert len(small) < 2500

    focused = repomap.build_repo_map(root, max_tokens=300, focus=["format_job"])
    code = focused.split("Code most related to the focus:\n", 1)[1]
    files_in_order = [line[:-1] for line in code.splitlines() if line.endswith(":") and not line.startswith(" ")]
    assert files_in_order[:2] == ["pkg/helpers.py", "pkg/cli.py"], "the definer, then its users, come first"

    by_path = repomap.build_repo_map(root, max_tokens=300, focus=["web"])
    assert by_path.split("focus:\n", 1)[1].startswith(("web/cart.ts:", "web/page.ts:"))


def test_map_tokens_by_window():
    assert repomap.map_tokens_for(None) == repomap.DEFAULT_MAP_TOKENS
    assert repomap.map_tokens_for(8192) == 400
    assert repomap.map_tokens_for(200_000) == 2048


def test_repo_map_tool_and_session_prefix(tmp_path):
    repo = tmp_path / "shop"
    shutil.copytree(FIXTURES / "py_shop", repo, ignore=shutil.ignore_patterns("__pycache__"))
    result = asyncio.run(misc.repo_map(_ctx(repo), {"focus": ["apply_discount"]}))
    body = result.content.split("focus:\n", 1)[1]
    assert body.startswith("shop/payments.py:")
    assert "shop/orders.py:" in body
    assert "repo map for apply_discount" == result.summary


@pytest.mark.parametrize(
    ("rel", "text", "bad"),
    [
        ("a.py", "def f(:\n    pass\n", True),
        ("a.py", "def f():\n    return '\\d'\n", False),
        ("data.json", '{"a": 1,}', True),
        ("tsconfig.json", '{ // comments allowed\n "a": 1 }', False),
        ("pyproject.toml", "[tool\nname = 1", True),
        ("notes.md", "def f(:", False),
    ],
)
def test_check_text(rel, text, bad):
    assert (lint.check_text(rel, text) is not None) is bad


def test_edit_reports_syntax_errors_but_keeps_the_change(tmp_path):
    path = tmp_path / "app.py"
    path.write_text("def total(a, b):\n    return a + b\n", encoding="utf-8")
    ctx = _ctx(tmp_path)
    broken = asyncio.run(files.edit_file(ctx, {"path": "app.py", "old_text": "return a + b", "new_text": "return (a + b"}))
    assert "Syntax check failed" in broken.content and "line" in broken.content
    assert broken.data["syntaxError"] and broken.summary.endswith("(syntax error)")
    assert "return (a + b" in path.read_text(encoding="utf-8"), "the edit is kept so the agent can fix it"

    still = asyncio.run(files.edit_file(ctx, {"path": "app.py", "old_text": "def total", "new_text": "def grand_total"}))
    assert "already had a syntax error" in still.content

    fixed = asyncio.run(files.edit_file(ctx, {"path": "app.py", "old_text": "return (a + b", "new_text": "return a + b"}))
    assert fixed.data["syntaxError"] is None and "Syntax" not in fixed.content

    created = asyncio.run(files.write_file(ctx, {"path": "cfg.json", "content": "{nope"}))
    assert created.data["syntaxError"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_node_check(tmp_path):
    path = tmp_path / "a.js"
    path.write_text("function f( {\n", encoding="utf-8")
    error = lint.check_file(path, "a.js", path.read_text())
    assert error and str(tmp_path) not in error
    path.write_text("function f() { return 1 }\n", encoding="utf-8")
    assert lint.check_file(path, "a.js", path.read_text()) is None
