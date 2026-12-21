"""Pytest fixtures: import main.py with cloud deps stubbed.

storage.py / api.py import google-cloud-storage and google-auth, which are not
installed in the local/test environment. Ничего из этого не трогается на этапе
импорта, поэтому модули подменяются заглушками до первого import.
fitparse and httpx ARE installed and used for real.
"""
import json
import sys
import threading
import types
from datetime import datetime as _real_datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
# main.py импортирует соседей (domain, llm_prompt) — корень репозитория должен
# быть на sys.path, иначе импорт упадёт и здесь, и в Cloud Run бы не совпало.
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
# Synthetic, GPS-free FIT committed to the repo → runs in CI.
SYNTHETIC_FIT = REPO / "tests" / "fixtures" / "synthetic_activity.fit"
# Optional real personal run (gitignored) → richer local-only assertions.
FIT_FIXTURE = REPO / "tests" / "fixtures" / "sample_activity.fit"
# #101: synthetic FIT of a non-Garmin watch (committed) and the real file from
# the issue (personal GPS track, gitignored — local-only test).
OTHER_WATCH_FIT = REPO / "tests" / "fixtures" / "synthetic_other_watch.fit"
OTHER_WATCH_REAL_FIT = REPO / "tests" / "fixtures" / "other_watch_activity.fit"


def fit_generator():
    """tests/fixtures/make_synthetic_fit.py как модуль: тесты собирают варианты
    FIT в памяти (build_other_watch(session_hr=0) и т. п.)."""
    import importlib.util
    path = REPO / "tests" / "fixtures" / "make_synthetic_fit.py"
    spec = importlib.util.spec_from_file_location("make_synthetic_fit", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stub(name):
    if name not in sys.modules:
        sys.modules[name] = types.ModuleType(name)


# Stub Google Cloud / Functions Framework (not needed for pure-function tests).
for _m in [
    "google", "google.cloud", "google.cloud.storage",
    "google.oauth2", "google.oauth2.id_token",
    "google.auth", "google.auth.transport", "google.auth.transport.requests",
    "google.api_core", "google.api_core.exceptions",
    "functions_framework",
]:
    _stub(_m)
sys.modules["functions_framework"].http = lambda f: f  # passthrough decorator


# Исключения GCS, которые storage ловит при записи с предусловием (#53, #35).
class PreconditionFailed(Exception):
    """412: if_generation_match не совпал с поколением объекта."""


class NotFound(Exception):
    """404: объекта (или запрошенного его поколения) нет."""


sys.modules["google.api_core.exceptions"].PreconditionFailed = PreconditionFailed
sys.modules["google.api_core.exceptions"].NotFound = NotFound

# httpx / fitparse: use the real package if present, otherwise stub.
for _m in ["httpx", "fitparse"]:
    try:
        __import__(_m)
    except Exception:
        _stub(_m)


@pytest.fixture(scope="session")
def storage_module():
    """Слой данных (#36): GCS-хелперы, реестр, контекст для LLM."""
    import storage
    return storage


@pytest.fixture(scope="session")
def api_module():
    """HTTP-слой (#36): таблица маршрутов, хендлеры, диспетчер."""
    import api
    return api


@pytest.fixture(scope="session")
def gcs_store_module():
    """Нижний слой (#103): клиент GCS, пути, запись с предусловием, ветки сообщений."""
    import gcs_store
    return gcs_store


@pytest.fixture(scope="session")
def coach_store_module():
    """Тренер (#44): роль и связь «спортсмен → тренер»; вынесен из storage (#103)."""
    import coach_store
    return coach_store


@pytest.fixture(scope="session")
def ai_coach_store_module():
    """ИИ-тренер: разборы, правки плана, память, новый план; вынесен из storage (#103)."""
    import ai_coach_store
    return ai_coach_store


@pytest.fixture(scope="session")
def garmin_store_module():
    """Garmin Connect (#107): подключение, согласие, токены, связи, очередь."""
    import garmin_store
    return garmin_store


@pytest.fixture(scope="session")
def telegram_store_module():
    """Telegram (#43): одноразовые коды привязки, запись пользователя,
    обратный индекс аккаунта."""
    import telegram_store
    return telegram_store


@pytest.fixture(scope="session")
def starts_store_module():
    """Старты пользователя и лента (#30), вынесены из storage (#103)."""
    import starts_store
    return starts_store


@pytest.fixture(scope="session")
def fit_module():
    """Разбор FIT: байты файла → сводка, круги, сэмплы (вынесен из storage)."""
    import fit_parser
    return fit_parser


@pytest.fixture(scope="session")
def llm_module():
    """Клиент LLM: запрос к провайдеру и разбор ответа (вынесен из storage)."""
    import llm_client
    return llm_client


# ── In-memory fake GCS (mirrors the google-cloud-storage surface main.py uses) ─

class FakeBlob:
    """Как у настоящего Blob, `generation` известно не всегда: у объекта из
    bucket.blob() его нет до reload() или записи, у объекта из get_blob() и
    list_blobs() оно загружено сразу."""

    def __init__(self, bucket, name, generation=None):
        self._bucket = bucket
        self._store = bucket._store
        self.name = name
        self.generation = generation

    def exists(self):
        return self.name in self._store

    def reload(self):
        if self.name not in self._store:
            raise NotFound(self.name)
        self.generation = self._bucket._generations[self.name]

    def upload_from_string(self, data, content_type=None, if_generation_match=None):
        # 0 — «объекта быть не должно», иначе — номер поколения, поверх
        # которого пишем. Без параметра запись безусловная, как и раньше.
        current = self._bucket._generations.get(self.name, 0)
        if if_generation_match is not None and if_generation_match != current:
            raise PreconditionFailed(self.name)
        self._bucket._put(self.name, data.encode("utf-8") if isinstance(data, str) else bytes(data))
        self.generation = self._bucket._generations[self.name]

    def _data(self):
        # Объект с известным generation читает именно это поколение. Если его
        # успели перезаписать, в бакете без версионирования его уже нет.
        current = self._bucket._generations.get(self.name)
        if current is None or self.generation not in (None, current):
            raise NotFound(self.name)
        return self._store[self.name]

    def download_as_text(self):
        return self._data().decode("utf-8")

    def download_as_bytes(self):
        return self._data()

    def delete(self):
        self._store.pop(self.name, None)
        self._bucket._generations.pop(self.name, None)


class FakeBucket:
    """Backed by a dict {object_path: bytes}. Implements only what main.py calls:
    blob(), get_blob(), list_blobs(prefix=), copy_blob().

    У каждого объекта есть номер поколения: он растёт при любой записи и не
    повторяется, как в GCS. На нём держатся записи с if_generation_match."""

    def __init__(self):
        self._store = {}
        self._generations = {}
        self._clock = 0

    def _put(self, name, data):
        self._clock += 1
        self._store[name] = data
        self._generations[name] = self._clock

    def blob(self, name):
        return FakeBlob(self, name)

    def get_blob(self, name):
        """Объект с загруженным generation или None, если его нет."""
        if name not in self._store:
            return None
        return FakeBlob(self, name, self._generations[name])

    def list_blobs(self, prefix=""):
        return [FakeBlob(self, n, self._generations[n])
                for n in sorted(self._store) if n.startswith(prefix)]

    def copy_blob(self, src_blob, dst_bucket, dst_name, if_generation_match=None):
        # Предусловие — на объект назначения, как в GCS (#35).
        current = dst_bucket._generations.get(dst_name, 0)
        if if_generation_match is not None and if_generation_match != current:
            raise PreconditionFailed(dst_name)
        dst_bucket._put(dst_name, src_blob._store[src_blob.name])
        return FakeBlob(dst_bucket, dst_name, dst_bucket._generations[dst_name])


def put_json(bucket, path, obj):
    """Кладёт объект в бакет напрямую — подготовка данных в тестах. Код
    приложения так не пишет: у него каждая запись с предусловием (#35)."""
    bucket.blob(path).upload_from_string(json.dumps(obj, ensure_ascii=False))


def interleave(fake_bucket, monkeypatch, competitor, before_read=False):
    """Один раз вклинивает competitor() в чужое «прочитал — записал»: на
    первом get_blob, после чтения содержимого (данные у пишущего устарели).

    before_read — ещё раньше: между чтением номера поколения и содержимого.
    """
    real_get, pending = fake_bucket.get_blob, [competitor]

    def get_blob(name):
        blob = real_get(name)
        if not pending:
            return blob
        run = pending.pop()
        if blob is None or before_read:
            run()
            return blob
        read = blob.download_as_text

        def download_as_text():
            text = read()
            run()
            return text

        blob.download_as_text = download_as_text
        return blob

    monkeypatch.setattr(fake_bucket, "get_blob", get_blob)


class FakeClient:
    def __init__(self, bucket):
        self._bucket = bucket

    def bucket(self, name):
        return self._bucket


@pytest.fixture(autouse=True)
def _reset_registry_cache(storage_module):
    """Кэш реестра — глобальный для модуля, а модуль живёт всю сессию.
    Без сброса состояние протекает между тестами и между файлами."""
    storage_module._registry_cache["data"] = None
    storage_module._registry_cache["ts"] = 0.0
    yield


class _Everyone:
    """Множество, в котором есть все: «соглашение принято каждым»."""
    def __contains__(self, sub):
        return True

    def add(self, sub):
        pass


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_terms: настоящая проверка принятия соглашения (#111)")


@pytest.fixture(autouse=True)
def _terms_accepted(request, monkeypatch):
    """Пользовательское соглашение (#111): без принятия API закрыт. Тестам
    маршрутов это не мешает — по умолчанию все считаются принявшими текущую
    редакцию. Тест с меткой real_terms получает настоящую проверку с пустым
    кэшем."""
    import terms_store
    if request.node.get_closest_marker("real_terms"):
        monkeypatch.setattr(terms_store, "_accepted_current", set())
    else:
        monkeypatch.setattr(terms_store, "_accepted_current", _Everyone())
    yield


@pytest.fixture(autouse=True)
def _offline_weather(monkeypatch):
    """Погода (#72) в тестах в сеть не ходит: иначе контекст ИИ и маршруты
    плана дёргали бы Open-Meteo. Тест, которому нужен прогноз, подменяет
    _http_get сам. Кэши модуля глобальные — сбрасываем, как кэш реестра."""
    import weather

    def offline(url, params):
        raise RuntimeError("сеть в тестах выключена")

    monkeypatch.setattr(weather, "_http_get", offline)
    weather._forecast_cache.clear()
    weather._geocode_cache.clear()
    yield


# ── Строго растущие часы в тестах (change stable-test-clock) ──────────────────
# Порядок разборов и реплик ИИ-тренера определяется временем в начале их
# идентификаторов, а часы Windows дают одно и то же значение тысячам вызовов
# подряд. Отсюда случайные падения трёх тестов (proposal.md): разборы, созданные
# один за другим, получают одно время, и порядок решает случайный хвост id.

_CLOCK_LOCK = threading.Lock()
_CLOCK_STATE = None


def clock_source():
    """Исходное время тестовых часов — настоящее. Тест, которому нужны
    остановленные часы, подменяет эту функцию (design, решение 2)."""
    return _real_datetime.utcnow()


class GrowingDatetime(_real_datetime):
    """datetime с utcnow(), который не стоит и не идёт назад: значение не
    меньше прошлого + 1 микросекунда (design, решение 1). Дата и время
    остаются настоящими. Прошлое значение защищено блокировкой: недели
    черновика плана строятся в нескольких потоках."""

    @classmethod
    def utcnow(cls):
        global _CLOCK_STATE
        with _CLOCK_LOCK:
            now = clock_source()
            if _CLOCK_STATE is not None and now <= _CLOCK_STATE:
                now = _CLOCK_STATE + _real_datetime.resolution
            _CLOCK_STATE = now
        return cls(now.year, now.month, now.day, now.hour, now.minute,
                   now.second, now.microsecond)


@pytest.fixture(autouse=True)
def growing_test_clock(monkeypatch):
    """Подмена часов только в модулях, дающих идентификаторы разборов и реплик
    ИИ-тренера (design, решение 3): с часами, идущими шагом в секунду во всех
    остальных, падали только три теста из proposal.md. Поверх фикстуры тест
    может поставить свои остановленные часы, как
    test_ids_keep_growing_even_when_the_clock_does_not."""
    import ai_coach_store
    import gcs_store
    monkeypatch.setattr(ai_coach_store, "datetime", GrowingDatetime)
    monkeypatch.setattr(gcs_store, "datetime", GrowingDatetime)
    yield


TEST_LLM_KEY_SECRET = "projects/test-project/secrets/llm-api-key-test"


class FakeSecretManager:
    """Secret Manager в памяти (#55): версии секрета по полному имени.
    broken = True — любой вызов падает с SecretError(503), как недоступный API."""

    def __init__(self):
        self.versions = {}
        self.calls = []
        self.broken = False

    def _check(self, op):
        import gcp_rest
        if self.broken:
            raise gcp_rest.SecretError(503, op)

    def add_version(self, secret, data):
        self.calls.append(("add_version", secret))
        self._check("addVersion")
        number = 1 + sum(1 for name in self.versions if name.startswith(secret + "/"))
        name = f"{secret}/versions/{number}"
        self.versions[name] = data
        return name

    def access(self, version_name):
        import gcp_rest
        self.calls.append(("access", version_name))
        self._check("access")
        if version_name not in self.versions:
            raise gcp_rest.SecretError(404, "access")
        return self.versions[version_name]


@pytest.fixture(autouse=True)
def fake_secrets(monkeypatch):
    """Ключ LLM в тестах пишется в фейковый Secret Manager, а стенд считается
    настроенным (LLM_KEY_SECRET задан). Тест сценария «стенд без секрета»
    обнуляет storage.LLM_KEY_SECRET сам."""
    import storage
    fake = FakeSecretManager()
    monkeypatch.setattr(storage, "secret_manager", lambda: fake)
    monkeypatch.setattr(storage, "LLM_KEY_SECRET", TEST_LLM_KEY_SECRET)
    return fake


@pytest.fixture
def fake_bucket():
    return FakeBucket()


@pytest.fixture
def patched_api(api_module, fake_bucket, monkeypatch):
    """HTTP-слой, у которого get_storage_client() отдаёт фейковый бакет.
    Патчим имя в api: оно связано импортом и на storage уже не смотрит."""
    monkeypatch.setattr(api_module, "get_storage_client", lambda: FakeClient(fake_bucket))
    return api_module


# ── HTTP-запрос и вызов диспетчера (общие для тестов маршрутов) ───────────────

class FakeRequest:
    def __init__(self, method="GET", path="/", json_body=None, args=None,
                 content_length=None, headers=None):
        self.method = method
        self.path = path
        self._json = json_body
        self.args = args or {}
        self.files = None
        self.headers = {"Authorization": "Bearer test-token", **(headers or {})}
        # Как у запроса без тела, по умолчанию атрибута нет вовсе: api читает
        # его через getattr (#53).
        if content_length is not None:
            self.content_length = content_length

    def get_json(self, silent=False):
        return self._json


@pytest.fixture
def api(patched_api, fake_bucket, monkeypatch):
    """runs_api с подменённой проверкой токена: тут проверяется маршрутизация,
    а не подпись Google. Пользователь по умолчанию одобрен."""
    def call(request, sub="u1", email="runner@example.com", approved=True,
             email_verified=True):
        token = {"sub": sub, "email": email, "email_verified": email_verified,
                 "name": "Runner"}
        monkeypatch.setattr(patched_api, "verify_token", lambda r: token)
        patched_api.resolve_user(fake_bucket, token)
        if approved:
            patched_api.set_user_status(fake_bucket, sub, "approved", "admin-sub")
        return patched_api.handle_request(request)
    return call
