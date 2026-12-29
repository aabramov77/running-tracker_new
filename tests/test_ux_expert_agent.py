"""Агент «Эксперт UX» и команда /ux-review (change ux-expert-agent, задача 3.3).

Без PyYAML: frontmatter разбирается построчно — там плоские пары
ключ: значение, а tools умещается в одну строку (design, решение 2).
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT = REPO / ".claude" / "agents" / "ux-expert.md"
SKILL = REPO / ".claude" / "skills" / "ux-review" / "SKILL.md"
RESEARCH = REPO / "docs" / "ux" / "research.md"
DOCS_UX = REPO / "docs" / "ux"

# Разрешённый список инструментов агента (design, решение 2): чтение, поиск
# и просмотр демо-стенда. Записи, командной строки, других агентов и GitHub
# в нём нет и быть не должно (спека ux-review, «Агент ничего не меняет»).
ALLOWED_TOOLS = {
    "Read", "Grep", "Glob", "WebSearch", "WebFetch",
    "mcp__Claude_Browser__preview_start", "mcp__Claude_Browser__preview_stop",
    "mcp__Claude_Browser__navigate", "mcp__Claude_Browser__read_page",
    "mcp__Claude_Browser__find", "mcp__Claude_Browser__get_page_text",
    "mcp__Claude_Browser__computer", "mcp__Claude_Browser__form_input",
    "mcp__Claude_Browser__resize_window", "mcp__Claude_Browser__javascript_tool",
    "mcp__Claude_Browser__read_console_messages", "mcp__Claude_Browser__browser_batch",
}


def _frontmatter(path):
    """(словарь ключ → значение, тело) между первой парой ---."""
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, flags=re.DOTALL)
    assert match, f"{path.name}: нет frontmatter"
    front = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            front[key.strip()] = value.strip()
    return front, text[match.end():]


def test_agent_name_and_tools():
    front, _ = _frontmatter(AGENT)
    assert front["name"] == "ux-expert"
    assert front["tools"], "у агента не задан tools"
    listed = [t.strip() for t in front["tools"].split(",")]
    assert set(listed) <= ALLOWED_TOOLS, \
        f"инструменты вне разрешённого списка: {sorted(set(listed) - ALLOWED_TOOLS)}"
    for required in ("Read", "Grep", "Glob"):
        assert required in listed


@pytest.mark.parametrize("tool", ["Write", "Edit", "Bash", "PowerShell",
                                  "Agent", "mcp__github", "TodoWrite"])
def test_agent_has_no_write_tools(tool):
    """Спека ux-review: инструмент правки вписать нельзя — тест падает."""
    front, _ = _frontmatter(AGENT)
    assert tool not in front["tools"]


def test_skill_has_no_autostart():
    front, _ = _frontmatter(SKILL)
    assert front.get("disable-model-invocation") == "true"
    assert front.get("argument-hint"), "у команды должна быть подсказка аргумента"


# ── База исследований ────────────────────────────────────────────────────────

RECORD_FIELDS = ("Вывод", "Источник", "Тип и выборка", "Ограничения",
                 "Прочитано", "Надёжность", "Для приложения")


def _research_records():
    """Списки (заголовок, текст записи) разделов R<N> из research.md."""
    text = RESEARCH.read_text(encoding="utf-8")
    parts = re.split(r"(?=^### R\d+\. )", text, flags=re.MULTILINE)
    return [p for p in parts if p.startswith("### R")]


def test_research_records_have_all_fields():
    assert _research_records(), "в research.md нет ни одной записи"
    for record in _research_records():
        header = record.splitlines()[0]
        for field in RECORD_FIELDS:
            assert f"**{field}:**" in record, f"{header}: нет поля «{field}»"
        assert re.search(r"https://", record), f"{header}: нет ссылки https://"


def test_research_numbers_are_unique():
    numbers = re.findall(r"^### R(\d+)\. ", RESEARCH.read_text(encoding="utf-8"),
                         flags=re.MULTILINE)
    assert numbers and len(numbers) == len(set(numbers)), \
        "номер записи переиспользован"


# ── Пути в файлах существуют ─────────────────────────────────────────────────

_PATH_RE = re.compile(r"`([^`\n]+)`")
# Слаг шаблонов с заполнителями (ГГГГ-ММ-ДД-<слаг>, N-…) и маски файлов —
# не пути, их существование проверить нельзя.
_SKIP = ("ГГГГ", "<", ">", "*", "…", "{}")
_BARE = re.compile(r"^[\w./-]+$")


def _references(text):
    """Кандидаты в пути репозитория: в кавычках `…` и в ссылках markdown
    [текст](…). Ссылки на якоря и внешние адреса отфильтровываются."""
    out = []
    for candidate in _PATH_RE.findall(text) + re.findall(r"\]\(([^)\s]+)\)", text):
        path = candidate.strip()
        if not _BARE.match(path) or any(s in path for s in _SKIP):
            continue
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
                                  DOCS_UX / "research.md",
                                  DOCS_UX / "personas.md",
                                  DOCS_UX / "README.md"])
def test_referenced_paths_exist(path):
    for reference in _references(path.read_text(encoding="utf-8")):
        assert _exists(reference, path.parent), \
            f"{path.name}: путь не существует: {reference}"


def test_demo_stand_and_docs_files_exist():
    """Якорные пути ревью: стенд, база, журнал, спеки сценариев."""
    for path in ("tests/demo/ux_demo_server.py", "docs/ux/research.md",
                 "docs/ux/personas.md", "docs/ux/reviews/.gitkeep",
                 "openspec/specs/landing-page/spec.md",
                 "openspec/specs/coach-chat/spec.md",
                 "openspec/specs/ai-coach-dialog/spec.md"):
        assert (REPO / path).exists(), path


# ── Отдача от действия (change ux-expert-action-payoff) ──────────────────────

PAYOFF_HEADER = "| Действие | Вложил | Получил | Уровень | Разрыв | Основание |"


def _section(text, heading, next_heading):
    """Текст раздела от заголовка до следующего заголовка того же уровня."""
    start = text.index(heading)
    rest = text[start + len(heading):]
    end = rest.index(next_heading)
    return rest[:end]


def test_agent_has_payoff_competence_after_psychology():
    text = AGENT.read_text(encoding="utf-8")
    competences = _section(text, "## Компетенции и их вопросы", "## Намеренные")
    assert "Отдача от действия" in competences
    assert competences.index("Поведенческая психология") < \
        competences.index("Отдача от действия"), \
        "пункт «Отдача от действия» должен идти после «Поведенческой психологии»"
    # четыре вопроса (design, решение 1)
    for question in ("вложил", "получил сразу", "соразмерна ли отдача",
                     "вторая сторона"):
        assert question in competences, question
    # вторая сторона раскрыта: узнал ли спортсмен, что отметку прочли
    assert "узнал ли спортсмен, что отметку прочли" in competences
    # уровни 0–3 (design, решение 2)
    for level in ("0 — ничего", "1 — подтверждение", "2 — смысл действия",
                  "3 — продвижение к своей цели"):
        assert level in competences, level
    # ожидаемый уровень по усилию и правило разрыва
    for fragment in ("малое", "среднее", "большое", "ниже ожидаемого",
                     "не разрыв"):
        assert fragment in competences, fragment
    # находкой по отдаче становится только разрыв (ревью 1, замечание 1)
    assert "только разрыв" in competences
    assert "находки нет" in competences


def test_agent_payoff_safety_constraints():
    text = AGENT.read_text(encoding="utf-8")
    section = _section(text, "## Безопасность бегуна и персон", "## Режимы")
    # прежний текст раздела сохранён
    assert "бег через боль" in section or "через боль" in section
    # ограничения «Честной и безопасной отдачи»
    for fragment in ("объём сверх плана", "отдых", "боли",
                     "после перерыва", "чувством вины", "похвалу"):
        assert fragment in section, fragment
    # запрещённое перечислено отдельно (ревью 1, замечание 4):
    # сгорающий прогресс — сам запрещённый пункт, а не объект награды
    assert "прогресс, который сгорает от отдыха или перерыва" in section
    # рутину сокращать, а не украшать; меньше шагов — желаемый результат,
    # а не повод для находки (ревью 1, замечание 1)
    assert "меньше шагов, а не украшение этого действия" in section


def test_agent_report_has_payoff_table_in_place():
    text = AGENT.read_text(encoding="utf-8")
    findings = text.index("## Находки")
    section_start = text.index("## Отдача от действий")
    good = text.index("## Что работает хорошо")
    assert findings < section_start < good, \
        "раздел «Отдача от действий» стоит между «Находками» и «Что работает хорошо»"
    section = text[section_start:good]
    assert PAYOFF_HEADER in section, \
        "в заголовке таблицы шесть столбцов из design"
    format_section = text[text.index("## Объём и формат отчёта"):]
    format_one_line = re.sub(r"\s+", " ", format_section)
    # лимит в семь строк и ссылка разрыва на находку или «Мелочи»
    assert "не больше чем из семи" in format_section
    assert "да → находка" in format_section and "да → Мелочи" in format_section
    # строка для экрана без действий
    assert "значимых действий" in format_section and "одна строка" in format_section
    # обе стороны действия в «Получил» (ревью 1, замечание 2)
    assert "указаны обе" in format_section
    # «наблюдение» — только для действия, выполненного на стенде;
    # иначе «код» или «гипотеза» (ревью 1, замечание 3)
    assert "выполненного на демо-стенде" in format_section
    assert "«код» или «гипотеза»" in format_one_line


def test_readme_payoff_table_matches_agent():
    readme = (DOCS_UX / "README.md").read_text(encoding="utf-8")
    findings = readme.index("## Находки")
    section_start = readme.index("## Отдача от действий")
    good = readme.index("## Что работает хорошо")
    assert findings < section_start < good
    section = readme[section_start:good]
    # заголовок таблицы в README и в инструкции агента совпадает
    assert PAYOFF_HEADER in section
