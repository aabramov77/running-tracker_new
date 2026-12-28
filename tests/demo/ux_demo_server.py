"""Демо-стенд UX (change ux-expert-agent): Running Tracker на синтетических
данных без входа через Google.

Запуск: python tests/demo/ux_demo_server.py [--port 8788]
Адрес печатается в stdout. Состояние — в памяти, перезапуск возвращает исходное.

Как это устроено (design, решение 9):

- фронтенд отдаётся из рабочей копии, но на лету в app.js заменяются обе
  константы адреса API на локальную, а из index.html убирается скрипт Google.
  Файлы проекта не меняются (спека ux-demo-stand, «Настоящие фронтенд и API»);
- запросы /api/… превращаются в FakeRequest и идут в api.handle_request
  поверх FakeBucket из tests/conftest.py — настоящий код API без облака;
- вход: / — страница выбора учётки, /?as=athlete|newbie|coach кладёт в
  localStorage поддельный токен этой учётки. Подменяется api.verify_token:
  принимаются только три токена стенда, чужой — 401. Подмены живут в этом
  файле, в коде приложения обхода входа нет (спека, «Вход без Google»);
- изоляция: socket.getaddrinfo пропускает только локальные адреса, ответ
  модели и погода — заготовленные, Garmin и Telegram выключены;
- данные заводятся при запуске через маршруты API (tests/demo/ux_demo_data.py).
"""
import argparse
import json
import math
import re
import socket
import sys
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, unquote, urlsplit

DEMO_DIR = Path(__file__).resolve().parent
TESTS_DIR = DEMO_DIR.parent
REPO = TESTS_DIR.parent

DEFAULT_PORT = 8788
HOST = "127.0.0.1"          # спека: соединения только с этого компьютера
API_PREFIX = "/api"

APP_JS = REPO / "app.js"
INDEX_HTML = REPO / "index.html"

PROD_CONST = "const PROD_API_URL"
DEV_CONST = "const DEV_API_URL"

# Раздача — по точному списку, а не по всему репозиторию. Ключи — путь
# запроса; «rewritten» — файл отдаётся после подмены.
STATIC_FILES = {
    "/index.html": ("text/html; charset=utf-8", "google-less"),
    "/app.js": ("application/javascript; charset=utf-8", "rewritten"),
    "/style.css": ("text/css; charset=utf-8", "raw"),
    "/landing.css": ("text/css; charset=utf-8", "raw"),
    "/privacy.html": ("text/html; charset=utf-8", "raw"),
    "/terms.html": ("text/html; charset=utf-8", "raw"),
    "/privacy-en.html": ("text/html; charset=utf-8", "raw"),
    "/terms-en.html": ("text/html; charset=utf-8", "raw"),
    "/vendor/qrcode-generator.js": ("application/javascript; charset=utf-8", "raw"),
    "/brand/garmin-connect-tile.png": ("image/png", "raw"),
    "/brand/logo-300.png": ("image/png", "raw"),
}

GOOGLE_SCRIPT = '<script src="https://accounts.google.com/gsi/client" async defer></script>'

FAVICON = b"\x00\x00\x01\x00\x01\x00\x01\x01\x00\x00\x01\x00\x18\x00"

# ── Макеты UI (change ui-expert-agent, design, решение 5) ────────────────────

MOCKUPS_PREFIX = "/docs/ui/mockups"
# Каталог макетов рабочей копии; --mockups стенда его переопределяет.
MOCKUPS_DIR = REPO / "docs" / "ui" / "mockups"

MOCKUP_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}

NO_MOCKUP = (404, "нет такого файла в макетах", "text/plain; charset=utf-8")


def serve_mockups(request_path, root=None):
    """Файл макета: (код, байты, content_type) для GET /docs/ui/mockups/….

    Файл читается с диска при каждом запросе: правка видна после обновления
    страницы без перезапуска стенда (спека ux-demo-stand, «Макеты на
    стенде»). Разрешены только файлы .html, .css, .svg и .png внутри
    каталога макетов; каталоги, список файлов и выход наружу — 404.
    Адрес совпадает с путём в репозитории, поэтому на стенде работает
    ссылка макета на ../../../../style.css. В сборку сайта макеты не входят.
    """
    rel = request_path[len(MOCKUPS_PREFIX):]
    parts = [p for p in PurePosixPath(rel.lstrip("/")).parts if p != "."]
    if not parts or "\\" in rel or ".." in parts:
        return NO_MOCKUP
    base = Path(root or MOCKUPS_DIR).resolve()
    resolved = base.joinpath(*parts).resolve()
    if resolved == base or base not in resolved.parents or not resolved.is_file():
        return NO_MOCKUP
    content_type = MOCKUP_TYPES.get(resolved.suffix.lower())
    if content_type is None:
        return NO_MOCKUP
    return 200, resolved.read_bytes(), content_type


# ── Чистые функции: тесты используют их без остальной обвязки ────────────────

def rewrite_app_js(source, base_url):
    """app.js с локальным адресом API вместо обеих констант (design, решение 9).

    Каждая константа должна встречаться ровно один раз: молча уйти в dev API
    нельзя, поэтому при другом количестве — ValueError с понятным сообщением
    (спека, «Адрес API не подменился»).
    """
    for name, const in (("PROD_API_URL", PROD_CONST), ("DEV_API_URL", DEV_CONST)):
        if source.count(const) != 1:
            raise ValueError(
                f"демо-стенд: в app.js ожидается ровно одно объявление {name}, "
                f"найдено {source.count(const)} — константу переименовали? Стенд не запускается.")
    out = re.sub(rf"{PROD_CONST} = '[^']*';", f"{PROD_CONST} = '{base_url}';", source, count=1)
    out = re.sub(rf"{DEV_CONST}\s+= '[^']*';", f"{DEV_CONST} = '{base_url}';", out, count=1)
    if out.count(base_url) != 2:
        raise ValueError("демо-стенд: не удалось заменить обе константы адреса API в app.js")
    return out


def strip_google_script(html):
    """index.html без скрипта Google Identity Services (вход на стенде свой)."""
    if html.count(GOOGLE_SCRIPT) != 1:
        raise ValueError(
            "демо-стенд: в index.html ожидается ровно один скрипт Google GSI — "
            "стартовая страница изменилась. Стенд не запускается.")
    return html.replace(GOOGLE_SCRIPT, "")


def ensure_local_host(host):
    """Разрешены только адреса этого компьютера; чужие — RuntimeError.

    И заглушка getaddrinfo, и тест на изоляцию проверяют через неё одно
    и то же.
    """
    text = str(host or "")
    if text in ("localhost", "::1", "[::1]", "0.0.0.0") \
            or re.fullmatch(r"127(?:\.\d{1,3}){3}", text):
        return text
    raise RuntimeError(f"демо-стенд: внешний адрес запрещён: {host!r}")


def make_token(sub, email, name, ttl_days=365):
    """Поддельный JWT для учётки стенда: фронтенд читает из него sub и exp."""
    import base64
    exp = int(time.time()) + ttl_days * 86400
    header = {"alg": "none", "typ": "JWT"}

    def b64(obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return f"{b64(header)}.{b64({'sub': sub, 'email': email, 'name': name, 'exp': exp})}."


# ── Заготовленные внешние ответы ─────────────────────────────────────────────

# Ответ ИИ-тренера (спека ux-demo-stand, «Вопрос ИИ-тренеру»): текст без
# конверта — parse_coach_reply берёт его целиком, предложений правки не будет.
CANNED_LLM_REPLY = (
    "Ответ демо-стенда: настоящая модель на стенде не вызывается, это "
    "заготовленный текст — ревью всегда видит одно и то же. Тренировочных "
    "рекомендаций в нём нет намеренно: содержание ответа не должно влиять "
    "на находки ревью.")


def canned_ask(cfg, system_prompt, user_prompt, history=None):
    """api._ask_llm: заготовленный ответ вместо обращения к провайдеру."""
    return {"text": CANNED_LLM_REPLY, "input_tokens": 123, "output_tokens": 87}


# Демоград: место прогноза у спортсменов на стенде.
CANNED_GEOCODE = {"results": [{"name": "Демоград", "admin1": "Демоградская область",
                               "country": "", "lat": 55.75, "lon": 37.62}]}


def _forecast_payload():
    """Ответ Open-Meteo на 8 дней (вчера + 7): ясная тёплая погода без осадков.
    Формат — как у провайдера: {hourly: {time: [...], поле: [...]}, daily: …}."""
    day0 = datetime.combine(date.today() - timedelta(days=1), datetime.min.time())
    hourly = {key: [] for key in ("time", "temperature_2m", "apparent_temperature",
                                  "precipitation", "precipitation_probability",
                                  "weather_code", "wind_speed_10m", "wind_gusts_10m",
                                  "uv_index")}
    daily = {key: [] for key in ("time", "weather_code", "temperature_2m_min",
                                 "temperature_2m_max", "precipitation_sum",
                                 "sunrise", "sunset")}
    for offset in range(8):
        day = day0 + timedelta(days=offset)
        iso = day.strftime("%Y-%m-%d")
        daily["time"].append(iso)
        daily["weather_code"].append(1)
        daily["temperature_2m_min"].append(14.0)
        daily["temperature_2m_max"].append(23.0)
        daily["precipitation_sum"].append(0.0)
        daily["sunrise"].append(f"{iso}T05:50")
        daily["sunset"].append(f"{iso}T20:40")
        for hour in range(24):
            # Тепло днём, прохладно ночью: максимум в 14:00 ровно равен
            # суточному максимуму, минимум в 02:00 — суточному минимуму.
            temp = 18.5 + 4.5 * math.cos((hour - 14) * 2 * math.pi / 24)
            hourly["time"].append(f"{iso}T{hour:02d}:00")
            hourly["temperature_2m"].append(round(temp, 1))
            hourly["apparent_temperature"].append(round(temp - 0.5, 1))
            hourly["precipitation"].append(0.0)
            hourly["precipitation_probability"].append(0)
            hourly["weather_code"].append(1)
            hourly["wind_speed_10m"].append(3.0)
            hourly["wind_gusts_10m"].append(5.0)
            hourly["uv_index"].append(round(3 * max(0.0, 1 - abs(hour - 13) / 6), 1))
    return {"utc_offset_seconds": 10800, "timezone": "Europe/Moscow",
            "hourly": hourly, "daily": daily}


def canned_weather_get(url, params):
    """weather._http_get: заготовленные геокодер и прогноз вместо Open-Meteo."""
    import weather
    if url == weather.WEATHER_GEOCODE_URL:
        return CANNED_GEOCODE
    if url == weather.WEATHER_FORECAST_URL:
        return _forecast_payload()
    raise RuntimeError(f"демо-стенд: неожиданный адрес погоды: {url}")


# ── Окружение стенда ─────────────────────────────────────────────────────────

def _ensure_sys_path():
    for path in (str(DEMO_DIR), str(TESTS_DIR), str(REPO)):
        if path not in sys.path:
            sys.path.insert(0, path)


def _fake_request(method, path, body, args, bearer):
    """FakeRequest из conftest: api.handle_request работает без облака."""
    import conftest
    headers = {"Authorization": bearer} if bearer else None
    return conftest.FakeRequest(method, path, json_body=body, args=args or {},
                                headers=headers)


class _Upload:
    """Файл из multipart: как у Flask — объект с read()."""

    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data


def _multipart_files(content_type, raw):
    """multipart/form-data → {имя поля: _Upload(байты)}; без filename — мимо."""
    match = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not match:
        return {}
    boundary = b"--" + match.group(1).encode("ascii", errors="ignore")
    files = {}
    for part in raw.split(boundary):
        if not part or part.strip(b"\r\n") == b"--":
            continue
        part = part[2:] if part.startswith(b"\r\n") else part
        part = part[:-2] if part.endswith(b"\r\n") else part
        if b"\r\n\r\n" not in part:
            continue
        head, _, data = part.partition(b"\r\n\r\n")
        name = re.search(rb'name="([^"]*)"', head)
        filename = re.search(rb'filename="([^"]*)"', head)
        if name and filename:
            files[name.group(1).decode("ascii", errors="ignore")] = _Upload(data)
    return files


def install_network_guard():
    """socket.getaddrinfo пропускает только локальные адреса: забытый внешний
    вызов падает на месте, а не уходит в сеть (design, решение 9)."""
    real = socket.getaddrinfo

    def guarded(host, *args, **kwargs):
        ensure_local_host(host)
        return real(host, *args, **kwargs)

    guarded._demo_guard = True     # метка для теста: guard установлен
    socket.getaddrinfo = guarded


class DemoRuntime:
    """Всё подменённое окружение стенда в одном объекте.

    Подмены (design, решение 9):
    - get_storage_client → FakeClient поверх FakeBucket: настоящее хранилище
      не используется вовсе;
    - verify_token → три токена учёток стенда, чужой — None (401);
    - _ask_llm → заготовленный ответ;
    - weather._http_get → заготовленные геокодер и прогноз;
    - secret_manager → фейковый Secret Manager: конфиг LLM пишется той же
      write_llm_config_version, ключ никуда не уходит;
    - Garmin и Telegram выключены принудительно, независимо от окружения.
    """

    def __init__(self, accounts, app_path=None):
        self.accounts = accounts
        self.app_path = Path(app_path) if app_path else APP_JS
        self.bucket = None
        self.tokens = {}              # строка токена → {sub, email, name, ...}
        self.token_by_sub = {}        # sub учётки → строка токена
        self.base_url = None
        self.api = None

    def prepare(self):
        """Заглушки google.* из conftest, импорт api, подмены, данные."""
        _ensure_sys_path()
        # conftest до api: он подменяет модули google.* заглушками до импорта.
        import conftest
        import api
        import config
        import coach_store
        import garmin
        import storage
        import telegram_bot
        import weather
        self.api = api
        self.bucket = conftest.FakeBucket()
        api.get_storage_client = lambda: conftest.FakeClient(self.bucket)
        api._ask_llm = canned_ask
        weather._http_get = canned_weather_get
        weather._forecast_cache.clear()
        weather._geocode_cache.clear()
        # Garmin и Telegram выключены (design, решение 9): константы читаются
        # модулями при импорте, поэтому гасятся в их пространствах имён.
        garmin.GARMIN_MODE = "off"
        telegram_bot.TELEGRAM_MODE = "off"
        storage.secret_manager = lambda: conftest.FakeSecretManager()
        storage.LLM_KEY_SECRET = conftest.TEST_LLM_KEY_SECRET
        storage.write_llm_config_version(self.bucket, "anthropic", "demo-model",
                                         "demo-key", created_by="demo-stand")

        import ux_demo_data
        # Проверка токена подменяется до разведения данных: seed ходит теми
        # же маршрутами, что и фронтенд.
        api.verify_token = self.verify_token
        for acc in ux_demo_data.ACCOUNTS:
            token = make_token(acc["sub"], acc["email"], acc["name"])
            self.tokens[token] = {"sub": acc["sub"], "email": acc["email"],
                                  "name": acc["name"], "email_verified": True}
            self.token_by_sub[acc["sub"]] = token
            # Учётка появляется в реестре через тот же resolve_user, что и на
            # проде; одобрение и флаг тренера — служебная настройка стенда:
            # маршрут одобрения админский, а четвёртого токена у стенда нет.
            api.resolve_user(self.bucket, self.tokens[token])
            storage.set_user_status(self.bucket, acc["sub"], "approved", "demo-stand")
            coach_store.set_coach_flag(self.bucket, acc["sub"], acc["is_coach"],
                                       "demo-stand")
        ux_demo_data.seed(self._call, config.TERMS_REVISION)

    def token_for(self, kind):
        """Токен учётки по её ключу: athlete | newbie | coach."""
        for acc in self.accounts:
            if acc["kind"] == kind:
                return self.token_by_sub.get(acc["sub"])
        return None

    def verify_token(self, request):
        """Подмена api.verify_token: только токены учёток стенда."""
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        return self.tokens.get(auth[7:])

    def _call(self, method, path, sub, body=None, args=None):
        """Маршрут API от имени учётки sub (seed передаёт sub, а не токен):
        данные заводятся теми же хендлерами, что и на сайте (design, решение 9).
        Возвращает (code, data)."""
        text, code, _headers = self.api.handle_request(
            _fake_request(method, path, body, args,
                          f"Bearer {self.token_by_sub[sub]}"))
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {"raw": text}
        return code, data


# ── Раздача фронтенда ────────────────────────────────────────────────────────

CHOOSER_PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Демо-стенд — выбор учётки</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 34rem; margin: 4rem auto;
         padding: 0 1rem; color: #1a1a18; background: #f8f7f4; }
  h1 { font-size: 1.4rem; }
  li { margin: .6rem 0; font-size: 1.05rem; }
  a { color: #1d9e75; }
  p.small { color: #6b6b66; font-size: .9rem; }
</style>
</head>
<body>
<h1>Демо-стенд Running Tracker</h1>
<p>Настоящие экраны и API на синтетических данных. Состояние живёт в памяти
и пропадает при перезапуске стенда.</p>
<ul>
  <li><a href="/?as=athlete">Войти спортсменом — Анна Демидова</a></li>
  <li><a href="/?as=newbie">Войти новичком — Пётр Новиков</a></li>
  <li><a href="/?as=coach">Войти тренером — Ольга Тренерова</a></li>
</ul>
<p class="small">Учётка выбирается localStorage на этом браузере: чтобы сменить
её, выйдите в приложении или очистите localStorage для 127.0.0.1.</p>
</body></html>"""


class DemoHandler(BaseHTTPRequestHandler):
    """Фронтенд из рабочей копии + /api/… в api.handle_request."""

    runtime = None            # DemoRuntime, назначается в serve()

    def log_message(self, fmt, *args):    # тихий стенд: журнал не нужен
        pass

    # ── ответы ──

    def _send(self, code, body, content_type, extra=None):
        payload = body if isinstance(body, bytes) else body.encode("utf-8")
        headers = {"Content-Type": content_type, "Cache-Control": "no-store",
                   **(extra or {})}
        self.send_response(code)
        if code != 204:
            headers["Content-Length"] = str(len(payload))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if code != 204:
            self.wfile.write(payload)

    # ── маршруты ──

    def do_GET(self):
        parts = urlsplit(self.path)
        path = unquote(parts.path) or "/"
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if path == API_PREFIX or path.startswith(API_PREFIX + "/"):
            return self._api("GET", path, query)
        if path == "/":
            return self._chooser(query)
        if path in STATIC_FILES:
            return self._static(path)
        if path == MOCKUPS_PREFIX or path.startswith(MOCKUPS_PREFIX + "/"):
            code, payload, content_type = serve_mockups(path)
            return self._send(code, payload, content_type)
        if path == "/favicon.ico":
            return self._send(200, FAVICON, "image/x-icon")
        self._send(404, "нет такого файла на стенде", "text/plain; charset=utf-8")

    def do_POST(self):
        self._route_with_body("POST")

    def do_DELETE(self):
        self._route_with_body("DELETE")

    def do_OPTIONS(self):
        path = unquote(urlsplit(self.path).path) or "/"
        if path == API_PREFIX or path.startswith(API_PREFIX + "/"):
            return self._api("OPTIONS", path, {})
        self._send(204, "", "text/plain")

    def _route_with_body(self, method):
        parts = urlsplit(self.path)
        path = unquote(parts.path) or "/"
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if path != API_PREFIX and not path.startswith(API_PREFIX + "/"):
            self._send(404, "нет такого файла на стенде", "text/plain; charset=utf-8")
            return
        self._api(method, path, query)

    def _chooser(self, query):
        """Выбор учётки; ?as=X — сразу вход этой учёткой (токен в localStorage)."""
        html = CHOOSER_PAGE
        as_user = query.get("as")
        if as_user:
            token = self.runtime.token_for(as_user)
            if token is None:
                return self._send(404, "нет такой учётки на стенде",
                                  "text/plain; charset=utf-8")
            html += (f"<script>localStorage.setItem('g_id_token', '{token}');"
                     f"location.replace('/index.html');</script>")
        self._send(200, html, "text/html; charset=utf-8")

    def _static(self, path):
        content_type, mode = STATIC_FILES[path]
        source = self.runtime.app_path if path == "/app.js" else REPO / path.lstrip("/")
        try:
            if content_type.startswith("image/"):
                return self._send(200, source.read_bytes(), content_type)
            text = source.read_text(encoding="utf-8")
            if mode == "rewritten":
                text = rewrite_app_js(text, self.runtime.base_url)
            elif mode == "google-less":
                text = strip_google_script(text)
            self._send(200, text, content_type)
        except (OSError, ValueError) as e:
            self._send(500, str(e), "text/plain; charset=utf-8")

    def _api(self, method, path, query):
        """Запрос /api/… → FakeRequest → api.handle_request (design, решение 9)."""
        inner = "/" if path == API_PREFIX else path[len(API_PREFIX):] or "/"
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        content_type = self.headers.get("Content-Type") or ""
        json_body, files = None, None
        if "multipart/form-data" in content_type:
            files = _multipart_files(content_type, raw)   # файлы (например, FIT)
        elif raw and "json" in content_type:
            try:
                json_body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                json_body = None                    # как get_json(silent=True)
        bearer = self.headers.get("Authorization") or ""
        request = _fake_request(method, inner, json_body, query, bearer)
        if files:
            request.files = files
        try:
            text, code, headers = self.runtime.api.handle_request(request)
        except Exception as e:                       # стенд не должен падать
            self._send(500, json.dumps({"error": "demo_internal", "detail": str(e)}),
                       "application/json; charset=utf-8")
            return
        self._send(code, text, "application/json; charset=utf-8",
                   {k: v for k, v in headers.items() if k != "Content-Type"})


def serve(runtime, port, stdout=sys.stdout):
    """Поднять стенд и напечатать адрес (задача 1.1). Возвращает сервер."""
    server = ThreadingHTTPServer((HOST, port), DemoHandler)
    server.daemon_threads = True
    bound_port = server.server_address[1]
    runtime.base_url = f"http://{HOST}:{bound_port}{API_PREFIX}/"
    DemoHandler.runtime = runtime
    print(f"демо-стенд: http://{HOST}:{bound_port}/", file=stdout, flush=True)
    return server


def startup(argv=None):
    """Всё до запуска сервера: аргументы, проверки подмен, сетевая защита,
    окружение и данные. Тесты запускают её без сервера и проверяют guard."""
    # Windows-консоль пишет кириллицу в cp1251: стенд всегда говорит UTF-8.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Демо-стенд Running Tracker")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"порт (по умолчанию {DEFAULT_PORT}, 0 — свободный)")
    parser.add_argument("--app", default=None,
                        help="путь к app.js вместо файла репозитория (для тестов)")
    parser.add_argument("--mockups", default=None,
                        help="каталог макетов вместо docs/ui/mockups (для тестов)")
    args = parser.parse_args(argv)

    # Проверка обеих подмен ещё до запуска: без них стенд бесполезен, а молча
    # уйти в dev API нельзя (спека, «Адрес API не подменился»).
    _ensure_sys_path()
    app_source = (Path(args.app) if args.app else APP_JS).read_text(encoding="utf-8")
    rewrite_app_js(app_source, "http://127.0.0.1:x/api/")
    strip_google_script(INDEX_HTML.read_text(encoding="utf-8"))

    install_network_guard()
    if args.mockups:
        global MOCKUPS_DIR
        MOCKUPS_DIR = Path(args.mockups).resolve()
    import ux_demo_data
    runtime = DemoRuntime(ux_demo_data.ACCOUNTS, app_path=args.app)
    runtime.prepare()
    return runtime, args.port


def main(argv=None):
    runtime, port = startup(argv)
    server = serve(runtime, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
