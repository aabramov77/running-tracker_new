"""Строго растущие часы в тестах (change stable-test-clock).

Часы остановлены (clock_source подменён константой): на настоящих часах
порядок разборов мог бы совпасть случайно, на остановленных — только если
фикстура growing_test_clock даёт время строго растущее. Код приложения эти
тесты не трогает.
"""
import datetime

import conftest

SUB = "u1"
FROZEN = datetime.datetime(2026, 10, 3, 12, 0, 0)


def _stop_clock(monkeypatch):
    """Остановленные часы поверх фикстуры: utcnow фикстуры растёт от FROZEN
    шагом в микросекунду, и порядок разборов — чистая детерминанта."""
    monkeypatch.setattr(conftest, "clock_source", lambda: FROZEN)


def test_threads_created_in_a_row_keep_their_order(ai_coach_store_module,
                                                   fake_bucket, monkeypatch):
    """Разборы, созданные подряд на остановленных часах, идут в порядке
    создания: случайный хвост идентификатора больше не решает ничего."""
    _stop_clock(monkeypatch)
    ai = ai_coach_store_module
    threads = [ai.create_ai_thread(fake_bucket, SUB, f"Разбор {i}")
               for i in range(5)]
    ids = [t["id"] for t in threads]
    assert ids == sorted(ids) and len(set(ids)) == 5

    for thread in threads:                      # после реплики в каждом
        ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "вопрос")
    listed = ai.list_ai_threads(fake_bucket, SUB)
    assert [t["id"] for t in listed] == list(reversed(ids))


def test_current_telegram_thread_is_the_latest_one(ai_coach_store_module,
                                                   fake_bucket, monkeypatch):
    """Текущий разбор Telegram — самый поздний из двух, созданных подряд на
    остановленных часах, а не случайный из равных по времени."""
    _stop_clock(monkeypatch)
    ai = ai_coach_store_module
    first = ai.create_ai_thread(fake_bucket, SUB, "Первый", channel="telegram")
    second = ai.create_ai_thread(fake_bucket, SUB, "Второй", channel="telegram")
    assert ai.current_telegram_thread(fake_bucket, SUB)["id"] == second["id"]
    assert first["id"] != second["id"]
