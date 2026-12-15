"""Пользовательское соглашение (#111): принятие редакции пользователем.

Принятие — версионная запись пользователя (users/<sub>/terms/), как согласие
Garmin: новая версия на каждую новую принятую редакцию, история не удаляется.
Текущая редакция — config.TERMS_REVISION; без её принятия API закрыт (api.py).

Кэш _accepted_current — пользователи, принявшие текущую редакцию, в памяти
экземпляра функции (design, решение 4). Устареть он не может: принятие
только накапливается, а новая редакция приходит с деплоем, то есть с новыми
экземплярами и пустым кэшем. Непринявших не кэшируем — так подхватывается
принятие, записанное через другой экземпляр.
"""
from config import TERMS_REVISION
from gcs_store import (p_terms_manifest, p_terms_ver, read_state_record,
                       state_record_history, write_state_record)

ACCEPT_REASON = "принятие соглашения"

_accepted_current = set()


def accepted_revision(bucket, sub):
    """Последняя принятая пользователем редакция или None."""
    return (read_state_record(bucket, p_terms_manifest(sub)) or {}).get("revision")


def has_accepted_current(bucket, sub):
    """Пользователь принял текущую редакцию."""
    if sub in _accepted_current:
        return True
    if accepted_revision(bucket, sub) == TERMS_REVISION:
        _accepted_current.add(sub)
        return True
    return False


def terms_status(bucket, sub):
    """{current, accepted} для /me."""
    accepted = TERMS_REVISION if sub in _accepted_current else accepted_revision(bucket, sub)
    return {"current": TERMS_REVISION, "accepted": accepted}


def accept(bucket, sub, email, revision):
    """Принятие редакции → текущая версия записи. Повтор той же редакции
    новой версии не создаёт."""
    record = write_state_record(bucket, p_terms_manifest(sub),
                                lambda v: p_terms_ver(sub, v),
                                {"revision": revision, "email": email},
                                author=email, reason=ACCEPT_REASON)
    if revision == TERMS_REVISION:
        _accepted_current.add(sub)
    return record


def acceptance_history(bucket, sub):
    """Все принятия пользователя, от старых к новым."""
    return state_record_history(bucket, p_terms_manifest(sub), lambda v: p_terms_ver(sub, v))
