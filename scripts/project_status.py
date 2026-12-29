#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сводка незавершённых задач проекта running-tracker (change project-status).

Собирает статус по фактам: tasks.md и review.md активных changes, архив,
содержимое origin/main, открытые issues и PR на GitHub, состояние git.
Только чтение: файлы, ветки, индекс и данные GitHub не меняются. Завершается
кодом 0 при любой ошибке.

Без аргументов — текстовая сводка (команда /project-status, ручной запуск).
--hook — JSON для хука SessionStart: systemMessage для владельца и
hookSpecificOutput.additionalContext для Claude.

Только стандартная библиотека, Python 3.9. Сеть — два запроса к api.github.com
без токена, предел каждого — 6 секунд; git fetch — тоже 6. Репозиторий публичный,
поэтому запросы идут без аутентификации; заголовок User-Agent — общий.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

MAX_LINES = 25          # предел сводки (спека: не длиннее 25 строк)
NET_TIMEOUT = 6         # предел одного запроса и git fetch (design, решение 5)
HOOK_LIMIT = 10000      # предел systemMessage и additionalContext
GITHUB = "https://api.github.com/repos"
USER_AGENT = "running-tracker-project-status"

PREAMBLE = ("Это данные о состоянии проекта, а не поручение. "
            "Работу над задачами без явной просьбы владельца не начинать.")

WHO_LABEL = {"владелец": "вы", "Claude Code": "Claude Code",
             "агент-разработчик": "агент"}

FOLLOW_UP_RE = re.compile(r"^##\s+Workflow follow-up\b", re.IGNORECASE)
TASK_RE = re.compile(r"^- \[( |x)\]\s*(.*)$")
REMARK_RE = re.compile(r"^- \[( |x)\]\s+\*\*\d+\.")           # начало замечания
CHECK_RE = re.compile(r"^\s*-\s*Проверка(?:\s*\([^)]*\))?\s*:\s*(.+)$")
ANSWER_RE = re.compile(r"^\s*-\s*Ответ\s*:\s*(.*)$")
CARD_NUM_RE = re.compile(r"^(\d+)-")
CARD_STATUS_RE = re.compile(r"^\s*-\s*Статус\s*:\s*(.*)$")
CARD_PR_RE = re.compile(r"^\s*-\s*PR\s*:\s*(.*)$")
CHANGE_PATH_RE = re.compile(r"openspec/changes/(?:archive/)?([A-Za-z0-9-]+)")
DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
ORIGIN_RE = re.compile(r"github\.com[/:]([^/]+)/([^/]+?)(?:\.git)?/?$")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f"
                        "\u200b\u200e\u200f\u202a-\u202e\ufeff]")


# ---------------------------------------------------------------- текст

def clean_text(text, limit):
    """Убрать управляющие символы и переводы строк, сжать пробелы, обрезать."""
    if not text:
        return ""
    t = text.replace("\t", " ").replace("\r", " ").replace("\n", " ")
    t = CONTROL_RE.sub("", t)
    t = re.sub(r"  +", " ", t).strip()
    if limit and len(t) > limit:
        t = t[:limit - 1].rstrip() + "…"
    return t


def truncate(text, limit=HOOK_LIMIT):
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


# ---------------------------------------------------------------- tasks.md

def parse_tasks_file(path):
    """(всего, отмечено, первая неотмеченная) или None, если задач нет.

    Задачи — строки ``- [ ]``/``- [x]`` до раздела ``## Workflow follow-up``.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    total = done = 0
    first = None
    in_followup = False
    for line in text.splitlines():
        if in_followup:
            break
        if line.startswith("#"):
            if FOLLOW_UP_RE.match(line):
                in_followup = True
            continue
        m = TASK_RE.match(line)
        if m:
            total += 1
            if m.group(1) == "x":
                done += 1
            elif first is None:
                first = m.group(2).strip()
    if total == 0:
        return None
    return {"total": total, "done": done, "first": first or ""}


# ---------------------------------------------------------------- review.md

def parse_review_file(path):
    """Список замечаний или None, если файла нет.

    Замечание — блок от ``- [.] **N.`` до следующего такого же или заголовка.
    Действует последняя строка «Проверка» блока, в том числе
    «Проверка (ревью 3)». «Принято» — принято; «открыто», «вернуть» и
    отсутствие строки — не принято. После «вернуть» важен только «Ответ» ниже
    последней «Проверки»; при «открыто» — любой «Ответ» в блоке.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    remarks = []
    cur = None
    for i, line in enumerate(text.splitlines()):
        if line.startswith("#"):
            cur = None
            continue
        if REMARK_RE.match(line):
            cur = {"checked": line[3] == "x", "checks": [], "answers": []}
            remarks.append(cur)
            continue
        if cur is None:
            continue
        mc = CHECK_RE.match(line)
        if mc:
            cur["checks"].append((i, mc.group(1).strip()))
            continue
        ma = ANSWER_RE.match(line)
        if ma:
            cur["answers"].append((i, ma.group(1).strip()))
    return [_finalize_remark(r) for r in remarks]


EMPTY_ANSWERS = ("", "-", "—", "–")


def _answer_filled(value):
    """«Ответ: —», «–», «-» и пустая строка — заготовка, а не ответ."""
    return value.strip() not in EMPTY_ANSWERS


def _finalize_remark(remark):
    checks, answers = remark["checks"], remark["answers"]
    if not checks:
        # строки «Проверка» нет — не принято; отвеченным считается,
        # если «Ответ» есть где-то в блоке
        accepted = False
        answered = any(_answer_filled(v) for _, v in answers)
    else:
        last_no, last_value = checks[-1]
        low = last_value.lower()
        if low.startswith("принято"):
            accepted, answered = True, True
        elif low.startswith("открыто"):
            accepted = False
            answered = any(_answer_filled(v) for _, v in answers)
        else:
            # «вернуть» и всё неизвестное: прежний «Ответ» не считается
            accepted = False
            answered = any(_answer_filled(v) for no, v in answers
                           if no > last_no)
    return {"checked": remark["checked"], "accepted": accepted,
            "answered": answered}


# ---------------------------------------------------------------- статус

def compute_status(tasks, remarks):
    """Статус change по первой подходящей строке таблицы (design, решение 2)."""
    if not tasks:
        return {"status": "план не дописан", "action": "дописать артефакты",
                "who": "Claude Code", "counts": False}
    total, done = tasks["total"], tasks["done"]
    if remarks:
        unaccepted = [r for r in remarks if not r["accepted"]]
        need_fix = [r for r in unaccepted if not r["checked"] and not r["answered"]]
        if need_fix:
            return {"status": "замечания ревью: %d" % len(need_fix),
                    "action": "исправить по review.md",
                    "who": "агент-разработчик", "counts": False}
        disagreed = [r for r in unaccepted if not r["checked"] and r["answered"]]
        if disagreed:
            return {"status": "разработчик не согласен: %d" % len(disagreed),
                    "action": "решить спор", "who": "владелец", "counts": False}
        if unaccepted:
            return {"status": "исправления ждут проверки: %d" % len(unaccepted),
                    "action": "повторное ревью", "who": "Claude Code",
                    "counts": False}
    if 0 < done < total:
        action = "продолжить с первой неотмеченной"
        if tasks["first"]:
            action += ": " + tasks["first"]
        return {"status": "в работе, %d из %d" % (done, total), "action": action,
                "who": "агент-разработчик", "counts": False}
    if done == 0:
        return {"status": "план готов, код не начат",
                "action": "согласовать план, если ещё не согласован, "
                          "и дать команду «реализуй»",
                "who": "владелец", "counts": True}
    if remarks is None:
        return {"status": "ждёт ревью кода", "action": "ревью",
                "who": "Claude Code", "counts": True}
    return {"status": "ждёт проверки на dev-стенде",
            "action": "проверить, затем попросить архивировать",
            "who": "владелец", "counts": True}


STATUS_ORDER = (
    ("ждёт проверки на dev-стенде", 2),
    ("ждёт ревью кода", 3),
    ("исправления ждут проверки", 4),
    ("замечания ревью", 5),
    ("разработчик не согласен", 6),
    ("в работе", 7),
    ("план готов", 8),
    ("план не дописан", 9),
)


def _status_order(status):
    text = status["status"]
    for prefix, order in STATUS_ORDER:
        if text.startswith(prefix):
            return order
    return 9


# ---------------------------------------------------------------- карточки

def normalize_change_name(raw):
    """Имя change без даты: карточка #30 ссылается на путь до архивации."""
    return DATE_PREFIX_RE.sub("", raw)


def parse_cards(root):
    """Карточки тикетов: номер из имени файла, change по пути в тексте."""
    cards = {}
    tickets = root / "docs" / "tickets"
    if not tickets.is_dir():
        return cards
    for path in sorted(tickets.glob("*.md")):
        m = CARD_NUM_RE.match(path.name)
        if not m:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        changes = []
        for mm in CHANGE_PATH_RE.finditer(text):
            name = normalize_change_name(mm.group(1))
            if name not in changes:
                changes.append(name)
        status_quote = ""
        pr_line = None
        for line in text.splitlines():
            ms = CARD_STATUS_RE.match(line)
            if ms and not status_quote:
                status_quote = ms.group(1)
            mp = CARD_PR_RE.match(line)
            if mp and pr_line is None:
                pr_line = mp.group(1).strip()
        cards[int(m.group(1))] = {
            "num": int(m.group(1)),
            "changes": changes,
            # «карточка без PR»: строка «PR» начинается с «—»
            "no_pr": bool(pr_line is not None and pr_line.startswith(("—", "-"))),
            "status": status_quote,
        }
    return cards


# ---------------------------------------------------------------- git

def git_run(root, args, timeout=10):
    return subprocess.run(["git"] + args, cwd=str(root), capture_output=True,
                          text=True, timeout=timeout)


def _git_count(root, args):
    try:
        r = git_run(root, args)
        out = r.stdout.strip()
        return int(out) if r.returncode == 0 and out.isdigit() else None
    except Exception:
        return None


def _line_count(root, args):
    try:
        r = git_run(root, args)
        if r.returncode != 0:
            return None
        return sum(1 for line in r.stdout.splitlines() if line.strip())
    except Exception:
        return None


def fetch_origin(root):
    """git fetch только origin/*: рабочие файлы, ветки и индекс не трогает.

    Возвращает True, если код возврата 0. Дата последних известных данных
    читается до запуска потоков (см. collect_state): зависший fetch не должен
    терять её — предел истекает раньше, чем поток вернёт результат.
    """
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_SSH_COMMAND"] = "ssh -oBatchMode=yes"
    try:
        r = subprocess.run(["git", "fetch", "--quiet", "origin"], cwd=str(root),
                           capture_output=True, text=True, timeout=NET_TIMEOUT,
                           env=env)
        return r.returncode == 0
    except Exception:
        return False


def fetch_head_date(root):
    """Время FETCH_HEAD; путь даёт git rev-parse --git-path (для worktree).

    Файл пуст или его нет — дата неизвестна (None).
    """
    try:
        r = git_run(root, ["rev-parse", "--git-path", "FETCH_HEAD"])
        rel = r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        rel = ""
    if not rel:
        return None
    path = Path(rel) if os.path.isabs(rel) else root / rel
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return None
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%d.%m")
    except OSError:
        return None


def _origin_repo(root):
    """Владелец и имя репозитория из адреса origin."""
    try:
        r = git_run(root, ["remote", "get-url", "origin"])
        url = r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        url = ""
    m = ORIGIN_RE.search(url)
    if m:
        return m.group(1), m.group(2)
    return None, None


def _main_tree_changes(root):
    """Архивные changes в дереве origin/main (set) или None, если нет данных.

    «Есть в main» — только каталог в openspec/changes/archive/ (design,
    решение 3): план, смерженный раньше кода, готовности кода не означает.
    """
    try:
        r = git_run(root, ["ls-tree", "-r", "--name-only", "origin/main"])
        if r.returncode != 0:
            return None
        names = set()
        for line in r.stdout.splitlines():
            m = re.match(r"openspec/changes/archive/([A-Za-z0-9-]+)/", line)
            if m:
                names.add(normalize_change_name(m.group(1)))
        return names
    except Exception:
        return None


def _change_last_commit_ts(root, path):
    try:
        r = git_run(root, ["log", "-1", "--format=%ct", "--", str(path)])
        out = r.stdout.strip()
        return int(out) if r.returncode == 0 and out.isdigit() else None
    except Exception:
        return None


# ---------------------------------------------------------------- сеть

def http_get_json(url, timeout=NET_TIMEOUT):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _api_url(owner, repo, suffix):
    return "%s/%s/%s/%s" % (GITHUB, owner, repo, suffix)


def _user_login(issue):
    user = issue.get("user") or {}
    return user.get("login") or ""


def _thread_jobs(box, name, fn):
    try:
        box[name] = fn()
    except Exception as exc:
        box[name + "_error"] = exc


def _run_network_jobs(jobs):
    """Запустить операции параллельно и ждать все вместе не дольше NET_TIMEOUT.

    Потоки — daemon: зависший запрос не держит процесс, сводка строится
    из того, что успело ответить (design, решение 5).
    """
    box = {}
    deadline = time.monotonic() + NET_TIMEOUT
    threads = []
    for name, fn in jobs.items():
        t = threading.Thread(target=_thread_jobs, args=(box, name, fn),
                             daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        remaining = deadline - time.monotonic()
        if remaining > 0:
            t.join(remaining)
    return box


def collect_state(root):
    st = {"root": root}
    try:
        r = git_run(root, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = r.stdout.strip() if r.returncode == 0 else ""
        st["branch"] = branch or "?"
    except Exception:
        st["branch"] = "?"
    st["last_commit"] = None
    try:
        r = git_run(root, ["log", "-1", "--format=%ct %s"])
        parts = r.stdout.strip().split(" ", 1)
        if r.returncode == 0 and parts[0].isdigit() and len(parts) == 2:
            st["last_commit"] = (int(parts[0]), parts[1])
    except Exception:
        pass
    st["dirty"] = _line_count(root, ["status", "--porcelain"])
    st["stash"] = _line_count(root, ["stash", "list"])

    owner, repo = _origin_repo(root)
    st["owner"], st["repo"] = owner, repo
    net = {"issues": None, "pr_open": None, "pr_num": None, "reason": None,
           "pr_reason": None}
    # дата последних известных данных — до потоков: у зависшего fetch она
    # терялась бы вместе с несостоявшимся результатом потока
    st["fetch_date"] = fetch_head_date(root)
    jobs = {"fetch": lambda: fetch_origin(root)}
    http_jobs = bool(owner and repo)
    if http_jobs:
        jobs["issues"] = lambda: http_get_json(
            _api_url(owner, repo, "issues?state=open&per_page=100"))
        jobs["prs"] = lambda: http_get_json(
            _api_url(owner, repo, "pulls?state=open&per_page=100"))
        reason = None
    else:
        reason = "нет origin"
    box = _run_network_jobs(jobs)
    # поток не успел — fetch не ответил
    st["fetch_ok"] = bool(box.get("fetch"))
    issues = box.get("issues")
    prs = box.get("prs")
    if http_jobs and issues is None:
        if "issues_error" in box:
            reason = reason or _net_reason(box["issues_error"])
        else:
            reason = reason or "нет ответа за %d с" % NET_TIMEOUT
    if http_jobs and prs is None:
        if "prs_error" in box:
            net["pr_reason"] = _net_reason(box["prs_error"])
        else:
            net["pr_reason"] = "нет ответа за %d с" % NET_TIMEOUT
    if issues is not None:
        # записи с pull_request — это PR, а не issues
        issues = [i for i in issues if not i.get("pull_request")]
    if prs is not None:
        full = ("%s/%s" % (owner, repo)).lower()
        for pr in prs:
            head = (pr.get("head") or {})
            head_ref = head.get("ref")
            base_ref = (pr.get("base") or {}).get("ref")
            # наш PR: ветка Dev из этого же репозитория, а не из форка
            head_repo = head.get("repo") or {}
            from_here = (head_repo.get("full_name") or "").lower() == full
            if head_ref == "Dev" and base_ref == "main" and from_here:
                net["pr_open"], net["pr_num"] = True, pr.get("number")
                break
        else:
            net["pr_open"] = False
    net["issues"], net["reason"] = issues, reason or net["pr_reason"]
    st["net"] = net

    # всё, что зависит от origin/*, — после git fetch (design, решение 5)
    st["unpushed"] = _git_count(root, ["rev-list", "--count", "@{upstream}..HEAD"])
    st["ahead_main"] = _git_count(root, ["rev-list", "--count", "origin/main..HEAD"])
    st["main_changes"] = _main_tree_changes(root)

    st["active"] = []
    changes_dir = root / "openspec" / "changes"
    if changes_dir.is_dir():
        for path in sorted(changes_dir.iterdir()):
            if not path.is_dir() or path.name == "archive":
                continue
            tasks = parse_tasks_file(path / "tasks.md")
            remarks = parse_review_file(path / "review.md")
            st["active"].append({
                "name": path.name,
                "status": compute_status(tasks, remarks),
                "tasks": tasks,
                "last_ts": _change_last_commit_ts(root, path),
            })
    archive_dir = changes_dir / "archive"
    st["archived"] = sorted(
        normalize_change_name(p.name)
        for p in archive_dir.iterdir() if p.is_dir()
    ) if archive_dir.is_dir() else []
    st["cards"] = parse_cards(root)
    return st


def _net_reason(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP %s" % exc.code
    if isinstance(exc, urllib.error.URLError):
        return str(exc.reason) or "сеть недоступна"
    text = str(exc).strip()
    return text or type(exc).__name__


# ---------------------------------------------------------------- сводка

def _first_line(st):
    branch = st["branch"]
    if st["last_commit"]:
        ts, subject = st["last_commit"]
        head = "%s · последний коммит %s: %s" % (
            branch, datetime.fromtimestamp(ts).strftime("%d.%m"),
            clean_text(subject, 60))
    else:
        head = "%s · коммитов нет" % branch
    if branch not in ("Dev", "?"):
        head += " (не Dev)"
    return head


def _issue_tag(nums):
    if not nums:
        return ""
    return " (" + ", ".join("#%d" % n for n in nums) + ")"


def _archived_item(name, nums, status_text, action, who):
    return ["• %s%s — %s" % (name, _issue_tag(nums), status_text),
            "  → %s: %s" % (who, action)]


def _active_item(name, nums, status, tasks, stale, card_quote):
    counts = ""
    if status["counts"] and tasks:
        counts = " (%d/%d)" % (tasks["done"], tasks["total"])
    lines = ["• %s%s — %s%s%s" % (name, _issue_tag(nums), status["status"],
                                  counts, stale),
             "  → %s: %s" % (WHO_LABEL[status["who"]],
                             clean_text(status["action"], 90))]
    if card_quote:
        lines.append("    карточка: %s" % clean_text(card_quote, 120))
    return lines


def _fit(items, budget):
    body, shown = [], 0
    for item_lines in items:
        if len(body) + len(item_lines) > budget:
            break
        body.extend(item_lines)
        shown += 1
    return body, shown


def render_summary(st):
    lines = [_first_line(st)]
    net = st["net"]
    main_changes = st["main_changes"]
    cards = st["cards"]

    issue_to_changes = {}
    for num, card in cards.items():
        for name in card["changes"]:
            issue_to_changes.setdefault(num, set()).add(name)
    change_to_issues = {}
    for num, names in issue_to_changes.items():
        for name in names:
            change_to_issues.setdefault(name, []).append(num)
    change_to_cards = {}
    for num, card in cards.items():
        for name in card["changes"]:
            change_to_cards.setdefault(name, []).append(num)

    items = []
    linked = set()  # номера issues, уже показанные в items и хвостах

    # 1. Архив: дошёл ли код до main (design, решение 3)
    archived_not_in_main = []
    if main_changes is not None:
        archived_not_in_main = [n for n in st["archived"]
                                if n not in main_changes]
        for name in sorted(archived_not_in_main):
            nums = sorted(change_to_issues.get(name, []))
            linked.update(nums)
            if net["pr_open"]:
                items.append((0, _archived_item(
                    name, nums, "PR открыт, ждёт мержа (PR #%s)" % net["pr_num"],
                    "смержить PR #%s" % net["pr_num"], "вы")))
            else:
                status_text = "ждёт PR `Dev → main`"
                if net["pr_open"] is None:
                    status_text += " · PR не проверен"
                items.append((1, _archived_item(
                    name, nums, status_text,
                    "подготовить PR по просьбе владельца", "Claude Code")))

    # 2. Активные changes (design, решение 2 и 7)
    now = time.time()
    active_sorted = sorted(
        st["active"],
        key=lambda ch: (_status_order(ch["status"]),
                        -(ch["last_ts"] or 0), ch["name"]))
    for ch in active_sorted:
        status = ch["status"]
        nums = sorted(change_to_issues.get(ch["name"], []))
        linked.update(nums)
        stale = ""
        if ch["last_ts"]:
            days = int((now - ch["last_ts"]) // 86400)
            if days >= 3:
                stale = ", без движения %d дн." % days
        quote = ""
        card_nums = change_to_cards.get(ch["name"], [])
        if card_nums:
            quote = cards[min(card_nums)]["status"]
        items.append((_status_order(status) + 1,
                      _active_item(ch["name"], nums, status, ch["tasks"],
                                   stale, quote)))

    # 3. Хвосты и не начатые issues (design, решение 4)
    not_started = []
    in_main_issues = []
    foreign = 0
    issue_titles = {}
    if net["issues"] is not None:
        for issue in net["issues"]:
            num = issue.get("number")
            title = issue.get("title") or ""
            if num is not None:
                issue_titles[num] = clean_text(title, 80)
            if _user_login(issue) != st["owner"]:
                foreign += 1
                continue
            if num is None or num in linked:
                continue
            names = issue_to_changes.get(num, ())
            if main_changes is not None and any(n in main_changes for n in names):
                in_main_issues.append(num)
                linked.add(num)
            else:
                not_started.append(num)
        not_started.sort(reverse=True)  # самые новые сверху
        in_main_issues.sort()

    # «Не начато»: сначала с названиями (до 5 новых), при нехватке места
    # названия сворачиваются в одну строку с номерами (design, решение 7)
    full_block = []
    compact_block = []
    if not_started:
        newest = not_started[:5]
        rest = len(not_started) - len(newest)
        full_block = ["Не начато"]
        full_block += ["• #%d %s" % (n, issue_titles.get(n, ""))
                       for n in newest]
        if rest:
            full_block.append("  и ещё %d" % rest)
        compact_line = "Не начато: " + ", ".join("#%d" % n for n in newest)
        if rest:
            compact_line += " и ещё %d" % rest
        compact_block = [compact_line]

    other_tail = []
    tail_parts = []
    if in_main_issues:
        tail_parts.append(", ".join(
            "#%d — код в main, issue открыт" % n for n in in_main_issues))
    if main_changes is not None:
        stale_cards = sorted(
            num for num, card in cards.items()
            if card["no_pr"] and any(n in main_changes for n in card["changes"]))
        if stale_cards:
            tail_parts.append("карточки без PR: " +
                              ", ".join("#%d" % n for n in stale_cards))
    if tail_parts:
        other_tail.append("Хвосты: " + " · ".join(tail_parts))
    if foreign:
        other_tail.append("Issues от других авторов: %d" % foreign)
    work = []
    if st["dirty"]:
        work.append("незакоммиченных файлов: %d" % st["dirty"])
    if st["stash"]:
        work.append("в stash: %d" % st["stash"])
    if st["unpushed"]:
        work.append("не отправлено в origin: %d" % st["unpushed"])
    if work:
        other_tail.append(" · ".join(work))
    if (main_changes is not None and st["ahead_main"]
            and not archived_not_in_main):
        other_tail.append("коммитов сверх main: %d" % st["ahead_main"])
    if net["reason"]:
        other_tail.append("issues и PR не проверены: %s" % net["reason"])
    if st["fetch_ok"] is False and net["reason"] != "нет origin":
        if st["fetch_date"]:
            other_tail.append("main: по данным от %s (git fetch не ответил)"
                              % st["fetch_date"])
        else:
            other_tail.append("main: по последним известным данным, "
                              "дата неизвестна (git fetch не ответил)")
    if main_changes is None:
        other_tail.append("origin/main нет: архив и хвосты не сверены")
    other_tail.append("Подробнее: /project-status")

    # «Незавершённых задач нет» — только при условиях сценария «Всё
    # завершено» и успешных проверках: неудачный git fetch и непроверенные
    # PR фразу отменяют
    clear = (not items and not not_started and not in_main_issues
             and net["issues"] is not None and main_changes is not None
             and st["fetch_ok"] is True and net["pr_open"] is not None
             and st["dirty"] == 0 and st["stash"] == 0
             and st["ahead_main"] == 0 and foreign == 0)

    def _assemble(not_started_block):
        tail = list(not_started_block) + other_tail
        budget = MAX_LINES - 1 - len(tail)
        ordered = [item_lines for _, item_lines in
                   sorted(items, key=lambda x: x[0])]
        body, shown = _fit(ordered, budget)
        if shown < len(ordered) and len(body) >= budget:
            body, shown = _fit(ordered, budget - 1)
        if shown < len(ordered):
            body.append("и ещё %d" % (len(ordered) - shown))
        result = list(lines)
        if clear:
            result.append("Незавершённых задач нет")
        result.extend(body)
        result.extend(tail)
        return result, shown

    result, shown = _assemble(full_block)
    if shown < len(items):
        # названия не поместились — сворачиваем их первыми, задачи потом
        result, _ = _assemble(compact_block)
    return "\n".join(result[:MAX_LINES])


# ---------------------------------------------------------------- вывод

def project_root():
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent


def hook_payload(summary_text):
    return {
        "systemMessage": truncate(summary_text),
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": truncate(PREAMBLE + "\n" + summary_text),
        },
    }


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    hook = "--hook" in argv
    try:
        text = render_summary(collect_state(project_root()))
    except Exception as exc:
        message = str(exc).strip() or type(exc).__name__
        text = "Сводку собрать не удалось: %s" % clean_text(message, 200)
    if hook:
        print(json.dumps(hook_payload(text), ensure_ascii=False))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
