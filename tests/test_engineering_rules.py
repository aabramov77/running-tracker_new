"""Проверки правил разработки из docs/engineering-rules.md."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "docs/engineering-rules.md"

# Закрытые списки (правило 4.7): исправленные нарушения удаляем, новые не добавляем.
UPWARD_IMPORTS = {("ai_coach_store", "garmin")}
CYCLE_EDGES = {("ai_coach_store", "garmin"), ("garmin", "ai_coach_store")}
PRIVATE_NAMES = {
    ("ai_coach_store", "gcs_store"): {
        "_dumps", "_load_json_objects", "_message_ids", "_next_message_id", "_read_json",
    },
    ("ai_coach_store", "storage"): {"_Unchanged", "_new_plan_card", "_update_plans_index"},
    ("api", "fit_parser"): {"_fmt_pace"},
    ("coach_store", "gcs_store"): {"_load_json_objects", "_message_ids", "_next_message_id"},
    ("coach_store", "storage"): {"_fresh_registry"},
    ("garmin", "fit_parser"): {"_fmt_pace"},
    ("garmin", "garmin_store"): {"_garmin_delete"},
    ("garmin_store", "gcs_store"): {"_load_json_objects", "_read_json"},
    ("storage", "gcs_store"): {
        "_dumps", "_load_json_objects", "_message_ids", "_next_message_id", "_read_json",
    },
}
ERROR_STRINGS = {
    ("api.py", "FIT file has no session/distance data — not a valid activity?"),
    ("api.py", "Failed to attach FIT details: token expired or invalid"),
    ("api.py", "Invalid JSON"),
    ("api.py", "Invalid coach_sub"),
    ("api.py", "Invalid code"),
    ("api.py", "Invalid code_verifier"),
    ("api.py", "Invalid effort"),
    ("api.py", "Invalid granted"),
    ("api.py", "Invalid id parameter"),
    ("api.py", "Invalid inbox"),
    ("api.py", "Invalid provider"),
    ("api.py", "Invalid sub"),
    ("api.py", "LLM config not set"),
    ("api.py", "LLM config not set. Обратитесь к администратору."),
    ("api.py", "Method not allowed"),
    ("api.py", "Missing api_key"),
    ("api.py", "Missing base_version"),
    ("api.py", "Missing coach_sub"),
    ("api.py", "Missing id parameter"),
    ("api.py", "Missing model"),
    ("api.py", "Missing or invalid allow"),
    ("api.py", "Missing sub"),
    ("api.py", "Missing sub or is_coach"),
    ("api.py", "Missing weeks"),
    ("api.py", "No 'fit' file in multipart upload"),
    ("api.py", "Not found"),
    ("api.py", "Race not found"),
    ("api.py", "Run details not found"),
    ("api.py", "Run not found"),
    ("api.py", "Unauthorized"),
    ("api.py", "invalid base_version"),
    ("api.py", "message not found"),
    ("api.py", "no active plan"),
    ("api.py", "plan not found"),
    ("api.py", "run not found"),
    ("api.py", "start not found"),
    ("api.py", "thread not found"),
    ("api.py", "user not found"),
}
ERROR_FSTRINGS = {
    ("api.py", "f'FIT parse failed: {str(e)[:300]}'"),
    ("api.py", "f'Invalid {field}'"),
    ("api.py", "f'Missing field: {field}'"),
    ("api.py", "f'Provider {e.response.status_code}: {e.response.text[:200]}'"),
    ("api.py", "f'Модель отклонила запрос: {str(e)[:200]}'"),
}


def _check_exceptions(actual, allowed, label):
    new = actual - allowed
    stale = allowed - actual
    problems = []
    if new:
        problems.append(f"Новые нарушения: {sorted(new)}")
    if stale:
        problems.append(f"Уберите лишние исключения: {sorted(stale)}")
    assert not problems, label + ": " + "; ".join(problems)


def _modules():
    return {path.stem: path for path in ROOT.glob("*.py")}


@pytest.fixture(scope="module")
def trees():
    return {name: ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
            for name, path in _modules().items()}


@pytest.mark.parametrize("filename", ["CLAUDE.md", "AGENTS.md", ".claude/agents/deep-tester.md"])
def test_agent_links_to_rules(filename):
    assert RULES.is_file(), f"Нет документа {RULES}"
    path = ROOT / filename
    links = re.findall(r"\[[^]]+\]\(([^)]+)\)", path.read_text(encoding="utf-8"))
    assert any((path.parent / link).resolve() == RULES for link in links
               if link.endswith("engineering-rules.md")), f"{filename}: нет ссылки на {RULES.name}"


def test_readme_lists_backend_modules():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    section = text.partition("\n### Модули бэкенда\n")[2].split("\n### ", 1)[0]
    diagram = section.partition("```\n")[2].split("\n```", 1)[0]
    listed = set(re.findall(r"^(\w+)\.py\b", diagram, re.MULTILINE))
    missing = _modules().keys() - listed
    assert not missing, f"README.md: в схеме «Модули бэкенда» отсутствуют {sorted(missing)}"


def _layers():
    text = RULES.read_text(encoding="utf-8")
    section = text.partition("\n## 2. Архитектура\n")[2].split("\n## ", 1)[0]
    rows = [line.strip() for line in section.splitlines() if line.strip().startswith("|")]
    assert len(rows) > 2, f"{RULES.name}: нет таблицы слоёв или она пуста"
    layers = {}
    for level, row in enumerate(rows[2:]):
        cells = row.split("|")
        assert len(cells) == 4, f"Не удалось разобрать строку таблицы слоёв: {row}"
        for item in cells[2].split(","):
            match = re.fullmatch(r"`(\w+)`", item.strip())
            assert match, f"Не удалось разобрать имя модуля в строке: {row}"
            name = match[1]
            assert name not in layers, f"{name} повторяется в таблице слоёв"
            layers[name] = level
    return layers


@pytest.fixture(scope="module")
def graph(trees):
    """Все прямые импорты бэкенда, в том числе внутри функций."""
    imports = {name: set() for name in trees}
    for name, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports[name].update(a.name for a in node.names if a.name in trees)
            elif isinstance(node, ast.ImportFrom) and node.module in trees:
                imports[name].add(node.module)
    return imports


def test_import_layers(graph):
    layers = _layers()
    missing = graph.keys() - layers.keys()
    extra = layers.keys() - graph.keys()
    assert not missing and not extra, (
        f"Вне таблицы слоёв: {sorted(missing)}; нет файлов для модулей: {sorted(extra)}"
    )
    upward = {(src, dst) for src, deps in graph.items() for dst in deps
              if layers[src] > layers[dst]}
    _check_exceptions(upward, UPWARD_IMPORTS, "Импорт в верхний слой")


def test_import_cycles(graph):
    # Ребро входит в цикл, если из конечного модуля есть обратный путь.
    edges = set()
    for start in graph:
        seen = set()
        pending = [start]
        while pending:
            module = pending.pop()
            if module in seen:
                continue
            seen.add(module)
            if start in graph[module]:
                edges.add((module, start))
            pending.extend(graph[module] - seen)
    _check_exceptions(edges, CYCLE_EDGES, "Циклы импортов")


def test_private_names(trees):
    used = set()
    for src, tree in trees.items():
        aliases = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in trees:
                        aliases[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.ImportFrom) and node.module in trees:
                used.update((src, node.module, a.name) for a in node.names
                            if a.name.startswith("_"))

        # Импорт с псевдонимом может встретиться при обходе позже обращения.
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and node.attr.startswith("_")
                    and isinstance(node.value, ast.Name) and node.value.id in aliases):
                used.add((src, aliases[node.value.id], node.attr))

    allowed = {(src, dst, name) for (src, dst), names in PRIVATE_NAMES.items() for name in names}
    _check_exceptions(used, allowed, "Внутренние имена")


def _error_values(node):
    if isinstance(node, ast.IfExp):
        yield from _error_values(node.body)
        yield from _error_values(node.orelse)
    else:
        yield node


def test_error_codes(trees):
    """Проверяем только ключ «error» в литералах словарей модулей бэкенда.

    Учитываем строки и f-строки в обеих ветвях условных выражений. Значения
    других выражений, например str(e) и err.code, статически не определяем.
    """
    invalid = set()
    formatted = set()
    for name, tree in trees.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values):
                if not isinstance(key, ast.Constant) or key.value != "error":
                    continue
                for expr in _error_values(value):
                    if isinstance(expr, ast.JoinedStr):
                        formatted.add((name + ".py", ast.unparse(expr)))
                    elif isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                        if not re.fullmatch(r"[a-z][a-z0-9_]*", expr.value):
                            invalid.add((name + ".py", expr.value))

    _check_exceptions(invalid, ERROR_STRINGS, "Формат кода ошибки")
    _check_exceptions(formatted, ERROR_FSTRINGS, "Код ошибки в f-строке")
