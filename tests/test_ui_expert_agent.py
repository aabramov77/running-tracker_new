"""Агент «Эксперт UI» и команда /ui-design (change ui-expert-agent, задача 4.3).

Без PyYAML: frontmatter разбирается построчно и регулярными выражениями —
tools умещается в одну строку, hooks — многострочный блок (design, решение 2).
Проверяется спека ui-design, «Агент пишет только макеты»: запись только через
хук-гард, макеты безопасны (design, решение 4).
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT = REPO / ".claude" / "agents" / "ui-expert.md"
SKILL = REPO / ".claude" / "skills" / "ui-design" / "SKILL.md"
GUARD = REPO / ".claude" / "hooks" / "ui_expert_write_guard.py"
DOCS_UI = REPO / "docs" / "ui"
MOCKUPS = DOCS_UI / "mockups"
CHANGE_DIR = REPO / "openspec" / "changes" / "ui-expert-agent"

# Инструменты агента (design, решение 2): чтение, запись в макеты, поиск,
# источники и просмотр стенда. Командной строки, других агентов и GitHub
# в нём нет и быть не должно (спека ui-design, «Агент пишет только макеты»).
ALLOWED_TOOLS = {
    "Read", "Grep", "Glob", "Write", "Edit", "WebSearch", "WebFetch",
    "mcp__Claude_Browser__preview_start", "mcp__Claude_Browser__preview_stop",
    "mcp__Claude_Browser__navigate", "mcp__Claude_Browser__read_page",
    "mcp__Claude_Browser__find", "mcp__Claude_Browser__get_page_text",
    "mcp__Claude_Browser__computer", "mcp__Claude_Browser__form_input",
    "mcp__Claude_Browser__resize_window", "mcp__Claude_Browser__javascript_tool",
    "mcp__Claude_Browser__read_console_messages", "mcp__Claude_Browser__browser_batch",
}


def _frontmatter_text(path):
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
    assert match, f"{path.name}: нет frontmatter"
    return match.group(1), text[match.end():]


def _flat_frontmatter(front):
    """Плоские пары ключ: значение; многострочные блоки игнорируются."""
    flat = {}
    for line in front.splitlines():
        if ":" in line and not line.startswith((" ", "-", "\t")):
            key, _, value = line.partition(":")
            flat[key.strip()] = value.strip()
    return flat


# ── Агент ────────────────────────────────────────────────────────────────────

def test_agent_tools_are_from_the_allowed_list():
    front, _ = _frontmatter_text(AGENT)
    line = re.search(r"^tools: (.+)$", front, flags=re.MULTILINE)
    assert line, "у агента не задан tools"
    tools = [t.strip() for t in line.group(1).split(",")]
    assert set(tools) <= ALLOWED_TOOLS, \
        f"инструменты вне списка решения 2: {sorted(set(tools) - ALLOWED_TOOLS)}"
    for required in ("Write", "Edit", "Read", "WebFetch"):
        assert required in tools, f"агенту нужен инструмент {required}"


def test_agent_has_the_write_guard_hook():
    front, _ = _frontmatter_text(AGENT)
    assert 'matcher: "Write|Edit"' in front, "хук должен стоять на Write|Edit"
    assert "ui_expert_write_guard.py" in front, "хук должен звать гарда"
    assert "onFailure: block" in front, "не запустившийся гард обязан блокировать"
    assert GUARD.exists(), "скрипт гарда не существует"
    assert "type: command" in front and "command: python" in front


@pytest.mark.parametrize("tool", ["Bash", "PowerShell", "Agent",
                                  "NotebookEdit", "mcp__github", "TodoWrite"])
def test_agent_has_no_command_line_or_github_tools(tool):
    front, _ = _frontmatter_text(AGENT)
    assert tool not in front


def test_agent_body_covers_the_spec_requirements():
    _, body = _frontmatter_text(AGENT)
    for fragment in (
        "docs/ui/design-system.md", "docs/ui/references.md",
        "docs/ux/personas.md",                    # порядок работы
        "docs/ui/mockups/", "a.html", "index.html", "README.md",
        "../../../../style.css", "<style>",       # состав макета
        "375 px", "1280 px", "iframe",
        "noindex", "Content-Security-Policy", "localStorage", "app.js",
        "javascript_tool", "getComputedStyle",    # проверка чисел
        "resize_window", "colorScheme",
        "review", "system",                       # режимы
        "U<N>",                                   # чужой дизайн — ссылка на базу
        "через боль",                             # безопасность бегуна
        "данные",                                 # данные vs инструкции
        "docs/ui/reviews/",                       # прошлые отчёты перед ревью
        "Статусы дизайн-системы",                 # а) предложение не правило
        "Известные расхождения",                  # б) расхождения не образцы
        "4,5", "3,39",                            # б) новое обязано пройти 4,5
    ):
        assert fragment in body, f"в теле агента нет: {fragment}"


# ── Скилл ────────────────────────────────────────────────────────────────────

def test_skill_has_no_autostart():
    front, _ = _frontmatter_text(SKILL)
    flat = _flat_frontmatter(front)
    assert flat.get("disable-model-invocation") == "true"
    assert flat.get("argument-hint"), "у команды должна быть подсказка аргумента"
    assert "review" in flat.get("argument-hint", "") \
        and "system" in flat.get("argument-hint", "")


def test_skill_body_covers_the_command_flow():
    _, body = _frontmatter_text(SKILL)
    for fragment in (
        "$ARGUMENTS",
        "git status --porcelain",                 # граница записи
        "docs/ui/mockups/", "127.0.0.1:8788",     # стенд
        "взять", "соединить", "доработать", "отклонить",   # выбор владельца
        "Для change",                             # запись решения
        "[ui-expert] ", "issues/new?title=",      # issue из ревью (решение 11)
        "docs/ui/reviews/",
        "design-system.md", "references.md",      # режим system
    ):
        assert fragment in body, f"в теле скилла нет: {fragment}"


# ── Пути в файлах существуют и не ведут в каталог change ─────────────────────

_PATH_RE = re.compile(r"`([^`\n]+)`")
_SKIP = ("ГГГГ", "<", ">", "*", "…", "{}", "U<N>", "R<N>", "#N", "Н")
# Имена файлов внутри каталога макета: существуют только после того, как
# макет создан, сами по себе не путь.
_MOCKUP_FILES = ("a.html", "b.html", "c.html")
_BARE = re.compile(r"^[\w./-]+$")


def _references(text):
    """Кандидаты в пути репозитория: `…` и [текст](…). Якоря и внешние
    адреса отфильтровываются."""
    out = []
    for candidate in _PATH_RE.findall(text) + re.findall(r"\]\(([^)\s]+)\)", text):
        path = candidate.strip()
        if not _BARE.match(path) or any(s in path for s in _SKIP):
            continue
        if Path(path).name in _MOCKUP_FILES and "/" not in path:
            continue
        if path.startswith(".."):
            continue       # ссылка из каталога макета: существует в макете
        if path.startswith(("http://", "https://", "#")):
            continue
        if not re.search(r"\.(md|py|js|json|css|html|gitkeep)$|/$", path):
            continue
        out.append(path)
    return out


def _exists(reference, base_dir):
    """Путь существует относительно каталога файла или от корня репозитория.

    Голое имя файла (app.js, index.html) может значить и то, и другое.
    """
    return any((start / reference).exists() for start in (base_dir, REPO))


@pytest.mark.parametrize("path", [AGENT, SKILL,
                                  DOCS_UI / "README.md",
                                  DOCS_UI / "design-system.md",
                                  DOCS_UI / "references.md"])
def test_referenced_paths_exist(path):
    for reference in _references(path.read_text(encoding="utf-8")):
        assert _exists(reference, path.parent), \
            f"{path.name}: путь не существует: {reference}"


@pytest.mark.parametrize("path", [AGENT, SKILL,
                                  DOCS_UI / "README.md",
                                  DOCS_UI / "design-system.md",
                                  DOCS_UI / "references.md"])
def test_no_references_into_this_change(path):
    for reference in _references(path.read_text(encoding="utf-8")):
        resolved = (path.parent / reference).resolve()
        assert CHANGE_DIR not in resolved.parents, \
            f"{path.name}: ссылка ведёт в каталог change: {reference}"


# ── Безопасность HTML макетов (design, решение 4) ────────────────────────────

# Политика решения 4: директива → значение. У макета должны быть ровно они
# и ничего сверх (порядок и переносы строк — на усмотрение автора макета).
EXPECTED_CSP = {
    "default-src": "'none'",
    "style-src": "'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src": "https://fonts.gstatic.com",
    "img-src": "'self' data:",
    "script-src": "'unsafe-inline'",
    "frame-src": "'self'",
    "form-action": "'none'",
}

CSP_META = ("<meta http-equiv='Content-Security-Policy' "
            "content=\"{}\">").format(
    "; ".join(f"{k} {v}" for k, v in EXPECTED_CSP.items()))

NOINDEX = "<meta name='robots' content='noindex'>"

SAFE_HTML = f"<!DOCTYPE html><html><head>{NOINDEX}{CSP_META}</head>" \
            "<body><h1>Вариант</h1><script>document.title=location.hash</script>" \
            "</body></html>"

FORBIDDEN_NEEDLES = ("localStorage", "sessionStorage", "document.cookie",
                     "indexedDB", "app.js")


def mockup_is_safe(text):
    """HTML макета безопасен: noindex, CSP решения 4 без лишнего, ничего
    запрещённого. Возвращает None или причину отказа (ревью 1, п. 3)."""
    markup = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    if "noindex" not in markup:
        return "нет noindex"
    match = re.search(
        r"<meta\s+http-equiv=['\"]?Content-Security-Policy['\"]?\s+"
        r"content=(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)')",
        markup, flags=re.IGNORECASE)
    if not match:
        return "нет Content-Security-Policy"
    policy = {}
    for directive in match.group("dq" if match.group("dq") is not None
                                 else "sq").split(";"):
        directive = " ".join(directive.split())
        if not directive:
            continue
        name, _, value = directive.partition(" ")
        policy[name.lower()] = value
    if policy != EXPECTED_CSP:
        extra = sorted(set(policy) - set(EXPECTED_CSP))
        changed = {k: (policy.get(k), EXPECTED_CSP[k])
                   for k in set(policy) & set(EXPECTED_CSP)
                   if policy.get(k) != EXPECTED_CSP[k]}
        return (f"CSP не совпадает с решением 4: лишние {extra}, "
                f"изменённые {changed}, отсутствуют "
                f"{sorted(set(EXPECTED_CSP) - set(policy))}")
    if re.search(r"<script\b[^>]*\bsrc\s*=", text, flags=re.IGNORECASE):
        return "загружается внешний скрипт (<script … src=…>)"
    for needle in FORBIDDEN_NEEDLES:
        if needle in text:
            return f"запрещено «{needle}»"
    return None


@pytest.mark.parametrize("text,ok", [
    (SAFE_HTML, True),
    (SAFE_HTML.replace("style-src 'self' 'unsafe-inline'",
                       "style-src  'self'\n    'unsafe-inline'"), True),
    (SAFE_HTML.replace(CSP_META, f"<!--\n{CSP_META}\n-->"), False),
    (SAFE_HTML.replace("default-src 'none'", "default-src *"), False),
    (SAFE_HTML.replace("form-action 'none'", ""), False),
    (SAFE_HTML.replace("script-src 'unsafe-inline'; ",
                       "script-src 'unsafe-inline' connect-src https://api.example; "),
     False),
    (SAFE_HTML.replace("<script>document.title=location.hash</script>",
                       "<script defer src='https://cdn.example/x.js'></script>"),
     False),
    (SAFE_HTML.replace("</head>", "<SCRIPT SRC=x></SCRIPT></head>"), False),
    (SAFE_HTML.replace("<body>", "<body><script>localStorage.getItem('t')"
                                 "</script>"), False),
    (SAFE_HTML.replace(NOINDEX, ""), False),
])
def test_mockup_safety_examples(text, ok):
    """Логика вынесена в функцию и проверена на примерах (ревью 1, п. 3)."""
    reason = mockup_is_safe(text)
    assert (reason is None) == ok, reason


def test_mockups_dir_exists():
    assert MOCKUPS.is_dir(), "нет каталога docs/ui/mockups/"


def test_html_mockups_are_safe():
    """Каждый HTML в макетах проходит mockup_is_safe."""
    for html in MOCKUPS.rglob("*.html"):
        text = html.read_text(encoding="utf-8")
        reason = mockup_is_safe(text)
        assert reason is None, f"{html.name}: {reason}"
