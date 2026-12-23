"""Гард записи агента «Эксперт UI» (change ui-expert-agent, design, решение 2).

Хук PreToolUse в frontmatter .claude/agents/ui-expert.md вызывает этот скрипт
на каждый Write и Edit. Скрипт читает JSON из stdin, берёт
tool_input.file_path и решает, разрешена ли запись:

- разрешены только .html, .css, .svg и .md внутри подкаталога каталога
  макетов docs/ui/mockups/ рабочей копии проекта (спека ui-design, «Агент
  пишет только макеты»);
- рабочая копия — это $CLAUDE_PROJECT_DIR или любой git worktree того же
  репозитория: в сессии приложения, работающей в worktree, переменная
  указывает на основную копию, а файлы агент пишет в worktree;
- всё прочее, неразобранный ввод и отсутствие переменных — отказ.

Коды выхода: 0 — разрешено (без вывода), 2 — отказ с причиной в stderr.
Любое исключение тоже превращается в 2: проверка не сработала — запись
отклоняется (спека, «Проверка пути не сработала»). Только стандартная
библиотека; команду git скрипт не вызывает.
"""
import json
import os
import sys
from pathlib import Path

ALLOWED_SUFFIXES = (".html", ".css", ".svg", ".md")
MOCKUPS_REL = Path("docs") / "ui" / "mockups"


def deny(reason):
    """Отказ: код 2 и причина в stderr (design, решение 2)."""
    print(f"ui_expert_write_guard: запись отклонена: {reason}", file=sys.stderr)
    sys.exit(2)


def _norm(path):
    """Сравнение путей без учёта регистра диска и букв (Windows)."""
    return os.path.normcase(os.path.abspath(str(path)))


def _same(a, b):
    return _norm(a) == _norm(b)


def _read_path(path, prefixed):
    """Путь из файла-ссылки git или None.

    Файл `.git` worktree содержит «gitdir: <путь>»; файл
    `<общий .git>/worktrees/<имя>/gitdir` — голый путь.
    """
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if prefixed:
        if not text.lower().startswith("gitdir:"):
            return None
        text = text[len("gitdir:"):].strip()
    return Path(text) if text else None


def _worktree_roots(shared_git):
    """Корни worktrees, зарегистрированных в общем .git, с обратной ссылкой.

    Worktree узнаётся по файлу `.git`: он указывает на
    `<общий .git>/worktrees/<имя>`, а файл `gitdir` там указывает обратно
    на этот `.git` (design, решение 2). Ссылка без обратной — не корень.
    """
    roots = []
    worktrees = shared_git / "worktrees"
    if not worktrees.is_dir():
        return roots
    for entry in sorted(worktrees.iterdir()):
        link = entry / "gitdir"
        if not link.is_file():
            continue
        wt_git = _read_path(link, prefixed=False)
        if wt_git is None:
            continue
        if not wt_git.is_absolute():
            wt_git = (entry / wt_git).resolve()
        if wt_git.name != ".git" or not wt_git.is_file():
            continue
        back = _read_path(wt_git, prefixed=True)
        if back is None or not _same(back, entry):
            continue
        roots.append(wt_git.parent)
    return roots


def mockups_roots(project_dir):
    """Рабочие копии, запись в макеты которых разрешена (design, решение 2).

    Возвращает список корней рабочих копий: основная копия (у неё `.git` —
    каталог) плюс её worktrees с обратной ссылкой; либо сам worktree, если
    `$CLAUDE_PROJECT_DIR` им оказался (у него `.git` — файл). Макеты чужого
    репозитория и подделка `.git` без обратной ссылки в список не попадают.
    """
    project = Path(os.path.abspath(project_dir))
    git = project / ".git"
    if git.is_dir():
        return [project] + _worktree_roots(git)
    if git.is_file():
        common = _read_path(git, prefixed=True)
        if common is not None and common.parent.name == "worktrees":
            back = _read_path(common / "gitdir", prefixed=False)
            if back is not None and _same(back, git):
                return [project]
    return []


def check(file_path, project_dir):
    """Запись разрешена, только если путь — файл разрешённого типа внутри
    подкаталога макетов одной из рабочих копий. Каждый отказ —
    sys.exit(2) из deny()."""
    if not project_dir:
        deny("переменная CLAUDE_PROJECT_DIR не задана")
    if not isinstance(file_path, str) or not file_path.strip():
        deny("в tool_input нет непустого file_path")
    if not os.path.isabs(file_path):
        deny(f"путь не абсолютный: {file_path!r}")
    if ".." in Path(file_path).parts:
        deny("путь содержит «..»")

    # realpath раскрывает ссылки и соединения: макет-ссылка наружу
    # отклоняется.
    resolved = Path(os.path.realpath(file_path))
    for root in mockups_roots(project_dir):
        mockups = Path(os.path.realpath(root / MOCKUPS_REL))
        inside = _norm(resolved).startswith(_norm(mockups) + os.sep)
        # Файл должен лежать прямо в подкаталоге макета: не в самом
        # mockups/ и не глубже одного уровня (состав макета — решение 3).
        if inside and _norm(resolved.parent.parent) == _norm(mockups):
            break
    else:
        deny("запись разрешена только в подкаталог docs/ui/mockups/ "
             "рабочей копии проекта")

    if resolved.suffix.lower() not in ALLOWED_SUFFIXES:
        deny(f"тип файла не разрешён: {resolved.suffix or 'нет расширения'}")


def main():
    try:
        payload = json.loads(sys.stdin.read())
    except ValueError as e:
        deny(f"вход не разобран: {e}")
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    check(file_path, os.environ.get("CLAUDE_PROJECT_DIR"))
    sys.exit(0)


if __name__ == "__main__":
    # Windows-консоль пишет кириллицу в cp1251: скрипт всегда говорит UTF-8.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:          # проверка не сработала — запись отклоняется
        print(f"ui_expert_write_guard: ошибка проверки: {e}", file=sys.stderr)
        sys.exit(2)
