"""Гард записи агента «Эксперт UI» (change ui-expert-agent, задача 1.2).

Скрипт запускается отдельным процессом с тем же входом, что у хука
PreToolUse: JSON хука в stdin, CLAUDE_PROJECT_DIR в окружении. Проверяется
спека ui-design, «Агент пишет только макеты»: разрешены .html, .css, .svg
и .md в подкаталоге docs/ui/mockups/, всё прочее — отказ с кодом 2.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GUARD = REPO / ".claude" / "hooks" / "ui_expert_write_guard.py"
MOCKUPS = REPO / "docs" / "ui" / "mockups"


def _hook_payload(file_path):
    """Тело хука PreToolUse для Write с данным путём."""
    return json.dumps({"tool_name": "Write",
                       "tool_input": {"file_path": file_path}}).encode("utf-8")


def _run_guard(payload, use_project_dir=True):
    """Скрипт отдельным процессом → (код, stdout, stderr)."""
    env = os.environ.copy()
    if use_project_dir:
        env["CLAUDE_PROJECT_DIR"] = str(REPO)
    else:
        env.pop("CLAUDE_PROJECT_DIR", None)
    return subprocess.run([sys.executable, str(GUARD)], input=payload,
                          capture_output=True, timeout=60, env=env)


ALLOWED = str(MOCKUPS / "2026-01-01-x" / "a.html")


def test_allowed_mockup_file():
    proc = _run_guard(_hook_payload(ALLOWED))
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stdout == b"" and proc.stderr == b""


@pytest.mark.parametrize("ext", [".css", ".svg", ".md"])
def test_allowed_other_types_in_mockup(ext):
    proc = _run_guard(_hook_payload(str(MOCKUPS / "2026-01-01-x" / f"b{ext}")))
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")


@pytest.mark.parametrize("name", [
    "style.css",                                  # стили приложения
    "docs/ui/design-system.md",                   # дизайн-система
    str(MOCKUPS / "a.html"),                      # прямо в mockups/
    str(MOCKUPS / "2026-01-01-x" / ".." / ".." / "style.css"),   # «..» в пути
    str(MOCKUPS / "2026-01-01-x" / ".." / "2026-01-02-y" / "a.html"),
    str(REPO / "docs" / "ui" / "mockups-old" / "a.html"),   # каталог-двойник
    str(MOCKUPS / "2026-01-01-x" / "guard.py"),   # .py внутри макета
    "C:\\Windows\\system32\\a.html",              # чужой диск
    "/a.html",                                    # корень текущего диска
])
def test_rejected_paths(name):
    proc = _run_guard(_hook_payload(name))
    assert proc.returncode == 2, f"{name}: код {proc.returncode}"
    assert proc.stderr, f"{name}: нет причины в stderr"
    assert not proc.stdout


def test_rejected_path_on_another_drive():
    """Путь на другом диске, не занятом репозиторием, отклоняется."""
    drive, _ = os.path.splitdrive(str(REPO))
    other = "D:" if drive.upper() != "D:" else "C:"
    if other == "C:" and not os.path.exists("C:\\"):
        pytest.skip("нет второго диска")
    path = f"{other}\\somewhere\\a.html"
    if os.path.splitdrive(path)[0].upper() == drive.upper():
        pytest.skip("репозиторий на том же диске")
    proc = _run_guard(_hook_payload(path))
    assert proc.returncode == 2


@pytest.mark.parametrize("payload", [
    b"",                       # пустой вход
    b"{not json",              # битый JSON
    json.dumps({"tool_input": {}}).encode(),       # нет file_path
    json.dumps({"tool_input": {"file_path": ""}}).encode(),  # пустой путь
])
def test_rejected_input(payload):
    proc = _run_guard(payload)
    assert proc.returncode == 2
    assert proc.stderr and not proc.stdout


def test_rejected_without_project_dir():
    proc = _run_guard(_hook_payload(ALLOWED), use_project_dir=False)
    assert proc.returncode == 2
    assert "CLAUDE_PROJECT_DIR" in proc.stderr.decode("utf-8", "replace")


def test_symlink_out_of_mockups_is_rejected(tmp_path):
    """Ссылка из каталога макетов наружу отклоняется (спека, «Обход каталога»).

    На Windows создание ссылки требует прав; без них тест пропускается
    (задача 1.2).
    """
    project = tmp_path / "project"
    root = project / "docs" / "ui" / "mockups"
    mockup = root / "2026-01-01-x"
    mockup.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.write_text("secret", encoding="utf-8")
    link = mockup / "a.html"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("нет прав на создание ссылок")
    env = os.environ.copy()
    env["CLAUDE_PROJECT_DIR"] = str(project)
    proc = subprocess.run([sys.executable, str(GUARD)],
                          input=_hook_payload(str(link)), capture_output=True,
                          timeout=60, env=env)
    assert proc.returncode == 2
    assert proc.stderr and not proc.stdout


def test_edit_payload_is_checked_too():
    """Edit имеет тот же file_path — гарду без разницы, какой инструмент."""
    payload = json.dumps({"tool_name": "Edit",
                          "tool_input": {"file_path": str(REPO / "app.js"),
                                         "old_string": "x",
                                         "new_string": "y"}}).encode()
    proc = _run_guard(payload)
    assert proc.returncode == 2


# ── Рабочие копии: worktree того же репозитория (design, решение 2) ──────────

def _make_fake_repo(tmp_path):
    """Основная копия + worktree того же репозитория + чужой репозиторий.

    Worktree узнаётся так же, как его узнаёт git: файл `.git` worktree
    указывает на `<общий .git>/worktrees/<имя>`, а файл `gitdir` там
    указывает обратно (design, решение 2).
    """
    main = tmp_path / "main"
    (main / ".git" / "worktrees" / "wt1").mkdir(parents=True)
    (main / "docs" / "ui" / "mockups").mkdir(parents=True)
    (main / "style.css").write_text("", encoding="utf-8")

    worktree = tmp_path / "wt-copy"
    (worktree / "docs" / "ui" / "mockups").mkdir(parents=True)
    (worktree / "style.css").write_text("", encoding="utf-8")
    (worktree / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'wt1'}\n", encoding="utf-8")
    (main / ".git" / "worktrees" / "wt1" / "gitdir").write_text(
        f"{worktree / '.git'}\n", encoding="utf-8")

    foreign = tmp_path / "foreign"
    (foreign / "docs" / "ui" / "mockups" / "2026-01-01-x").mkdir(parents=True)
    return main, worktree, foreign


def _run_in(payload, project_dir):
    env = os.environ.copy()
    env["CLAUDE_PROJECT_DIR"] = str(project_dir)
    return subprocess.run([sys.executable, str(GUARD)], input=payload,
                          capture_output=True, timeout=60, env=env)


def test_worktree_mockup_is_allowed(tmp_path):
    """Основная копия в CLAUDE_PROJECT_DIR, макет в её worktree — разрешено."""
    main, worktree, _ = _make_fake_repo(tmp_path)
    path = worktree / "docs" / "ui" / "mockups" / "2026-01-01-x" / "a.html"
    proc = _run_in(_hook_payload(str(path)), main)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")


def test_worktree_app_files_are_rejected(tmp_path):
    main, worktree, _ = _make_fake_repo(tmp_path)
    for path in (worktree / "style.css",
                 worktree / "docs" / "ui" / "README.md"):
        proc = _run_in(_hook_payload(str(path)), main)
        assert proc.returncode == 2, path


def test_foreign_repo_mockups_are_rejected(tmp_path):
    main, _, foreign = _make_fake_repo(tmp_path)
    path = foreign / "docs" / "ui" / "mockups" / "2026-01-01-x" / "a.html"
    proc = _run_in(_hook_payload(str(path)), main)
    assert proc.returncode == 2


def test_fake_worktree_without_backlink_is_rejected(tmp_path):
    """`.git` указывает на наш репозиторий, обратной ссылки нет — не worktree."""
    main, _, _ = _make_fake_repo(tmp_path)
    fake = tmp_path / "fake-copy"
    (fake / "docs" / "ui" / "mockups" / "2026-01-01-x").mkdir(parents=True)
    (fake / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'no-such'}\n", encoding="utf-8")
    path = fake / "docs" / "ui" / "mockups" / "2026-01-01-x" / "a.html"

    # worktree при основной копии в CLAUDE_PROJECT_DIR — нет обратной ссылки
    proc = _run_in(_hook_payload(str(path)), main)
    assert proc.returncode == 2

    # и когда он сам объявлен CLAUDE_PROJECT_DIR: ссылка не подтверждается
    proc = _run_in(_hook_payload(str(path)), fake)
    assert proc.returncode == 2


def test_main_copy_mockups_still_allowed(tmp_path):
    main, _, _ = _make_fake_repo(tmp_path)
    path = main / "docs" / "ui" / "mockups" / "2026-01-01-x" / "a.html"
    proc = _run_in(_hook_payload(str(path)), main)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")


def test_project_dir_itself_a_worktree(tmp_path):
    """CLAUDE_PROJECT_DIR сам worktree — его макеты разрешены."""
    main, worktree, _ = _make_fake_repo(tmp_path)
    path = worktree / "docs" / "ui" / "mockups" / "2026-01-01-x" / "a.html"
    proc = _run_in(_hook_payload(str(path)), worktree)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    # а макеты основной копии из такой сессии — нет (строже: только своя)
    other = main / "docs" / "ui" / "mockups" / "2026-01-01-x" / "a.html"
    proc = _run_in(_hook_payload(str(other)), worktree)
    assert proc.returncode == 2


def test_real_repo_worktrees_do_not_break_the_guard():
    """Набор корней настоящего репозитория содержит сам репозиторий."""
    sys.path.insert(0, str(REPO / ".claude" / "hooks"))
    try:
        import ui_expert_write_guard as guard
        roots = guard.mockups_roots(REPO)
        assert any(str(r) == str(REPO) for r in roots)
    finally:
        sys.path.pop(0)
        sys.modules.pop("ui_expert_write_guard", None)
