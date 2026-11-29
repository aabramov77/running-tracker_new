"""Тренер (#44): роль тренера и связь «спортсмен → тренер», доступ тренера.

Вынесено из storage.py (#103). Отметки живут в реестре пользователей, поэтому
модуль читает и меняет его через функции storage (_fresh_registry,
read_registry, update_registry, append_user_event); storage этот модуль не
импортирует, его вызывает только api. Чат тренера и спортсмена пока в storage.
"""
from datetime import datetime

from storage import _fresh_registry, append_user_event, read_registry, update_registry


# ── Тренер (#44): роль и связь «спортсмен → тренер» ──────────────────────────
# Обе отметки живут в реестре, а не в профиле: реестр и так читается на каждый
# запрос, а список спортсменов тренера получается фильтром, без обхода чужих
# профилей. Это авторизационные метаданные; история — в users/events/.

class CoachLinkError(ValueError):
    """Этого тренера выбрать нельзя. Код причины — str(исключения)."""


def _is_active_coach(rec):
    return bool(rec and rec.get("is_coach") and rec.get("status") == "approved")


def set_coach_flag(bucket, target_sub, is_coach, actor_sub):
    """Админ назначает или снимает тренера. Возвращает запись или None.

    Снятие заодно отвязывает его спортсменов: иначе у них в профиле остался бы
    тренер, которого уже нет, а при повторном назначении доступ вернулся бы
    без их ведома.
    """
    released = []

    def change(registry):
        released.clear()            # при повторе собирается заново
        users = registry["users"]
        rec = users.get(target_sub)
        if rec is None:
            return None
        now = datetime.utcnow().isoformat() + "Z"
        rec["is_coach"] = bool(is_coach)
        rec["updated_at"] = now
        if not is_coach:
            for user in users.values():
                if user.get("coach_sub") == target_sub:
                    user["coach_sub"] = None
                    user["updated_at"] = now
                    released.append(user["sub"])
        return rec

    rec = update_registry(bucket, change)
    if rec is None:
        return None
    append_user_event(bucket, target_sub,
                      "coach_grant" if is_coach else "coach_revoke", actor_sub)
    for sub in released:
        append_user_event(bucket, sub, "coach_clear", actor_sub,
                          {"previous": target_sub, "reason": "coach_revoked"})
    return rec


def set_user_coach(bucket, sub, coach_sub):
    """Спортсмен выбирает тренера или отказывается от него (coach_sub=None).

    Доступ к данным даёт именно эта запись, поэтому ставит её только сам
    владелец данных. Поднимает CoachLinkError, если выбрать нельзя.
    """
    coach_sub = coach_sub or None
    seen = {}

    def change(registry):
        users = registry["users"]
        rec = users.get(sub)
        if rec is None:
            raise CoachLinkError("user_not_found")
        if coach_sub:
            if coach_sub == sub:
                raise CoachLinkError("cannot_coach_yourself")
            if not _is_active_coach(users.get(coach_sub)):
                raise CoachLinkError("not_a_coach")
        seen.update(rec=rec, previous=rec.get("coach_sub"))
        if seen["previous"] == coach_sub:
            return None
        rec["coach_sub"] = coach_sub
        # Разрешение править планы давалось прежнему тренеру. Новому действует
        # значение по умолчанию (#60).
        rec.pop("coach_plan_edit", None)
        rec["updated_at"] = datetime.utcnow().isoformat() + "Z"
        return rec

    if update_registry(bucket, change) is not None:
        append_user_event(bucket, sub, "coach_select" if coach_sub else "coach_clear", sub,
                          {"coach_sub": coach_sub, "previous": seen["previous"]})
    return seen["rec"]


def _coach_card(rec):
    """Что о тренере видят остальные: имя, но не почта."""
    return {"sub": rec["sub"], "name": rec.get("name") or "Тренер"}


def list_coaches(bucket):
    """Кого сейчас можно выбрать тренером."""
    users = read_registry(bucket).get("users", {})
    cards = [_coach_card(u) for u in users.values() if _is_active_coach(u)]
    return sorted(cards, key=lambda card: card["name"].lower())


def current_coach(bucket, sub):
    """Действующий тренер пользователя или None.

    Связь на тренера, которого с тех пор отклонили, считается недействующей —
    запись в реестре остаётся, но доступа она не даёт.
    """
    users = read_registry(bucket).get("users", {})
    coach = users.get((users.get(sub) or {}).get("coach_sub"))
    return _coach_card(coach) if _is_active_coach(coach) else None


def _is_coached_by(athlete, coach_sub):
    return bool(athlete and athlete.get("status") == "approved"
                and athlete.get("coach_sub") == coach_sub)


def coach_plan_edit_allowed(rec):
    """Разрешил ли спортсмен своему тренеру править планы (#60). Поля нет —
    разрешил: по умолчанию переключатель включён."""
    return (rec or {}).get("coach_plan_edit") is not False


def coach_access(bucket, coach_sub, athlete_sub):
    """Единственная проверка права тренера на данные спортсмена:
    None — права нет, "view" — только просмотр, "edit" — и правка планов.

    Реестр читается мимо кэша: спортсмен, снявший тренера или выключивший
    правку, закрывает доступ сразу, а не через REGISTRY_TTL_SEC на соседнем
    инстансе.
    """
    users = _fresh_registry(bucket).get("users", {})
    athlete = users.get(athlete_sub)
    if not (_is_active_coach(users.get(coach_sub)) and _is_coached_by(athlete, coach_sub)):
        return None
    return "edit" if coach_plan_edit_allowed(athlete) else "view"


def set_coach_plan_edit(bucket, sub, allow):
    """Спортсмен разрешает или запрещает тренеру править планы (#60).

    Разрешение — часть связи с тренером, поэтому без действующего тренера
    ставить нечего: CoachLinkError("no_coach").
    """
    allow = bool(allow)
    seen = {}

    def change(registry):
        users = registry["users"]
        rec = users.get(sub)
        if rec is None or not _is_active_coach(users.get(rec.get("coach_sub"))):
            raise CoachLinkError("no_coach")
        seen["rec"] = rec
        if coach_plan_edit_allowed(rec) == allow:
            return None
        rec["coach_plan_edit"] = allow
        rec["updated_at"] = datetime.utcnow().isoformat() + "Z"
        return rec

    rec = update_registry(bucket, change)
    if rec is not None:
        append_user_event(bucket, sub, "coach_plan_edit_allow" if allow else "coach_plan_edit_deny",
                          sub, {"coach_sub": rec["coach_sub"]})
    return seen["rec"]


def my_coach(bucket, sub, fresh=False):
    """(карточка действующего тренера или None, можно ли ему править планы) —
    из одного снимка реестра, чтобы тренер и переключатель не разошлись.

    fresh — мимо кэша инстанса: карточке «Мой тренер» нужно то, что стоит на
    самом деле; счётчику непрочитанных хватает кэша."""
    users = (_fresh_registry(bucket) if fresh else read_registry(bucket)).get("users", {})
    rec = users.get(sub) or {}
    coach = users.get(rec.get("coach_sub"))
    return (_coach_card(coach) if _is_active_coach(coach) else None), coach_plan_edit_allowed(rec)


def list_athletes_of(bucket, coach_sub):
    """Спортсмены тренера: [{sub, name, can_edit}]. None — пользователь не тренер."""
    users = _fresh_registry(bucket).get("users", {})
    if not _is_active_coach(users.get(coach_sub)):
        return None
    athletes = [{"sub": u["sub"], "name": u.get("name") or u.get("email") or "Спортсмен",
                 "can_edit": coach_plan_edit_allowed(u)}
                for u in users.values() if _is_coached_by(u, coach_sub)]
    return sorted(athletes, key=lambda a: a["name"].lower())


def active_coach_sub(bucket, sub):
    """sub действующего тренера пользователя или None — по свежему реестру."""
    users = _fresh_registry(bucket).get("users", {})
    coach_sub = (users.get(sub) or {}).get("coach_sub")
    return coach_sub if _is_active_coach(users.get(coach_sub)) else None
