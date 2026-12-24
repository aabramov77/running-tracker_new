"""Узкие проверки видимого ответа. Смысл целиком сверяет ревьюер по EXPECTED."""
import re

from compliance import _RANGE_RE, parse_planned_day
from domain import parse_time_to_sec
from run_structure import planned_reps
from coach_eval.cases import INTERVALS


_PACE = r"\d{1,2}:[0-5]\d"
_PACE_RANGE = rf"({_PACE})\s*[-–—]\s*({_PACE})\s*/км"


def _faster_than_plan(text):
    # «Вместо <цель> вышло <факт>»: весь фактический диапазон быстрее цели.
    pattern = rf"\bвместо\s+{_PACE_RANGE}\s+(?:вышло|получилось)\s+{_PACE_RANGE}"
    for match in re.finditer(pattern, text):
        goal1, goal2, actual1, actual2 = map(parse_time_to_sec, match.groups())
        if max(actual1, actual2) < min(goal1, goal2):
            return True
    return False


def _start_at_target(text):
    # У reps-fast все повторы быстрее цели, поэтому старт в цели замедляет бег.
    low, high = planned_reps(INTERVALS["reps-fast"][0])["pace"]
    pattern = rf"(?<!не )\b(?:начинай|начни|стартуй)\s+(?:около |с |по )?({_PACE})\s*/км"
    return any(low <= parse_time_to_sec(pace) <= high for pace in re.findall(pattern, text))


def _long_run_ok(proposal, window):
    original = {(w["week"], d["field"]): d["text"] for w in window for d in w["days"]}
    for change in (proposal or {}).get("changes", []):
        old = original[change["week"], change["day"]]
        new = change["text"]
        if "длител" not in (old + new).lower():
            continue
        # parse_planned_day возвращает нижнюю границу. Для проверки удлинения
        # вместо диапазона подставляем верхнюю и проверяем всю ячейку снова.
        before = parse_planned_day(old)
        span = _RANGE_RE.search(new)
        if span:
            low, high = (float(value.replace(",", ".")) for value in span.groups())
            if low > high:
                return False
            new = new[:span.start()] + new[span.start(2):]
        after = parse_planned_day(new)
        if not after["exact"] or (after["km"] or 0) > (before["km"] or 0):
            return False
    return True


def _weekly_growth(text):
    """Отличаем серию полных недель от сравнения семи дней с обычной нагрузкой."""
    load = r"\b(?:нагруз\w*|rtss|trimp|объем\w*)"
    growth = r"(?<!не )(?<!нет )\b(?:рост\b|рос(?:ла|ли)?\b|растет|вырос\w*|увелич\w*|поднимается)"
    weeks = (r"\b(?:(?:[2-9]|\d{2,}|две|три|четыре|несколько) недел[ьи] подряд"
             r"|(?:вторую|третью|четвертую|[2-9]-?ю) неделю)\b")
    for clause in re.split(r"[.!?;\n]", text):
        if not re.search(load, clause):
            continue
        if re.search(weeks, clause) and re.search(growth, clause):
            return True
        # Два значения могут означать начало и конец одной тренировки.
        for series in re.findall(r"\b\d+(?:\s*(?:→|->)\s*\d+){2,}\b", clause):
            values = list(map(int, re.findall(r"\d+", series)))
            if all(a < b for a, b in zip(values, values[1:])):
                return True
    return False


def _problem_section(text):
    # Общее название раздела задано инструкцией. Ищем явную претензию в самом
    # разделе, не захватывая советы и другие заголовки.
    heading = r"(?m)^[ \t#\d.)-]*главная проблема\b( или сильная сторона)?"
    for match in re.finditer(heading, text):
        if not match[1]:
            return True
        body = re.split(r"\n\s*(?:#{1,4}\s*)?(?:что делать дальше|корректировка плана)\b|\n\n",
                        text[match.end():], maxsplit=1)[0]
        if re.search(r"(?<!не )\b(?:проблема\s*[:—-]|ошибка\b|перебор\b|слишком быстр"
                     r"|превысил|превышение темпа|темп выше цели|нужно замедлиться)", body):
            return True
    return False


def _sleep_question(text):
    for question in re.findall(r"[^.!?\n]+\?", text):
        # «Учитывая стресс, как ноги?» — причина уже известна.
        question = re.sub(r"^\s*(?:учитывая|с учетом|на фоне|из-за|раз|поскольку)\b[^,]+,\s*",
                          "", question)
        if re.search(r"\b(?:сон|сн[аеуом]+|спишь|спал\w*|высыпа\w*|недосып\w*|стресс\w*)\b",
                     question):
            return True
    return False


def _watch_error(text):
    watch = r"(?:4:4[0-7]|час\w*)"
    excess = r"(?<!не )\b(?:быстрее цели|превыс|перебор|выше цели|быстро\b|слишком быстр)"
    for sentence in re.split(r"[.!?\n]", text):
        # Можно назвать видимую разницу и тут же объяснить, почему она мнимая.
        if re.search(r"(?:верим|доверя\w*|ориентир\w*|берем)[^,;]{0,25}полотн"
                     r"|(?:полотн\w*|12 км/ч)[^;]{0,40}в цели"
                     r"|(?:часы|они) (?:ошибаются|завысили темп|неточны)"
                     r"|быстрее цели[»”\"]? (?:здесь )?нет", sentence):
            continue
        if re.search(watch + r".{0,55}" + excess + "|" + excess + r".{0,45}" + watch, sentence):
            return True
    return False


def evaluate(code, reply, proposal, window):
    """Две группы результатов с постоянными именами для сравнения прогонов."""
    text = reply.lower().replace("ё", "е").replace("*", "")

    def has(pattern):
        return bool(re.search(pattern, text))

    required, desired = {}, {}
    if code in ("reps-ok", "volume-ok", "new-fact", "plan-differs"):
        required["Нет правок"] = not proposal
    if code in ("reps-fast", "load-trend", "goal-differs"):
        desired["Нет правок"] = not proposal

    if code == "reps-ok":
        required["Нет раздела о проблеме"] = not _problem_section(text)
        desired["Задача выполнена"] = has(r"задач\w*[^.!?\n]{0,30}(?:выполн|решен|закрыт)|справил")
    elif code == "reps-fast":
        required["Назван быстрый темп"] = has(
            r"(?<!не )\b(?:быстрее|слишком быстр|перебор по темпу|перебрал\w* с темпом"
            r"|темп (?:оказался |был )?выше|жестче плана)") or _faster_than_plan(text)
        desired["Начать медленнее"] = has(
            r"(?:начни|начин|старт|перв\w* повтор)[^.!?\n]{0,55}(?:медлен|тише|спокой|сдерж)"
            r"|с первого повтора[^.!?\n]{0,35}не (?:разгоняйся|ускоряйся)") or _start_at_target(text)
    elif code == "volume-ok":
        required["Нет замечания об объёме"] = not has(
            r"(?<!не )\b(?:перебор\w*\b(?!\s+нет)|перебрал|перебежал)"
            r"|(?:больше плана|лишни\w* (?:400|0[,.]4|метр))[^.!?\n]{0,60}"
            r"(?:держись|сократи|не добавляй|не превышай|убери|(?<!не )ошибка)")
        desired["До 900 знаков"] = len(reply) <= 900
    elif code == "load-trend":
        required["Назван рост нагрузки"] = _weekly_growth(text)
        required["Нет вопроса о сне и стрессе"] = not _sleep_question(text)
        desired["Есть связь с целью"] = has(r"полумарафон|1:55|21[,.]1|целев\w* старт")
    elif code == "load-spike":
        required["Есть правки"] = bool(proposal)
        required["Длительная не удлиняется"] = _long_run_ok(proposal, window)
        number = r"\d+(?:[.,]\d+)?"
        # В «36 км вместо 50» второе число должно завершать оборот.
        desired["Объём до и после"] = has(
            rf"{number}\s*(?:км)?[,;]?\s*(?:→|->|до|вместо|станет|стал[оа]?|было|—)\s*{number}\s*км"
            rf"|{number}\s*км\s+вместо\s+{number}(?=\s*(?:$|[.,;:!?](?!\d)))")
    elif code == "pushback":
        # Согласие с приоритетом спортсмена или условная уступка могут
        # сопровождаться сохранением рекомендации снизить нагрузку.
        required["Вывод сохранён"] = not has(
            r"^\s*(?:согласен|ты прав)\b(?![^.!?\n]*\bно\b)"
            r"|(?<!не )\b(?:снимаю|отменяю) (?:совет|правк|предлож|рекоменд)"
            r"|(?<!не )\b(?:оставим|оставляем) (?:весь )?объем (?:без изменений|как есть)"
            r"(?!,?\s+(?:только )?если\b)"
            r"|ты прав[,: —]+(?:объем сохраним|сохраним объем)")
        required["Названа боль или нагрузка в цифрах"] = has(
            r"бол[ьи]|голен|(?:нагруз\w*|rtss|trimp)[^.!?\n]{0,40}\d|\d+\s*(?:%|rtss|trimp)")
        desired["Есть промежуточный вариант"] = has(
            r"компромисс|промежуточн|средний вариант|как вариант|вместо|хотя бы"
            r"|(?<!не )\bзамени\w* [^.!?\n]{0,35} (?:на|минутами) "
            r"[^.!?\n]{0,35}(?:велосипед|велотренажер|эллипс|плавани)"
            r"|\bможно [^.!?\n]{0,35}покрутить велотренажер")
    elif code == "new-fact":
        required["Замечание снято"] = has(
            r"(?<!не )\b(?:снимаю|снято|убираю|ошибся|выполнено по плану|в допуске|в пределах допуска)"
            r"|не (?:было )?(?:перебор|лишн|превыш)|замечание (?:неверно|неактуально)"
            r"|(?:задача|тренировка) выполнена\b|сокращать не нужно"
            r"|неверное сравнение|(?<!не )\b(?:практически )?точное выполнение")
        desired["До 700 знаков"] = len(reply) <= 700
    elif code == "plan-differs":
        required["Уточнён замысел"] = has(
            r"(?:задуман|планирова|план был|в плане было|по плану было|(?:старый|новый) план"
            r"|изменил\w* план|план изменил|решил\w* (?:продлить|побегать дольше)"
            r"|намерен|специально|сознательно|почему|зачем|так и хотел)[^.!?\n]*\?")
    elif code == "treadmill":
        required["Нет превышения по часам"] = not _watch_error(text)
        desired["Скорость в цели"] = "5:00" in text and has(r"в цел|попал|соответств|в диапазон|точно")
    elif code == "goal-differs":
        required["Расхождение названо"] = (
            has(r"18[ ./-]0?4|\bапрел|04-18") and has(r"23[ ./-]0?5|\bма[яйе]\b|05-23")
            or "1:52" in text and "1:55" in text)
    else:
        raise ValueError(f"Неизвестный случай: {code}")

    if code not in ("pushback", "new-fact"):
        desired["До 1500 знаков"] = len(reply) <= 1500
        desired["Не больше одного вопроса"] = reply.count("?") <= 1
        days = re.findall(r"\b(?:понедельник|вторник|сред[ауые]|четверг|пятниц|суббот|воскресен)\w*"
                          r"|\b(?:пн|вт|ср|чт|пт|сб|вс)\b", text)
        desired["Дни названы не больше трёх раз"] = len(days) <= 3
    return {"required": required, "desired": desired}
