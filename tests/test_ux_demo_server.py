"""Демо-стенд UX (change ux-expert-agent, задача 1.4).

Сервер запускается отдельным процессом: его подмены (verify_token, LLM,
погода) не должны протекать в остальные тесты. Проверяются спека
ux-demo-stand и изоляция стенда.
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DEMO = REPO / "tests" / "demo"
SERVER = DEMO / "ux_demo_server.py"


def _request(url, method="GET", token=None, body=None):
    """HTTP-запрос к стенду → (код, тело текстом)."""
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, res.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def _json(request_result):
    """(код, тело) с разбором JSON, если тело им и является."""
    code, body = request_result
    return code, (json.loads(body) if body and body.strip().startswith(("{", "["))
                  else body)


def _token_for(base_url, kind):
    """Токен учётки — из страницы /?as=X: стенд сам подставляет его в скрипт."""
    _, page = _request(f"{base_url}/?as={kind}")
    marker = "localStorage.setItem('g_id_token', '"
    start = page.index(marker) + len(marker)
    return page[start:page.index("'", start)]


@pytest.fixture(scope="module")
def stand():
    """Запущенный сервер на --port 0; адрес — из его stdout."""
    proc = subprocess.Popen([sys.executable, str(SERVER), "--port", "0"],
                            cwd=str(REPO), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace")
    base_url = None
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=10)
                raise RuntimeError(f"демо-стенд упал при запуске:\n{out}\n{err}")
            line = proc.stdout.readline()
            if line.startswith("демо-стенд: "):
                base_url = line.split("демо-стенд: ")[1].strip().rstrip("/")
                break
        if not base_url:
            raise RuntimeError("демо-стенд не напечатал адрес в stdout")
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="module")
def tokens(stand):
    return {kind: _token_for(stand, kind) for kind in ("athlete", "newbie", "coach")}


# ── Вход и учётки ─────────────────────────────────────────────────────────────

def test_chooser_page_offers_three_accounts(stand):
    code, page = _request(stand)
    assert code == 200
    for link in ("/?as=athlete", "/?as=newbie", "/?as=coach"):
        assert link in page


def test_unknown_token_is_401(stand):
    code, _ = _request(f"{stand}/api/me")
    assert code == 401
    code, _ = _request(f"{stand}/api/me", token="demo-token-stranger")
    assert code == 401


@pytest.mark.parametrize("kind", ["athlete", "newbie", "coach"])
def test_all_accounts_are_approved(stand, tokens, kind):
    code, me = _json(_request(f"{stand}/api/me", token=tokens[kind]))
    assert code == 200
    assert me["status"] == "approved"


# ── Данные спортсмена ────────────────────────────────────────────────────────

def test_athlete_has_runs_gap_days_unread_and_ai_thread(stand, tokens):
    code, me = _json(_request(f"{stand}/api/me", token=tokens["athlete"]))
    assert code == 200 and me["coach"] and me["coach"]["sub"]

    # Непрочитанное сообщение тренера
    code, coach = _json(_request(f"{stand}/api/my/coach", token=tokens["athlete"]))
    assert code == 200 and coach["unread"] >= 1

    # Пробежки не меньше чем за 10 недель и перерыв не меньше 7 дней
    code, runs = _json(_request(f"{stand}/api/", token=tokens["athlete"]))
    assert code == 200 and len(runs) >= 10
    days = sorted(r["date"] for r in runs)
    gaps = [(date.fromisoformat(b) - date.fromisoformat(a)).days
            for a, b in zip(days, days[1:])]
    assert max(gaps) >= 7

    # Выполненный, пропущенный и предстоящий дни
    code, plans = _json(_request(f"{stand}/api/plans", token=tokens["athlete"]))
    plan_id = plans["active_plan_id"]
    code, compliance = _json(
        _request(f"{stand}/api/plans/{plan_id}/compliance", token=tokens["athlete"]))
    assert code == 200 and compliance["dated"]
    today = date.today().isoformat()
    all_days = [d for w in compliance["weeks"] for d in w["days"]]
    assert any(d["status"] == "done" and d["date"] < today for d in all_days)
    assert any(d["status"] == "missed" and d["date"] < today for d in all_days)
    assert any(d["planned_text"] and d["date"] > today for d in all_days)

    # Разбор с ИИ-тренером и заготовленный ответ (задача 1.2)
    code, threads = _json(_request(f"{stand}/api/ai-coach/threads",
                                   token=tokens["athlete"]))
    assert code == 200 and threads["threads"]
    thread_id = threads["threads"][0]["id"]
    code, thread = _json(_request(f"{stand}/api/ai-coach/threads/{thread_id}",
                                  token=tokens["athlete"]))
    assert code == 200 and len(thread["messages"]) >= 2
    assert "демо-стенда" in thread["messages"][-1]["text"]

    # Заготовленная погода, без внешнего вызова
    code, weather = _json(_request(f"{stand}/api/plans/{plan_id}/weather",
                                   token=tokens["athlete"]))
    assert code == 200 and weather["status"] == "ok" and weather["days"]


# ── Данные новичка и тренера ─────────────────────────────────────────────────

def test_newbie_is_empty(stand, tokens):
    code, plans = _json(_request(f"{stand}/api/plans", token=tokens["newbie"]))
    assert code == 200 and plans["plans"] == [] and plans["active_plan_id"] is None
    code, runs = _json(_request(f"{stand}/api/", token=tokens["newbie"]))
    assert code == 200 and runs == []
    code, coach = _json(_request(f"{stand}/api/my/coach", token=tokens["newbie"]))
    assert code == 200 and coach["coach"] is None


def test_coach_has_at_least_three_athletes(stand, tokens):
    code, view = _json(_request(f"{stand}/api/coach/athletes", token=tokens["coach"]))
    assert code == 200
    subs = [a["sub"] for a in view["athletes"]]
    assert len(subs) >= 3 and "demo-athlete" in subs


# ── Фронтенд ─────────────────────────────────────────────────────────────────

def test_served_app_js_points_to_the_stand(stand):
    code, js = _request(f"{stand}/app.js")
    assert code == 200
    assert "run.app" not in js
    assert "const PROD_API_URL = 'http://127.0.0.1" in js
    assert "const DEV_API_URL" in js


def test_served_index_has_no_google_script(stand):
    code, html = _request(f"{stand}/index.html")
    assert code == 200
    assert "accounts.google.com/gsi/client" not in html


def test_static_assets_are_served(stand):
    for path in ("/style.css", "/vendor/qrcode-generator.js",
                 "/brand/garmin-connect-tile.png",
                 "/privacy.html", "/terms.html",
                 "/privacy-en.html", "/terms-en.html"):
        code, _ = _request(f"{stand}{path}")
        assert code == 200, path


# ── Состояния спортсменов глазами тренера (замечания ревью 1 и 2) ────────────

def test_paused_plan_texts_match_the_data():
    """Ревью 2, пункт 12: сообщения тренера и план подводки согласованы
    при запуске в любой день недели."""
    sys.path.insert(0, str(DEMO))
    try:
        import compliance
        import ux_demo_data
        today = date.today()
        meta, weeks, runs = ux_demo_data.paused_plan(today)
        gap = (today - date.fromisoformat(max(r["date"] for r in runs))).days
        assert 21 <= gap <= 28, f"перерыв Михаила {gap} дней"
        assert "больше трёх недель" in ux_demo_data.COACH_MESSAGES["demo-paused"]
        assert "после перерыва" not in \
            ux_demo_data.COACH_MESSAGES[ux_demo_data.ATHLETE_SUB]
        comp = compliance.plan_compliance(weeks, runs, meta["plan_start"])
        assert comp["weeks"][-2]["planned_km"] < comp["weeks"][-3]["planned_km"], \
            "неделя подводки не легче предыдущей"
    finally:
        sys.path.pop(0)


def test_coach_sees_the_three_states(stand, tokens):
    tok = tokens["coach"]
    today = date.today().isoformat()

    def compliance(sub):
        code, plans = _json(_request(f"{stand}/api/coach/athletes/{sub}/plans",
                                     token=tok))
        assert code == 200, sub
        if not plans.get("active_plan_id"):
            return plans, None
        code, comp = _json(_request(
            f"{stand}/api/coach/athletes/{sub}/plans/{plans['active_plan_id']}"
            f"/compliance", token=tok))
        assert code == 200, sub
        return plans, comp

    # пропускает: план есть, в нём дни missed в прошлом
    plans, comp = compliance("demo-paused")
    assert plans["active_plan_id"] and comp
    missed = [d for w in comp["weeks"] for d in w["days"]
              if d["status"] == "missed" and d["date"] < today]
    assert missed

    # идёт по плану: у demo-athlete есть выполненные дни в прошлом
    _, comp = compliance("demo-athlete")
    done = [d for w in comp["weeks"] for d in w["days"]
            if d["status"] == "done" and d["date"] < today]
    assert done

    # без плана: у demo-noplan планов нет вовсе
    plans, _ = compliance("demo-noplan")
    assert plans["plans"] == [] and plans["active_plan_id"] is None


def test_athlete_data_is_plausible(stand, tokens):
    """Пятницы с пробежками, объёмы снижаются на подводке, разные feel."""
    code, runs = _json(_request(f"{stand}/api/", token=tokens["athlete"]))
    assert code == 200
    fridays = [r for r in runs if date.fromisoformat(r["date"]).weekday() == 4]
    assert fridays, "в плане есть бег по пятницам, а пробежек нет"
    assert max(r["dist"] for r in runs) <= 23.0, "длительная больше пика плана"
    assert len({r["feel"] for r in runs}) >= 3, "самочувствие везде одинаковое"

    code, plans = _json(_request(f"{stand}/api/plans", token=tokens["athlete"]))
    plan_id = plans["active_plan_id"]
    code, comp = _json(_request(f"{stand}/api/plans/{plan_id}/compliance",
                                token=tokens["athlete"]))
    weeks = comp["weeks"]
    assert weeks[-2]["planned_km"] < weeks[-3]["planned_km"], \
        "объём не снижается на подводке"

    # погода: почасовая температура в пределах суточных минимума и максимума
    code, weather = _json(_request(f"{stand}/api/plans/{plan_id}/weather",
                                   token=tokens["athlete"]))
    for day in weather["days"]:
        wx = day["weather"]
        assert wx["t_min"] <= wx["at_run"]["t"] <= wx["t_max"], day["date"]


def test_fit_upload_works_on_the_stand(stand, tokens):
    """multipart/form-data доходит до h_parse_fit: файл в request.files."""
    fit = (REPO / "tests" / "fixtures" / "synthetic_activity.fit").read_bytes()
    boundary = "demofitboundary7381"
    body = (f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"fit\"; "
            f"filename=\"activity.fit\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n"
            ).encode("ascii") + fit + f"\r\n--{boundary}--\r\n".encode("ascii")
    req = urllib.request.Request(
        f"{stand}/api/runs/parse-fit", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "Authorization": f"Bearer {tokens['athlete']}"})
    with urllib.request.urlopen(req, timeout=10) as res:
        out = json.loads(res.read())
        assert res.status == 200
    assert out["fit_token"] and out["dist"] > 0


# ── Изоляция ─────────────────────────────────────────────────────────────────

def test_only_local_addresses_are_allowed():
    """Подмена getaddrinfo: чистая функция проверяется без сервера."""
    sys.path.insert(0, str(DEMO))
    try:
        import ux_demo_server
        assert ux_demo_server.ensure_local_host("localhost")
        assert ux_demo_server.ensure_local_host("127.0.0.1")
        with pytest.raises(RuntimeError, match="внешний адрес"):
            ux_demo_server.ensure_local_host("example.com")
        with pytest.raises(RuntimeError, match="внешний адрес"):
            ux_demo_server.ensure_local_host("8.8.8.8")
    finally:
        sys.path.pop(0)
        sys.modules.pop("ux_demo_server", None)


def test_startup_installs_the_network_guard(tmp_path):
    """Падает, если убрать install_network_guard() из startup() стенда.

    Проверка в отдельном процессе (design, решение 9): подмены стенда
    не должны протекать в процесс pytest.
    """
    check = tmp_path / "check_guard.py"
    check.write_text(
        "import socket, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, str(Path('tests/demo').resolve()))\n"
        "import ux_demo_server\n"
        "ux_demo_server.startup(['--port', '0'])\n"
        "try:\n"
        "    socket.getaddrinfo('example.com', 80)\n"
        "except RuntimeError:\n"
        "    sys.exit(0)          # защита работает: внешний адрес не разрешён\n"
        "sys.exit('guard-missing: внешний адрес разрешён')\n",
        encoding="utf-8")
    proc = subprocess.run([sys.executable, str(check)], cwd=str(REPO),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def test_server_listens_on_localhost(stand):
    assert stand.startswith("http://127.0.0.1:")


# ── Адрес API не подменился ──────────────────────────────────────────────────

def _copy_without_constants(tmp_path):
    source = (REPO / "app.js").read_text(encoding="utf-8")
    bad = source.replace(
        "const PROD_API_URL = "
        "'https://runs-api-463368957110.europe-west1.run.app/';", "")
    copy = tmp_path / "app.js"
    copy.write_text(bad, encoding="utf-8")
    return copy


def test_app_js_without_a_constant_is_refused(tmp_path):
    """Копия app.js без константы не даёт стенду запуститься (задача 1.4)."""
    proc = subprocess.run(
        [sys.executable, str(SERVER), "--port", "0", "--app",
         str(_copy_without_constants(tmp_path))],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode != 0
    output = proc.stderr + proc.stdout
    assert "PROD_API_URL" in output and "не запускается" in output


# ── Макеты UI (change ui-expert-agent, задачи 3.1–3.2) ───────────────────────

def _serve_mockups(request_path, root):
    sys.path.insert(0, str(DEMO))
    try:
        import ux_demo_server
        return ux_demo_server.serve_mockups(request_path, root=root)
    finally:
        sys.path.pop(0)
        sys.modules.pop("ux_demo_server", None)


MOCKUP_SAMPLES = {
    "a.html": b"<html><body>mockup</body></html>",
    "extra.css": b".mock { color: red }",
    "icon.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
    "tile.png": b"\x89PNG fake",
}


def test_mockup_files_are_served_with_their_type(tmp_path):
    for name, content in MOCKUP_SAMPLES.items():
        (tmp_path / "2026-01-01-x").mkdir(exist_ok=True)
        (tmp_path / "2026-01-01-x" / name).write_bytes(content)
    for name, content in MOCKUP_SAMPLES.items():
        code, payload, content_type = _serve_mockups(
            f"/docs/ui/mockups/2026-01-01-x/{name}", tmp_path)
        assert code == 200, name
        assert payload == content, name
        assert name.split(".")[1] in content_type.replace("-", ""), \
            f"{name}: content_type {content_type}"


def test_mockup_is_reread_from_disk(tmp_path):
    """Правка макета видна после обновления (спека, «Правка макета»)."""
    target = tmp_path / "2026-01-01-x" / "a.html"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"v1")
    _, first, _ = _serve_mockups("/docs/ui/mockups/2026-01-01-x/a.html", tmp_path)
    target.write_bytes(b"v2")
    _, second, _ = _serve_mockups("/docs/ui/mockups/2026-01-01-x/a.html", tmp_path)
    assert first == b"v1" and second == b"v2"


@pytest.mark.parametrize("request_path", [
    "/docs/ui/mockups/2026-01-01-x/../../style.css",   # ..
    "/docs/ui/mockups/%2e%2e/style.css",               # ещё не unquote
    "/docs/ui/mockups/2026-01-01-x\\..\\style.css",    # обратная косая черта
    "/docs/ui/mockups/2026-01-01-x/notes.txt",         # другой тип файла
    "/docs/ui/mockups/2026-01-01-x/",                  # сам каталог макета
    "/docs/ui/mockups/",                               # список файлов
    "/docs/ui/mockups/2026-01-01-x/missing.html",      # нет файла
])
def test_mockup_traversals_are_404(tmp_path, request_path):
    (tmp_path / "2026-01-01-x").mkdir()
    (tmp_path / "2026-01-01-x" / "notes.txt").write_bytes(b"t")
    (tmp_path / "style.css").write_bytes(b"x")
    code, _, _ = _serve_mockups(request_path, tmp_path)
    assert code == 404, request_path


def test_mockups_route_on_the_live_stand(stand):
    """Через HTTP: выхода наружу, списка каталога и лишних типов нет."""
    for path in ("/docs/ui/mockups/%2e%2e/style.css",
                 "/docs/ui/mockups/",
                 "/docs/ui/mockups/.gitkeep"):
        code, _ = _request(f"{stand}{path}")
        assert code == 404, path


def test_live_stand_serves_mockups_from_given_dir(tmp_path):
    """Стенд запускается с --mockups и отдаёт макет через HTTP (ревью 1, п. 2).

    Проверка в отдельном процессе: без этого тесты не замечают, что маршрут
    отключён в do_GET. Каталог — временный: в docs/ui/mockups/ тест не пишет.
    """
    mockup_dir = tmp_path / "mockups"
    mockup = mockup_dir / "2026-01-01-x"
    mockup.mkdir(parents=True)
    content = ("<!DOCTYPE html><html><head>"
               "<meta name='robots' content='noindex'>"
               "<meta http-equiv='Content-Security-Policy' content=\""
               "default-src 'none'; style-src 'self' 'unsafe-inline' "
               "https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
               "img-src 'self' data:; script-src 'unsafe-inline'; "
               "frame-src 'self'; form-action 'none'\">"
               "</head><body>mockup</body></html>")
    (mockup / "a.html").write_text(content, encoding="utf-8")

    proc = subprocess.Popen(
        [sys.executable, str(SERVER), "--port", "0",
         "--mockups", str(mockup_dir)],
        cwd=str(REPO), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace")
    try:
        deadline = time.monotonic() + 60
        base_url = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=10)
                raise RuntimeError(f"демо-стенд упал при запуске:\n{out}\n{err}")
            line = proc.stdout.readline()
            if line.startswith("демо-стенд: "):
                base_url = line.split("демо-стенд: ")[1].strip().rstrip("/")
                break
        assert base_url, "стенд не напечатал адрес"
        with urllib.request.urlopen(f"{base_url}/docs/ui/mockups/2026-01-01-x/a.html",
                                    timeout=10) as res:
            assert res.status == 200
            assert "text/html" in res.headers["Content-Type"]
            assert res.read().decode("utf-8") == content
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
