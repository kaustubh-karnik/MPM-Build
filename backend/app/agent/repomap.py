"""A ranked map of the repository's code, in the style of Aider's repo map.

Every source file is scanned for the names it defines (classes, functions, methods, types) and the identifiers it
uses. File A "references" file B when A uses a name that B defines. PageRank over that graph puts the files the rest
of the code depends on at the top; the map then lists each top file with the signatures of what it defines, until a
token budget is spent. With a focus (paths or symbol names) the ranking is personalized towards them, which makes the
same machinery a just-in-time retrieval tool.

No embeddings and no index on disk: it is cheap enough to build when a session starts, and it lives in the system
prompt, so it stays fixed for the whole session (good for prompt caching).
"""

from __future__ import annotations

import ast
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from app.agent.tools.base import is_binary, project_files

CHARS_PER_TOKEN = 4
DEFAULT_MAP_TOKENS = 1024
MAX_MAP_TOKENS = 4096
MAX_FILES = 4000
MAX_FILE_BYTES = 256_000
SCAN_SECONDS = 8.0
MAX_DEFS_PER_FILE = 14
MAX_SIGNATURE_CHARS = 140
MIN_NAME_LENGTH = 3
# Names defined in many files ("run", "get", "main") say nothing about structure.
MAX_DEFINERS = 6
PAGERANK_ITERATIONS = 40
DAMPING = 0.85

CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".kts", ".scala", ".cs",
    ".rb", ".php", ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".m", ".dart", ".lua", ".ex", ".exs", ".vue", ".svelte",
}  # fmt: skip

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_KEYWORDS = set(
    "self cls this true false none null undefined return import from export default const let var function class def "
    "async await yield if else elif for while try except catch finally raise throw new delete typeof instanceof with "
    "pass break continue lambda and not public private protected static void int str bool float string number any "
    "package func type struct interface impl trait enum match case fn pub mut use mod super print len list dict set "
    "object args kwargs value values key keys item items data result results error err ctx request response".split()
)

# Definition patterns for languages without a parser here. Group "name" is the defined name; the whole line is shown.
_DEF_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "js": [
        re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(?P<name>[A-Za-z_$][\w$]*)\s*\("),
        re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+(?P<name>[A-Za-z_$][\w$]*)"),
        re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=>"),
        re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+(?P<name>[A-Za-z_$][\w$]*)"),
        re.compile(r"^\s+(?:public\s+|private\s+|protected\s+|static\s+|async\s+|readonly\s+)*(?P<name>[A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::\s*[^{]+)?\{\s*$"),
    ],
    "go": [
        re.compile(r"^func\s+(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_]\w*)\s*[\[(]"),
        re.compile(r"^type\s+(?P<name>[A-Za-z_]\w*)\s+"),
    ],
    "rs": [
        re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(?P<name>[A-Za-z_]\w*)"),
        re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|union)\s+(?P<name>[A-Za-z_]\w*)"),
        re.compile(r"^\s*impl(?:<[^>]*>)?\s+(?:[\w:<>, ]+\s+for\s+)?(?P<name>[A-Za-z_]\w*)"),
    ],
    "jvm": [
        re.compile(r"^\s*(?:(?:public|private|protected|internal|abstract|final|sealed|open|data|static|partial)\s+)*(?:class|interface|enum|record|object|struct)\s+(?P<name>[A-Za-z_]\w*)"),
        re.compile(r"^\s+(?:(?:public|private|protected|internal|static|final|abstract|override|suspend|async|virtual)\s+)+[\w<>\[\], ?]*?\s*(?P<name>[A-Za-z_]\w*)\s*\([^;]*$"),
        re.compile(r"^\s*(?:(?:private|public|internal|override|suspend)\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(?P<name>[A-Za-z_]\w*)\s*\("),
    ],
    "rb": [
        re.compile(r"^\s*(?:class|module)\s+(?P<name>[A-Z]\w*)"),
        re.compile(r"^\s*def\s+(?:self\.)?(?P<name>[A-Za-z_]\w*[?!]?)"),
    ],
    "php": [
        re.compile(r"^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+(?P<name>[A-Za-z_]\w*)"),
        re.compile(r"^\s*(?:(?:public|private|protected|static|abstract|final)\s+)*function\s+(?P<name>[A-Za-z_]\w*)"),
    ],
    "c": [
        re.compile(r"^(?:[A-Za-z_][\w\s\*&:<>,]*?\s+\**)(?P<name>[A-Za-z_][\w:~]*)\s*\([^;]*\)\s*(?:const\s*)?\{?\s*$"),
        re.compile(r"^\s*(?:typedef\s+)?(?:struct|class|enum|union)\s+(?P<name>[A-Za-z_]\w*)"),
    ],
    "generic": [
        re.compile(r"^\s*(?:export\s+)?(?:pub\s+)?(?:def|defp|func|function|fn|class|struct|interface|module)\s+(?P<name>[A-Za-z_][\w.]*)"),
    ],
}
_FAMILY = {
    ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js", ".ts": "js", ".tsx": "js", ".vue": "js", ".svelte": "js",
    ".go": "go", ".rs": "rs", ".java": "jvm", ".kt": "jvm", ".kts": "jvm", ".scala": "jvm", ".cs": "jvm", ".dart": "jvm",
    ".rb": "rb", ".php": "php", ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c", ".hpp": "c", ".m": "c",
}  # fmt: skip


@dataclass
class Definition:
    name: str
    line: int
    signature: str
    depth: int = 0  # 1 for methods inside a class
    constant: bool = False  # module-level CONSTANT: only shown when other files use it


@dataclass
class FileInfo:
    path: str
    defs: list[Definition] = field(default_factory=list)
    refs: Counter[str] = field(default_factory=Counter)
    lines: int = 0


def map_tokens_for(context_window: int | None) -> int:
    """How much of the system prompt the map may use, by the model's context window."""
    if not context_window:
        return DEFAULT_MAP_TOKENS
    if context_window <= 16_384:
        return 400
    if context_window >= 128_000:
        return 2048
    return DEFAULT_MAP_TOKENS


def _signature(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_SIGNATURE_CHARS else text[: MAX_SIGNATURE_CHARS - 1] + "…"


def _python_defs(content: str) -> list[Definition] | None:
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return None
    lines = content.splitlines()

    def header(node: ast.AST) -> str:
        start = node.lineno - 1  # type: ignore[attr-defined]
        body_start = node.body[0].lineno - 1 if getattr(node, "body", None) else start + 1  # type: ignore[attr-defined]
        text = " ".join(line.strip() for line in lines[start : max(start + 1, min(body_start, start + 6))])
        text = text.split("#", 1)[0] if "#" in text and '"' not in text and "'" not in text else text
        return _signature(text.rstrip())

    defs: list[Definition] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defs.append(Definition(node.name, node.lineno, header(node)))
            if isinstance(node, ast.ClassDef):
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                        not child.name.startswith("_") or child.name == "__init__"
                    ):
                        defs.append(Definition(child.name, child.lineno, header(child), depth=1))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id.isupper() and len(target.id) >= MIN_NAME_LENGTH:
                    text = lines[node.lineno - 1].split("  #", 1)[0].strip()[:80]
                    defs.append(Definition(target.id, node.lineno, _signature(text), constant=True))
    return defs


def _regex_defs(content: str, family: str) -> list[Definition]:
    patterns = _DEF_PATTERNS.get(family, []) + _DEF_PATTERNS["generic"]
    defs: list[Definition] = []
    seen: set[tuple[str, int]] = set()
    for number, line in enumerate(content.splitlines(), start=1):
        if len(line) > 400 or not line.strip() or line.lstrip().startswith(("//", "#", "*", "/*")):
            continue
        for pattern in patterns:
            match = pattern.match(line)
            if not match:
                continue
            name = match.group("name")
            if name in _KEYWORDS or (name, number) in seen:
                break
            seen.add((name, number))
            indented = line[:1].isspace()
            defs.append(Definition(name, number, _signature(line.strip().rstrip("{").rstrip()), depth=1 if indented else 0))
            break
    return defs


_SCAN_CACHE: dict[tuple[str, int, int], FileInfo | None] = {}
_SCAN_CACHE_MAX = 20_000


def scan_file(worktree: Path, rel: str) -> FileInfo | None:
    path = worktree / rel
    suffix = path.suffix.lower()
    if suffix not in CODE_EXTENSIONS:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key in _SCAN_CACHE:
        return _SCAN_CACHE[key]
    info = _scan_file(path, rel, suffix, stat.st_size)
    if len(_SCAN_CACHE) >= _SCAN_CACHE_MAX:
        _SCAN_CACHE.clear()
    _SCAN_CACHE[key] = info
    return info


def _scan_file(path: Path, rel: str, suffix: str, size: int) -> FileInfo | None:
    try:
        if size > MAX_FILE_BYTES or is_binary(path):
            return None
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    defs = _python_defs(content) if suffix == ".py" else None
    if defs is None:
        defs = _regex_defs(content, _FAMILY.get(suffix, "generic"))
    refs = Counter(
        token for token in _IDENT_RE.findall(content) if len(token) >= MIN_NAME_LENGTH and token.lower() not in _KEYWORDS
    )
    for definition in defs:  # a definition isn't a use of itself
        if refs[definition.name] > 0:
            refs[definition.name] -= 1
    return FileInfo(rel, defs, +refs, content.count("\n") + 1)


def scan_repo(worktree: Path, files: list[str] | None = None) -> dict[str, FileInfo]:
    started = time.monotonic()
    infos: dict[str, FileInfo] = {}
    candidates = [f for f in (files if files is not None else project_files(worktree)) if Path(f).suffix.lower() in CODE_EXTENSIONS]
    for rel in candidates[:MAX_FILES]:
        if time.monotonic() - started > SCAN_SECONDS:
            break
        info = scan_file(worktree, rel)
        if info is not None:
            infos[rel] = info
    return infos


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return (
        "/tests/" in f"/{path.lower()}" or "/test/" in f"/{path.lower()}" or "/__tests__/" in f"/{path.lower()}"
        or name.startswith("test_") or ".test." in name or ".spec." in name or name.endswith("_test.go")
    )  # fmt: skip


def rank(infos: dict[str, FileInfo], focus_paths: set[str] | None = None, focus_names: set[str] | None = None) -> dict[str, float]:
    """PageRank over "uses a name defined in" edges, optionally personalized towards a focus."""
    focus_paths = focus_paths or set()
    focus_names = focus_names or set()
    definers: dict[str, set[str]] = defaultdict(set)
    for path, info in infos.items():
        for definition in info.defs:
            if len(definition.name) >= MIN_NAME_LENGTH:
                definers[definition.name].add(path)
    edges: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for path, info in infos.items():
        for name, count in info.refs.items():
            targets = definers.get(name)
            if not targets or len(targets) > MAX_DEFINERS:
                continue
            weight = math.sqrt(count)
            if name in focus_names:
                weight *= 10
            elif name.startswith("_"):
                weight *= 0.1
            for target in targets:
                if target != path:
                    edges[path][target] += weight / len(targets)

    nodes = list(infos)
    if not nodes:
        return {}
    personal = {}
    for path in nodes:
        bias = 1.0
        if path in focus_paths:
            bias = 100.0
        elif focus_names and any(d.name in focus_names for d in infos[path].defs):
            bias = 50.0
        elif _is_test(path):
            bias = 0.3
        personal[path] = bias
    total = sum(personal.values())
    personal = {p: v / total for p, v in personal.items()}
    scores = dict(personal)
    out_weight = {p: sum(targets.values()) for p, targets in edges.items()}
    for _ in range(PAGERANK_ITERATIONS):
        dangling = sum(scores[p] for p in nodes if not out_weight.get(p))
        nxt = {p: (1 - DAMPING) * personal[p] + DAMPING * dangling * personal[p] for p in nodes}
        for source, targets in edges.items():
            share = DAMPING * scores[source] / out_weight[source]
            for target, weight in targets.items():
                nxt[target] += share * weight
        scores = nxt
    return scores


def _used_names(infos: dict[str, FileInfo]) -> Counter[str]:
    """How many other files use each name: methods and functions nobody calls are dropped first."""
    used: Counter[str] = Counter()
    for info in infos.values():
        for name in info.refs:
            used[name] += 1
    return used


def _minor(definition: Definition) -> bool:
    """Constants and private helpers: shown only when another file uses them."""
    name = definition.name
    return definition.constant or (name.startswith("_") and not (name.startswith("__") and name.endswith("__")))


def render(
    infos: dict[str, FileInfo], scores: dict[str, float], max_tokens: int, *, pinned: list[str] | None = None
) -> tuple[str, int]:
    """The map text within the budget, and how many files with definitions it left out."""
    budget = max(200, max_tokens * CHARS_PER_TOKEN)
    used = _used_names(infos)
    ordered = sorted((p for p in infos if infos[p].defs), key=lambda p: (-scores.get(p, 0.0), p))
    if pinned:  # focused files go first, in the given order, whatever their rank
        first = [p for p in dict.fromkeys(pinned) if p in infos and infos[p].defs]
        ordered = first + [p for p in ordered if p not in set(first)]
    out: list[str] = []
    size = 0
    shown = 0
    for path in ordered:
        info = infos[path]
        defs = [d for d in info.defs if not _minor(d) or used.get(d.name, 0) >= 2]
        if not defs:
            continue
        if len(defs) > MAX_DEFS_PER_FILE:
            keep = sorted(defs, key=lambda d: (d.depth, -used.get(d.name, 0), d.line))[:MAX_DEFS_PER_FILE]
            keep_ids = {id(d) for d in keep}
            hidden = len(defs) - len(keep)
            defs = [d for d in defs if id(d) in keep_ids]
        else:
            hidden = 0
        block = [f"{path}:"]
        block += [f"{'    ' if d.depth else '  '}{d.line}│ {d.signature}" for d in defs]
        if hidden:
            block.append(f"  … {hidden} more definitions")
        text = "\n".join(block)
        if size + len(text) + 1 > budget:
            if shown == 0:  # always show something, even if it's a single big file
                text = text[: budget - 2] + "…"
                out.append(text)
                shown = 1
            break
        out.append(text)
        size += len(text) + 1
        shown += 1
    return "\n".join(out), len(ordered) - shown


def layout_summary(files: list[str]) -> str:
    """One-line overview of the repository: size and dominant file types."""
    extensions = Counter(Path(f).suffix.lower() for f in files if Path(f).suffix)
    top = ", ".join(f"{ext} ({n})" for ext, n in extensions.most_common(6))
    return f"{len(files)} files. Most common types: {top}" if top else f"{len(files)} files."


def directory_outline(files: list[str], max_lines: int = 40) -> str:
    dirs: Counter[str] = Counter()
    top_files = []
    for rel in files:
        parts = rel.split("/")
        if len(parts) == 1:
            top_files.append(rel)
        else:
            dirs[parts[0]] += 1
    lines = sorted(top_files)[:20] + [f"{name}/  ({count} files)" for name, count in sorted(dirs.items())]
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"… {len(lines) - max_lines} more entries"]
    return "\n".join(lines)


def build_repo_map(worktree: Path, *, max_tokens: int = DEFAULT_MAP_TOKENS, focus: list[str] | None = None) -> str:
    """Overview + ranked code map, sized for the system prompt (or a focused map for the repo_map tool)."""
    files = project_files(worktree)
    if not files:
        return "(empty repository)"
    infos = scan_repo(worktree, files)
    focus_paths: set[str] = set()
    focus_names: set[str] = set()
    for item in focus or []:
        item = str(item).strip().replace("\\", "/").strip("/")
        if not item:
            continue
        paths = {p for p in infos if p == item or p.startswith(item + "/")}
        if paths:
            focus_paths |= paths
        elif "/" not in item:
            focus_names.add(item.rsplit(".", 1)[-1])  # "Cart.total" -> "total"
    scores = rank(infos, focus_paths, focus_names)
    max_tokens = max(100, min(int(max_tokens), MAX_MAP_TOKENS))
    by_score = sorted(infos, key=lambda p: -scores.get(p, 0.0))
    definers = [p for p in by_score if any(d.name in focus_names for d in infos[p].defs)]
    users = [p for p in by_score if p not in definers and any(name in infos[p].refs for name in focus_names)]
    pinned = sorted(focus_paths, key=lambda p: -scores.get(p, 0.0)) + definers + users
    code_map, left_out = render(infos, scores, max_tokens, pinned=pinned)
    parts = [layout_summary(files)]
    if not focus:
        parts.append(directory_outline(files))
    if code_map:
        heading = "Code most related to the focus" if focus else "Key code, most depended-on first (line│ definition)"
        parts.append(f"{heading}:\n{code_map}")
        if left_out:
            parts.append(f"… {left_out} more source files not shown (repo_map with a focus, glob or grep to see them).")
    return "\n\n".join(parts)
