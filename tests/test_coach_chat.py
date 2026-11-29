"""Чат тренера и спортсмена (#44): хранилище сообщений против фейкового бакета.

Маршруты и права доступа проверяются в test_routes.py — здесь только то, как
ветка хранится, читается страницами и считает непрочитанное.
"""
import json

import pytest

A, C = "u1", "c1"          # спортсмен и тренер


def _say(coach_store_module, bucket, role, text, coach=C):
    sender = A if role == "athlete" else coach
    return coach_store_module.append_chat_message(bucket, A, coach, sender, role, text)


def _texts(page):
    return [m["text"] for m in page["messages"]]


# ── запись и порядок ──────────────────────────────────────────────────────────

def test_messages_come_back_in_the_order_they_were_sent(coach_store_module, fake_bucket):
    for i, role in enumerate(["athlete", "coach", "coach", "athlete", "coach"]):
        _say(coach_store_module, fake_bucket, role, f"m{i}")
    page = coach_store_module.read_chat(fake_bucket, A, C)
    assert _texts(page) == ["m0", "m1", "m2", "m3", "m4"]
    assert page["has_more"] is False


def test_message_carries_author_and_time(coach_store_module, fake_bucket):
    msg = _say(coach_store_module, fake_bucket, "coach", "  Привет!  ")
    assert msg["text"] == "Привет!"
    assert msg["from_sub"] == C and msg["from_role"] == "coach"
    assert msg["ts"].endswith("Z")
    (stored,) = coach_store_module.read_chat(fake_bucket, A, C)["messages"]
    assert stored == msg


def test_every_message_is_its_own_immutable_object(coach_store_module, fake_bucket):
    """Ни общего файла ветки, ни перезаписи: политика хранилища — append-only."""
    first = _say(coach_store_module, fake_bucket, "athlete", "раз")
    path = coach_store_module.p_chat_msg(A, C, first["id"])
    before = fake_bucket._store[path]

    for i in range(5):
        _say(coach_store_module, fake_bucket, "coach", f"ещё {i}")

    assert fake_bucket._store[path] == before
    prefix = coach_store_module.p_chat_prefix(A, C)
    assert len([n for n in fake_bucket._store if n.startswith(prefix)]) == 6


def test_ids_keep_growing_even_when_the_clock_does_not(coach_store_module, gcs_store_module,
                                                       fake_bucket, monkeypatch):
    """Грубые или отстающие часы инстанса не должны ставить новое сообщение
    раньше уже показанного — иначе опрос по after его пропустит."""
    import datetime as dt

    class FrozenClock(dt.datetime):
        @classmethod
        def utcnow(cls):
            return cls(2026, 10, 3, 12, 0, 0)

    # Идентификатор и его время даёт gcs_store._next_message_id (#103)
    monkeypatch.setattr(gcs_store_module, "datetime", FrozenClock)
    monkeypatch.setattr(coach_store_module, "datetime", FrozenClock)
    ids = [_say(coach_store_module, fake_bucket, "athlete", f"m{i}")["id"] for i in range(4)]
    assert ids == sorted(ids) and len(set(ids)) == 4
    assert _texts(coach_store_module.read_chat(fake_bucket, A, C)) == ["m0", "m1", "m2", "m3"]


@pytest.mark.parametrize("text,reason", [
    ("", "empty_message"),
    ("   \n ", "empty_message"),
    (None, "empty_message"),
    (42, "empty_message"),
    ("я" * 2001, "message_too_long"),
])
def test_message_text_is_validated(coach_store_module, fake_bucket, text, reason):
    with pytest.raises(coach_store_module.ChatError, match=reason):
        _say(coach_store_module, fake_bucket, "athlete", text)
    assert coach_store_module.read_chat(fake_bucket, A, C)["messages"] == []


def test_longest_allowed_message_is_accepted(coach_store_module, fake_bucket):
    _say(coach_store_module, fake_bucket, "athlete", "я" * 2000)
    assert len(coach_store_module.read_chat(fake_bucket, A, C)["messages"][0]["text"]) == 2000


# ── страницы и курсоры ────────────────────────────────────────────────────────

def test_first_page_is_the_latest_messages(coach_store_module, fake_bucket):
    for i in range(7):
        _say(coach_store_module, fake_bucket, "athlete", f"m{i}")
    page = coach_store_module.read_chat(fake_bucket, A, C, limit=3)
    assert _texts(page) == ["m4", "m5", "m6"]
    assert page["has_more"] is True


def test_before_pages_back_through_history(coach_store_module, fake_bucket):
    for i in range(7):
        _say(coach_store_module, fake_bucket, "athlete", f"m{i}")
    latest = coach_store_module.read_chat(fake_bucket, A, C, limit=3)
    older = coach_store_module.read_chat(fake_bucket, A, C, limit=3,
                                     before=latest["messages"][0]["id"])
    assert _texts(older) == ["m1", "m2", "m3"] and older["has_more"] is True
    oldest = coach_store_module.read_chat(fake_bucket, A, C, limit=3,
                                      before=older["messages"][0]["id"])
    assert _texts(oldest) == ["m0"] and oldest["has_more"] is False


def test_after_returns_only_newer_messages(coach_store_module, fake_bucket):
    seen = _say(coach_store_module, fake_bucket, "athlete", "старое")
    assert coach_store_module.read_chat(fake_bucket, A, C, after=seen["id"])["messages"] == []
    _say(coach_store_module, fake_bucket, "coach", "новое")
    assert _texts(coach_store_module.read_chat(fake_bucket, A, C, after=seen["id"])) == ["новое"]


@pytest.mark.parametrize("cursor", ["../../registry", "abc", "20261003T120000000000", ""])
def test_cursor_must_look_like_a_message_id(coach_store_module, fake_bucket, cursor):
    """Курсор приходит из запроса и сравнивается с именами объектов."""
    if cursor == "":
        assert coach_store_module.read_chat(fake_bucket, A, C, after=cursor)["messages"] == []
        return
    with pytest.raises(coach_store_module.ChatError, match="bad_cursor"):
        coach_store_module.read_chat(fake_bucket, A, C, after=cursor)
    with pytest.raises(coach_store_module.ChatError, match="bad_cursor"):
        coach_store_module.read_chat(fake_bucket, A, C, before=cursor)
    with pytest.raises(coach_store_module.ChatError, match="bad_cursor"):
        coach_store_module.mark_chat_read(fake_bucket, A, C, "athlete", cursor)


# ── непрочитанные ─────────────────────────────────────────────────────────────

def test_unread_counts_only_the_other_sides_messages(coach_store_module, fake_bucket):
    _say(coach_store_module, fake_bucket, "athlete", "вопрос")
    _say(coach_store_module, fake_bucket, "athlete", "и ещё")
    _say(coach_store_module, fake_bucket, "coach", "ответ")
    assert coach_store_module.chat_unread(fake_bucket, A, C, "coach") == 2
    assert coach_store_module.chat_unread(fake_bucket, A, C, "athlete") == 1


def test_marking_read_clears_unread_for_that_reader_only(coach_store_module, fake_bucket):
    _say(coach_store_module, fake_bucket, "athlete", "вопрос")
    _say(coach_store_module, fake_bucket, "coach", "ответ")
    coach_store_module.mark_chat_read(fake_bucket, A, C, "coach")
    assert coach_store_module.chat_unread(fake_bucket, A, C, "coach") == 0
    assert coach_store_module.chat_unread(fake_bucket, A, C, "athlete") == 1

    _say(coach_store_module, fake_bucket, "athlete", "спасибо")
    assert coach_store_module.chat_unread(fake_bucket, A, C, "coach") == 1


def test_read_mark_only_moves_forward(coach_store_module, fake_bucket):
    first = _say(coach_store_module, fake_bucket, "athlete", "раз")
    second = _say(coach_store_module, fake_bucket, "athlete", "два")
    assert coach_store_module.mark_chat_read(fake_bucket, A, C, "coach", second["id"]) == second["id"]
    assert coach_store_module.mark_chat_read(fake_bucket, A, C, "coach", first["id"]) == second["id"]
    assert coach_store_module.chat_unread(fake_bucket, A, C, "coach") == 0


def test_cannot_mark_read_past_the_last_message(coach_store_module, fake_bucket):
    """Отметка «из будущего» спрятала бы сообщения, которых ещё нет."""
    only = _say(coach_store_module, fake_bucket, "athlete", "раз")
    future = "29991231T235959999999-athlete-ffffffff"
    assert coach_store_module.mark_chat_read(fake_bucket, A, C, "coach", future) == only["id"]
    _say(coach_store_module, fake_bucket, "athlete", "два")
    assert coach_store_module.chat_unread(fake_bucket, A, C, "coach") == 1


def test_marking_an_empty_thread_writes_nothing(coach_store_module, fake_bucket):
    assert coach_store_module.mark_chat_read(fake_bucket, A, C, "coach") == ""
    assert fake_bucket._store == {}


# ── ветки не смешиваются ──────────────────────────────────────────────────────

def test_each_coach_has_a_separate_thread(coach_store_module, fake_bucket):
    _say(coach_store_module, fake_bucket, "athlete", "первому тренеру", coach="c1")
    _say(coach_store_module, fake_bucket, "athlete", "второму тренеру", coach="c2")
    assert _texts(coach_store_module.read_chat(fake_bucket, A, "c1")) == ["первому тренеру"]
    assert _texts(coach_store_module.read_chat(fake_bucket, A, "c2")) == ["второму тренеру"]
    assert coach_store_module.chat_unread(fake_bucket, A, "c2", "coach") == 1


def test_thread_lives_in_the_athletes_namespace(coach_store_module, fake_bucket):
    _say(coach_store_module, fake_bucket, "coach", "привет")
    coach_store_module.mark_chat_read(fake_bucket, A, C, "athlete")
    assert all(name.startswith(f"users/{A}/coach_chat/{C}/") for name in fake_bucket._store)


def test_foreign_objects_in_the_thread_folder_are_ignored(coach_store_module, fake_bucket):
    _say(coach_store_module, fake_bucket, "athlete", "настоящее")
    prefix = coach_store_module.p_chat_prefix(A, C)
    fake_bucket.blob(prefix + "notes.json").upload_from_string(json.dumps({"text": "мусор"}))
    assert _texts(coach_store_module.read_chat(fake_bucket, A, C)) == ["настоящее"]


# ── уведомление о правке плана тренером (#60) ─────────────────────────────────

PLAN = {"id": "p-1", "race_name": "HM", "race_date": "2026-11-01"}


def test_plan_change_is_an_ordinary_message_from_the_coach(coach_store_module, fake_bucket):
    msg = coach_store_module.notify_plan_change(fake_bucket, A, C, "weeks", PLAN, 4,
                                            "Длительную сократил")
    assert msg["text"] == "Тренер изменил план «HM»: Длительную сократил"
    assert (msg["from_role"], msg["from_sub"]) == ("coach", C)
    assert (msg["kind"], msg["change"], msg["plan_id"], msg["plan_version"]) == \
           ("plan_change", "weeks", "p-1", 4)
    (stored,) = coach_store_module.read_chat(fake_bucket, A, C)["messages"]
    assert stored == msg
    assert coach_store_module.chat_unread(fake_bucket, A, C, "athlete") == 1
    assert coach_store_module.chat_unread(fake_bucket, A, C, "coach") == 0


@pytest.mark.parametrize("change,plan,text", [
    ("create", PLAN, "Тренер создал план «HM»"),
    ("meta", PLAN, "Тренер изменил карточку гонки плана «HM»"),
    ("weeks", {"id": "p-2", "race_date": "2026-11-01"}, "Тренер изменил план «Забег 2026-11-01»"),
    ("weeks", {"id": "p-3"}, "Тренер изменил план «Без названия»"),
])
def test_plan_change_text_names_the_plan(coach_store_module, fake_bucket, change, plan, text):
    msg = coach_store_module.notify_plan_change(fake_bucket, A, C, change, plan)
    assert msg["text"] == text and "plan_version" not in msg


def test_extra_fields_cannot_forge_the_author(coach_store_module, fake_bucket):
    msg = coach_store_module.append_chat_message(fake_bucket, A, C, C, "coach", "текст",
                                             {"from_role": "athlete", "from_sub": A,
                                              "id": "x", "kind": "plan_change"})
    assert (msg["from_role"], msg["from_sub"], msg["kind"]) == ("coach", C, "plan_change")
    assert msg["id"] != "x"
