"""Evidence selection and quality gates for repository audit recommendations.

Only public source files selected by path heuristics are sent to the audit model.
Recommendations must cite one of those exact files and pass deterministic checks.
"""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any

SAFE_EXTENSIONS = {
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
    ".html", ".htm", ".css", ".scss", ".sass", ".vue", ".svelte",
    ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf",
    ".md", ".go", ".rs", ".java", ".kt", ".kts", ".cs", ".fs",
    ".php", ".rb", ".swift", ".dart", ".sql", ".sh", ".bat", ".ps1",
    ".xml", ".gradle", ".properties",
}
EXCLUDED_DIRS = {
    ".git", ".github-cache", ".venv", "venv", "node_modules", "vendor",
    "dist", "build", "coverage", "__pycache__", ".next", ".nuxt",
    "out", "target", "generated", "third_party", "third-party",
}
EXCLUDED_NAMES = {
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb",
    "poetry.lock", "pipfile.lock", "cargo.lock", "composer.lock",
    "gemfile.lock", "go.sum", "uv.lock",
}
SENSITIVE_PATH = re.compile(
    r"(^|/)(\.env(?:\.|$)|.*secret.*|.*credential.*|.*password.*|"
    r".*private[-_]?key.*|id_rsa(?:\.pub)?|id_ed25519(?:\.pub)?|"
    r".*\.pem$|.*\.p12$|.*\.pfx$|.*\.jks$|.*\.keystore$)",
    re.IGNORECASE,
)
GENERIC_PHRASES = (
    "добавьте в репозиторий базовый",
    "добавить базовый функционал",
    "базовую структуру проекта",
    "добавить основной функционал",
    "улучшить код",
    "улучшить структуру",
    "сделать проект лучше",
    "провести рефакторинг",
    "добавить полезные функции",
    "add basic functionality",
    "add basic structure",
    "improve the code",
    "refactor the project",
)
SEMANTIC_REVIEW_RULES = """Обязательная проверка семантики и полного потока выполнения:
1. Перед выводом о дефекте восстанови цепочку вызовов: кто вызывает функцию, как передаются ошибки и результаты, где находится ближайший обработчик и что видит пользователь. Отсутствие try/catch внутри одной функции само по себе НЕ доказывает необработанное исключение.
2. Для JavaScript/TypeScript проверь await/return, .catch(), try/catch вызывающего кода, Promise.allSettled, error boundaries и обработчики UI. fetch() обычно не отклоняет Promise на HTTP 4xx/5xx: проверь response.ok/status. Различай обнаружение HTTP-ошибки, её распространение вверх и отсутствие пользовательского сообщения — это разные утверждения.
3. Для частичных результатов отдельно проверь, где накапливаются данные и возвращаются ли они при сбое. Если функция выбрасывает ошибку до возврата локального массива, уже прочитанные элементы действительно теряются для вызывающего кода; не называй это «необработанным исключением», если верхний уровень ловит ошибку и показывает её пользователю. Уточняй, теряются ли данные только текущей операции или также успешно завершённые независимые операции.
4. Для GitHub Actions учитывай фактический runner и shell. На Linux/macOS при неуказанном shell стандартный shell — bash с fail-fast (bash -e {0}); явный shell, continue-on-error, if, конструкции ||/&& и поведение pipeline могут менять результат. Не предлагай добавлять set -e как исправление, если fail-fast уже действует. На Windows не переноси Linux defaults без проверки.
5. Для Python и других языков проверяй распространение исключений через вызывающий стек, контекстные менеджеры, finally и механизмы обработки фреймворка; не требуй локальный try/except, если ошибка намеренно обрабатывается выше.
6. Если утверждение зависит от caller/UI/error handler, но соответствующие файлы не переданы в source_files, не делай категоричный вывод «ошибка не обработана» или «пользователь не увидит сообщение». Верни status=skip либо сузь вывод до того, что непосредственно доказано локальным кодом. Не используй GitDiagram/README как доказательство runtime-поведения.
7. Уверенность выше 0.85 допустима только при прямом подтверждении причины, пути выполнения и последствий в доступных исходниках. При неполном call chain уверенность должна быть ниже или рекомендация должна быть пропущена."""

INCOMPLETE_ENDINGS = {
    "и", "или", "для", "с", "со", "в", "во", "на", "к", "ко", "по",
    "из", "от", "до", "при", "чтобы", "который", "которая", "которые",
    "базовый", "базовая", "основной", "основная", "например",
}


def _path_score(path: str) -> tuple[int, str]:
    normalized = path.replace("\\", "/")
    pure = PurePosixPath(normalized)
    name = pure.name.casefold()
    suffix = pure.suffix.casefold()
    parts = [part.casefold() for part in pure.parts]
    score = 0

    # Main application and entry points are the most valuable audit evidence.
    if name in {
        "index.html", "main.py", "app.py", "server.py", "bot.py",
        "main.ts", "main.tsx", "main.js", "app.ts", "app.tsx", "app.js",
        "index.ts", "index.tsx", "index.js", "server.ts", "server.js",
        "program.cs", "main.go", "main.rs",
    }:
        score += 100
    if name in {
        "package.json", "pyproject.toml", "requirements.txt", "go.mod",
        "cargo.toml", "pom.xml", "build.gradle", "composer.json",
        "gemfile", "makefile", "dockerfile",
    }:
        score += 85
    if "test" in name or "spec" in name or "tests" in parts or "__tests__" in parts:
        score += 55
    if any(part in {"src", "app", "server", "api", "lib", "scripts"} for part in parts):
        score += 30
    if ".github" in parts and suffix in {".yml", ".yaml"}:
        score += 45
    if suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".cs"}:
        score += 20
    if len(parts) == 1:
        score += 8
    # Prefer smaller, focused files; path is a stable tiebreaker.
    return score, normalized


def select_source_paths(
    paths: list[str],
    max_files: int = 6,
    preferred_paths: list[str] | None = None,
) -> list[str]:
    """Select high-signal source/config/test files without reading the whole repo."""
    candidates = {path for path in paths if is_safe_source_path(path)}
    preferred = {
        path: index
        for index, path in enumerate(preferred_paths or [])
        if path in candidates
    }
    ranked = sorted(
        candidates,
        key=lambda path: (
            0 if path in preferred else 1,
            preferred.get(path, 10**9),
            -_path_score(path)[0],
            _path_score(path)[1],
        ),
    )
    return ranked[: max(1, min(int(max_files), 12))]


def _numbered_excerpt(text: str, max_chars: int, first_line: int = 1) -> str:
    lines = text.splitlines()
    numbered = [f"{first_line + index:05d} | {line}" for index, line in enumerate(lines)]
    rendered = "\n".join(numbered)
    if len(rendered) <= max_chars:
        return rendered

    # Retain both the beginning (entry points/contracts) and the end (handlers/export paths).
    head_budget = int(max_chars * 0.68)
    tail_budget = max_chars - head_budget - 48
    head = rendered[:head_budget].rsplit("\n", 1)[0]
    tail = rendered[-tail_budget:].split("\n", 1)[-1]
    return head + "\n... [excerpt truncated; omitted middle section] ...\n" + tail


def extract_source_excerpt(path: str, content: str, max_chars: int = 9000) -> str:
    """Keep useful source rather than spending the context budget on HTML/CSS chrome."""
    if not is_safe_source_path(path):
        return ""

    normalized = redact_sensitive_content(
        content.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    )
    suffix = PurePosixPath(path).suffix.casefold()

    if suffix in {".html", ".htm", ".vue", ".svelte"}:
        script_matches = list(re.finditer(
            r"<script\b[^>]*>([\s\S]*?)</script\s*>",
            normalized,
            flags=re.IGNORECASE,
        ))
        if script_matches:
            chunks: list[str] = []
            remaining = max_chars
            for index, match in enumerate(script_matches, start=1):
                body = match.group(1).strip()
                if not body or remaining <= 500:
                    continue
                start_line = normalized.count("\n", 0, match.start(1)) + 1
                header = f"[script block {index}; source line {start_line}]\n"
                excerpt = _numbered_excerpt(body, max(500, remaining - len(header)), start_line)
                chunk = header + excerpt
                chunks.append(chunk)
                remaining -= len(chunk) + 2
            selected = "\n\n".join(chunks)
            if selected:
                return selected[:max_chars]

    return _numbered_excerpt(normalized, max_chars)


def _decode_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^\`\`\`(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*\`\`\`$", "", text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("model did not return a JSON object")
        payload = json.loads(text[start : end + 1])
    if not isinstance(payload, dict):
        raise ValueError("model response is not a JSON object")
    return payload


def _text(payload: dict[str, Any], key: str, minimum: int, maximum: int) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"missing text field: {key}")
    value = re.sub(r"\s+", " ", value).strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError(f"invalid length for {key}")
    return value


def _has_incomplete_ending(value: str) -> bool:
    words = re.findall(r"[\w-]+", value.casefold())
    return bool(words and words[-1] in INCOMPLETE_ENDINGS)


def normalize_source_quote(value: str) -> str:
    """Normalize a verbatim quote and remove the line-number prefix used in excerpts."""
    without_line_numbers = re.sub(r"(?m)^\s*\d{5}\s+\|\s?", "", str(value or ""))
    return re.sub(r"\s+", " ", without_line_numbers).strip().casefold()


def source_quote_matches(quote: str, source_text: str, minimum: int = 12) -> bool:
    """Require a claimed source quote to occur verbatim in the supplied excerpt."""
    normalized_quote = normalize_source_quote(quote)
    normalized_source = normalize_source_quote(source_text)
    return len(normalized_quote) >= minimum and normalized_quote in normalized_source


def review_decision_is_actionable(review: dict[str, Any] | None) -> bool:
    """Only a high-confidence independent review that verified a missing fix is actionable."""
    if not isinstance(review, dict):
        return False
    try:
        confidence = float(review.get("confidence"))
    except (TypeError, ValueError):
        return False
    return (
        str(review.get("verdict", "")).strip().casefold() == "apply"
        and str(review.get("source_check", "")).strip().casefold() == "missing_confirmed"
        and 0.85 <= confidence <= 1.0
    )


def validate_recommendation(
    raw: str,
    allowed_source_paths: set[str],
    min_confidence: float = 0.72,
    source_files: dict[str, str] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Return a recommendation only when it is complete, specific and evidence-backed."""
    try:
        payload = _decode_json(raw)
    except (ValueError, json.JSONDecodeError) as exc:
        return None, str(exc)

    status = str(payload.get("status", "recommendation")).strip().casefold()
    if status == "skip":
        reason = payload.get("reason")
        reason = re.sub(r"\s+", " ", str(reason or "insufficient evidence")).strip()
        return None, f"model skipped: {reason[:240]}"

    try:
        title = _text(payload, "title", 8, 110)
        problem = _text(payload, "problem", 35, 650)
        change = _text(payload, "change", 35, 650)
        verification = _text(payload, "verification", 12, 300)
        confidence = float(payload.get("confidence"))
    except (TypeError, ValueError) as exc:
        return None, str(exc)

    if not 0.0 <= confidence <= 1.0:
        return None, "confidence must be between 0 and 1"
    if confidence < min_confidence:
        return None, f"confidence below threshold ({confidence:.2f} < {min_confidence:.2f})"

    combined = " ".join((title, problem, change)).casefold()
    if any(phrase in combined for phrase in GENERIC_PHRASES):
        return None, "generic or template recommendation"
    for field_name, value in (
        ("title", title), ("problem", problem), ("change", change),
        ("verification", verification),
    ):
        if _has_incomplete_ending(value):
            return None, f"incomplete {field_name} field"

    evidence = payload.get("evidence")
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 3:
        return None, "recommendation must cite 1–3 evidence files"

    cleaned_evidence: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in evidence:
        if not isinstance(item, dict):
            return None, "invalid evidence item"
        path = str(item.get("path") or "").strip()
        detail = re.sub(r"\s+", " ", str(item.get("detail") or "")).strip()
        quote = str(item.get("quote") or "").strip()
        if path not in allowed_source_paths:
            return None, f"evidence path was not supplied to the model: {path[:120]}"
        if path in seen:
            continue
        if not 15 <= len(detail) <= 350:
            return None, f"evidence detail is too short or too long for {path}"
        if source_files is not None and not source_quote_matches(quote, source_files.get(path, "")):
            return None, f"evidence quote is missing or does not match supplied source: {path[:120]}"
        seen.add(path)
        cleaned = {"path": path, "detail": detail}
        if quote:
            cleaned["quote"] = quote[:350]
        cleaned_evidence.append(cleaned)

    if not cleaned_evidence:
        return None, "no valid evidence remained"

    return {
        "title": title,
        "problem": problem,
        "evidence": cleaned_evidence,
        "change": change,
        "verification": verification,
        "confidence": confidence,
    }, ""


def render_recommendation(recommendation: dict[str, Any]) -> str:
    evidence = "\n".join(
        f"• {item['path']} — {item['detail']}"
        for item in recommendation["evidence"]
    )
    return (
        f"🎯 {recommendation['title']}\n\n"
        f"⚠️ Проблема: {recommendation['problem']}\n\n"
        f"🔎 Подтверждение:\n{evidence}\n\n"
        f"🛠 Предлагаемое изменение: {recommendation['change']}\n\n"
        f"✅ Проверка: {recommendation['verification']}\n"
        f"Уверенность модели: {round(recommendation['confidence'] * 100)}%"
    )


# These names are intentionally narrow: arbitrary documentation is not source evidence.
SPECIAL_FILENAMES = {
    "dockerfile", "makefile", "gemfile", "pipfile", "procfile",
    "requirements.txt", "requirements-dev.txt", "requirements-test.txt",
}


def is_safe_source_path(path: str) -> bool:
    """Fail closed on credentials, generated folders, docs, locks and binary assets."""
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if (
        not normalized
        or normalized.startswith("/")
        or any(part == ".." for part in PurePosixPath(normalized).parts)
        or SENSITIVE_PATH.search(normalized)
    ):
        return False
    parts = [part.casefold() for part in PurePosixPath(normalized).parts]
    if any(part in EXCLUDED_DIRS for part in parts):
        return False
    name = parts[-1]
    if name.startswith("readme") or name in EXCLUDED_NAMES:
        return False
    if name.endswith((".min.js", ".min.css", ".map")):
        return False
    suffix = PurePosixPath(name).suffix.casefold()
    return name in SPECIAL_FILENAMES or (suffix in SAFE_EXTENSIONS and suffix != ".md")

def redact_sensitive_content(content: str) -> str:
    """Redact common hard-coded credentials before sending public code to an LLM."""
    content = re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----",
        "[private key redacted]",
        content,
        flags=re.IGNORECASE,
    )
    content = re.sub(
        r'(?i)(api[_-]?key|access[_-]?token|client[_-]?secret|password|secret|authorization)(\s*[:=]\s*)("[^"\n]{8,}"|\x27[^\x27\n]{8,}\x27)',
        r'\1\2"<redacted>"',
        content,
    )
    content = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{16,}", "Bearer <redacted>", content)
    content = re.sub(r"\bAIza[0-9A-Za-z_-]{30,}\b", "<redacted-google-api-key>", content)
    content = re.sub(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b", "<redacted-github-token>", content)
    return content



def select_file_index_paths(
    paths: list[str],
    *,
    preferred_paths: list[str] | None = None,
    max_paths: int = 100,
) -> list[str]:
    """Choose the bounded candidate set shown to the model in the compact tree."""
    safe_paths = list(dict.fromkeys(path for path in paths if is_safe_source_path(path)))
    preferred = {
        path: index
        for index, path in enumerate(preferred_paths or [])
        if path in safe_paths
    }
    ranked = sorted(
        safe_paths,
        key=lambda path: (
            0 if path in preferred else 1,
            preferred.get(path, 10**9),
            -_path_score(path)[0],
            _path_score(path)[1],
        ),
    )
    return ranked[: max(1, min(int(max_paths), 250))]


def build_compact_file_tree(
    paths: list[str],
    *,
    preferred_paths: list[str] | None = None,
    max_paths: int = 100,
    max_chars: int = 7000,
) -> str:
    """Build a bounded, source-only directory tree for an LLM file-selection pass."""
    chosen = select_file_index_paths(
        paths,
        preferred_paths=preferred_paths,
        max_paths=max_paths,
    )
    safe_count = len({path for path in paths if is_safe_source_path(path)})

    tree: dict[str, Any] = {}
    for path in chosen:
        node = tree
        parts = PurePosixPath(path).parts
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                break
            node = child
        else:
            node[parts[-1]] = None

    lines = [f"Source/config/test tree ({len(chosen)} of {safe_count} candidate files):"]

    def render(node: dict[str, Any], depth: int = 0) -> None:
        for name in sorted(node, key=lambda item: (node[item] is None, item.casefold())):
            value = node[name]
            suffix = "/" if isinstance(value, dict) else ""
            line = f"{'  ' * depth}{name}{suffix}"
            if sum(len(item) + 1 for item in lines) + len(line) > max_chars:
                lines.append("… [tree truncated; remaining paths omitted]")
                return
            lines.append(line)
            if isinstance(value, dict):
                render(value, depth + 1)
                if lines[-1].startswith("… [tree truncated"):
                    return

    render(tree)
    if len(chosen) < safe_count:
        lines.append(f"[{safe_count - len(chosen)} additional candidate files not shown]")
    return "\n".join(lines)[:max_chars]

def gitdiagram_candidate_paths(
    markdown: str,
    allowed_paths: list[str] | set[str],
    max_paths: int = 40,
) -> list[str]:
    """Return only exact, safe repository paths actually mentioned by GitDiagram."""
    if not isinstance(markdown, str) or not markdown.strip():
        return []
    matches: list[tuple[int, str]] = []
    for path in set(allowed_paths):
        if not is_safe_source_path(path):
            continue
        position = markdown.find(path)
        if position >= 0:
            matches.append((position, path))
    matches.sort(key=lambda item: (item[0], item[1]))
    return [path for _position, path in matches[:max(1, min(int(max_paths), 100))]]


def compact_gitdiagram_summary(markdown: str, max_chars: int = 3500) -> str:
    """Keep GitDiagram's overview/component hints, dropping its bulky Mermaid graph."""
    if not isinstance(markdown, str):
        return ""
    text = re.sub(
        r"\x60{3}(?:mermaid|text)[\s\S]*?\x60{3}",
        "",
        markdown,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"(?m)^.*(?:Sponsored by|Video tour|Interactive diagram:).*$", "", text)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max(0, int(max_chars))]


def parse_selected_source_paths(
    raw: str,
    allowed_paths: set[str],
    max_files: int = 6,
) -> list[str]:
    """Validate the LLM's requested paths against the exact live GitHub tree."""
    try:
        payload = _decode_json(raw)
    except (ValueError, json.JSONDecodeError):
        return []
    proposed = payload.get("paths", payload.get("files", []))
    if not isinstance(proposed, list):
        return []

    selected: list[str] = []
    limit = max(1, min(int(max_files), 12))
    for item in proposed:
        if not isinstance(item, str):
            continue
        path = item.strip()
        if path in allowed_paths and is_safe_source_path(path) and path not in selected:
            selected.append(path)
        if len(selected) >= limit:
            break
    return selected
