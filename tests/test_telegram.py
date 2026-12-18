"""ИИ-тренер в Telegram (#43).

Модель не вызывается: ход идёт через ai_turn.run_ai_turn с подменённым ask,
поэтому проверяется то, что уходит провайдеру и что остаётся в хранилище.
"""
import json

import pytest

from conftest import FakeRequest, put_json

SUB = "u1"


def _reply(text="Ок."):
    return {"text": json.dumps({"reply": text}, ensure_ascii=False),
            "input_tokens": 1, "output_tokens": 1}


def _user(sub=SUB, email="runner@example.com", role="user"):
    return {"sub": sub, "email": email, "role": role}


@pytest.fixture
def llm_ask():
    """ask для run_ai_turn: записывает системные промпты и отвечает из очереди."""
    calls, replies = [], []

    def ask(cfg, system, user, history=None):
        calls.append({"system": system, "user": user, "history": history})
        reply = replies.pop(0) if replies else _reply()
        if isinstance(reply, Exception):
            raise reply
        return reply

    ask.calls, ask.replies = calls, replies
    return ask


def _seed_garmin_run(storage_module, fake_bucket, run_id=7, date="2026-05-01"):
    storage_module.save_run(fake_bucket, SUB, {"id": run_id, "date": date, "dist": 12.0,
                                               "type": "easy"},
                            origin={"source": "garmin", "garmin_activity_id": "1"})


# ── причина telegram у данных Garmin (задача 1.3) ─────────────────────────────

def test_telegram_turn_without_the_flag_excludes_garmin_runs(
        patched_api, fake_bucket, storage_module, ai_coach_store_module, llm_ask):
    """TELEGRAM_GARMIN выключен: пробежки Garmin не входят в ход даже при
    согласии, ответ несёт причину telegram (design, решение 9)."""
    import ai_turn
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)

    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "Разбор")
    result = ai_turn.run_ai_turn(fake_bucket, _user(), thread, "Как неделя?",
                                 channel="telegram", garmin_allowed=False, ask=llm_ask)

    question, answer = result["messages"]
    assert question["channel"] == "telegram" and answer["channel"] == "telegram"
    assert result["garmin_excluded"] == {"reason": "telegram"}
    assert answer["garmin_excluded"] == "telegram" and answer["garmin_data"] is False
    assert "2026-05-01" not in llm_ask.calls[0]["system"]
    assert result["usage"] == {"count": 1, "limit": 30}


def test_telegram_turn_with_garmin_run_attached_is_409_without_spending(
        patched_api, fake_bucket, storage_module, ai_coach_store_module, llm_ask):
    """Прикреплённая пробежка Garmin при выключенном флаге — отказ до захвата
    попытки (как на сайте), счётчик не меняется."""
    import ai_turn
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)
    (garmin_run,) = [r for r in storage_module.read_runs(fake_bucket, SUB) if r["id"] == 7]

    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "Разбор")
    with pytest.raises(ai_turn.TurnError) as exc:
        ai_turn.run_ai_turn(fake_bucket, _user(), thread, "Как пробежка?",
                            run=garmin_run, channel="telegram", garmin_allowed=False,
                            ask=llm_ask)
    assert exc.value.code == "garmin_ai_not_allowed"
    assert exc.value.status == 409 and exc.value.data == {"reason": "telegram"}
    assert llm_ask.calls == []
    assert patched_api.read_advice_usage(fake_bucket, SUB).get("count", 0) == 0


def test_telegram_turn_with_the_flag_on_takes_garmin_runs(
        patched_api, fake_bucket, storage_module, ai_coach_store_module, llm_ask):
    """TELEGRAM_GARMIN включён и согласие есть: данные Garmin входят в ход,
    ответ подписан признаком garmin_data (сценарий «Флаг включён»)."""
    import ai_turn
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)

    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "Разбор")
    result = ai_turn.run_ai_turn(fake_bucket, _user(), thread, "Как неделя?",
                                 channel="telegram", garmin_allowed=True, ask=llm_ask)

    assert "garmin_excluded" not in result
    assert result["messages"][1]["garmin_data"] is True
    assert "2026-05-01" in llm_ask.calls[0]["system"]
