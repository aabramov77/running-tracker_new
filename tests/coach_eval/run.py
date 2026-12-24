"""Ручной прогон контрольных разборов. Только команда ask обращается к модели."""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coach_eval import cases, checks
import ai_coach_store as coach
import llm_client
from config import LLM_DEFAULT_EFFORT, LLM_EFFORT_LEVELS


KEY = "COACH_EVAL_API_KEY"
GROUPS = {"required": "Обязательные", "desired": "Желательные"}


def _json(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _checks(prompt, answer):
    if "error" in answer:
        # Сбой остаётся в знаменателе и не даёт баллов за отсутствие правок.
        template = checks.evaluate(prompt["code"], "", None, prompt["window"])
        return {group: dict.fromkeys(names, False) for group, names in template.items()}
    return checks.evaluate(prompt["code"], answer["reply"], answer["proposal"], prompt["window"])


def _answer(args, key, prompt):
    result = {"input_tokens": 0, "output_tokens": 0}
    try:
        response = llm_client.call_llm(args.provider, args.model, key, prompt["system"],
                                       prompt["question"], effort=args.effort,
                                       history=prompt["history"])
    except llm_client.LLMRefused:
        result["error"] = "llm_refused"
    except llm_client.LLMTruncated:
        result["error"] = "llm_truncated"
    except Exception as exc:
        # Сообщения и тела ошибок провайдера могут содержать часть ключа.
        status = getattr(getattr(exc, "response", None), "status_code", None)
        result["error"] = f"http_{status}" if isinstance(status, int) else "provider_error"
    else:
        result.update(input_tokens=response["input_tokens"], output_tokens=response["output_tokens"])
        try:
            reply, envelope = coach.parse_coach_reply(response["text"])
        except ValueError:
            result["error"] = "empty_reply"
        else:
            proposal = coach.clean_proposal(envelope.get("proposal"), prompt["window"])
            result.update(reply=reply, proposal=proposal, length=len(reply))
    result["checks"] = _checks(prompt, result)
    return result


def _scores(report):
    for case in report["cases"]:
        answers = case["answers"]
        for group in GROUPS:
            for name in answers[0]["checks"][group]:
                passed = sum(a["checks"][group][name] for a in answers)
                yield (case["code"], group, name), (passed, len(answers))


def _markdown(report):
    answers = [a for case in report["cases"] for a in case["answers"]]
    lines = [f"# {report['model']} · {report['date']}", "",
             f"Провайдер: {report['provider']}. Глубина рассуждения: {report['effort']}.",
             f"Запросов: {len(answers)}, сбоев: {sum('error' in a for a in answers)}.",
             f"Токены: вход {sum(a['input_tokens'] for a in answers)}, "
             f"выход {sum(a['output_tokens'] for a in answers)}.", ""]
    if "rechecked_at" in report:
        lines += [f"Дата пересчёта: {report['rechecked_at']}.", ""]
    if report["provider"] == "deepseek":
        lines += ["DeepSeek не получает пробежки Garmin в приложении.", ""]
    lines += ["| Случай | Группа | Проверка | Доля | Итог |", "|---|---|---|---|---|"]
    for (code, group, name), (n, total) in _scores(report):
        verdict = "—"
        if group == "required":
            verdict = "пройдена" if 3 * n >= 2 * total else "провалена"
        lines.append(f"| {code} | {GROUPS[group]} | {name} | {n}/{total} | {verdict} |")
    for case in report["cases"]:
        lines += ["", f"## {case['code']}", "", case["question"], "", "Ожидаемые выводы:", ""]
        lines.extend(f"- {item}" for item in case["expected"])
        for number, a in enumerate(case["answers"], 1):
            lines += ["", f"### Ответ {number}", "",
                      f"Токены (вход/выход): {a['input_tokens']}/{a['output_tokens']}."]
            if "error" in a:
                lines.append(f"Сбой: {a['error']}.")
                continue
            lines += [f"Знаков: {a['length']}.", "", a["reply"], ""]
            if a["proposal"]:
                lines += ["```json", _json(a["proposal"]).strip(), "```", ""]
            for group, label in GROUPS.items():
                lines.append(f"- {label}: " + "; ".join(
                    f"{'✓' if ok else '✗'} {name}" for name, ok in a["checks"][group].items()))
    return "\n".join(lines) + "\n"


def ask(args, key):
    prompts = _read(args.prompts)
    report = dict(provider=args.provider, model=args.model, effort=args.effort,
                  date=datetime.now(timezone.utc).isoformat(), cases=[])
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [p for p in prompts for _ in range(args.repeat)]
        answers = pool.map(lambda p: _answer(args, key, p), jobs)
        for p in prompts:
            report["cases"].append(dict(code=p["code"], question=p["question"],
                                        expected=p["expected"],
                                        answers=[next(answers) for _ in range(args.repeat)]))
    for suffix, text in [(".json", _json(report)), (".md", _markdown(report))]:
        _write(Path(str(args.out) + suffix), text.replace(key, "[скрыто]"))


def recheck(args):
    report = _read(args.report)
    prompts = _read(args.prompts)
    by_code = {p["code"]: p for p in prompts}
    codes = {case["code"] for case in report["cases"]}
    if (len(by_code) != len(prompts) or len(codes) != len(report["cases"])
            or codes != by_code.keys()):
        raise ValueError("Коды случаев отчёта и комплекта различаются или повторяются")
    for case in report["cases"]:
        prompt = by_code[case["code"]]
        if case["question"] != prompt["question"]:
            raise ValueError(f"Вопросы отчёта и комплекта различаются: {case['code']}")
        for answer in case["answers"]:
            answer["checks"] = _checks(prompt, answer)
    report["rechecked_at"] = datetime.now(timezone.utc).isoformat()

    # Подготовить обе версии до записи. Проверить оба имени, даже если занят
    # только Markdown; режим x защищает и от параллельного запуска.
    outputs = [(Path(f"{args.out}.json"), _json(report)), (Path(f"{args.out}.md"), _markdown(report))]
    for path, _ in outputs:
        if path.exists():
            raise FileExistsError(f"Файл уже существует: {path}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    for path, text in outputs:
        with path.open("xb") as target:
            target.write(text.encode("utf-8"))


def compare(before, after):
    old, new = dict(_scores(before)), dict(_scores(after))
    if old.keys() != new.keys():
        raise ValueError("Наборы случаев или проверок различаются")
    lines = [f"# {before['model']} → {after['model']}", "",
             "| Случай | Группа | Проверка | До | После |", "|---|---|---|---|---|"]
    worse = []
    for key, (a, n) in old.items():
        code, group, name = key
        b, m = new[key]
        lines.append(f"| {code} | {GROUPS[group]} | {name} | {a}/{n} | {b}/{m} |")
        if b * n < a * m:
            worse.append(f"- {code} · {GROUPS[group]} · {name}: {a}/{n} → {b}/{m}")

    def desired(scores):
        counts = [v for k, v in scores.items() if k[1] == "desired"]
        return f"{sum(x for x, _ in counts)}/{sum(y for _, y in counts)}"

    lines += ["", f"Желательные всего: {desired(old)} → {desired(new)}.",
              "", "## Что стало хуже", "", *(worse or ["Ухудшений нет."])]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Собрать запросы без сети")
    build.add_argument("--out", type=Path, required=True)
    run = commands.add_parser("ask", help="Отправить готовые запросы модели (платно)")
    run.add_argument("prompts", type=Path)
    run.add_argument("--provider", choices=("openai", "deepseek"), required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--effort", choices=LLM_EFFORT_LEVELS, default=LLM_DEFAULT_EFFORT)
    run.add_argument("--repeat", type=int, default=3)
    run.add_argument("--out", type=Path, required=True)
    recalc = commands.add_parser("recheck", help="Пересчитать проверки сохранённых ответов без сети")
    recalc.add_argument("report", type=Path, help="JSON-отчёт прогона")
    recalc.add_argument("prompts", type=Path, help="Исходный комплект запросов")
    recalc.add_argument("--out", type=Path, required=True, help="Новое имя отчёта без расширения")
    diff = commands.add_parser("compare", help="Сравнить два отчёта")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    args = parser.parse_args(argv)
    if args.command == "build":
        _write(args.out, _json(cases.build_all()))
    elif args.command == "ask":
        key = os.environ.get(KEY, "").strip()
        if not key:
            parser.error(f"Задайте переменную окружения {KEY}")
        if args.repeat < 1:
            parser.error("--repeat должен быть положительным")
        ask(args, key)
    elif args.command == "recheck":
        try:
            recheck(args)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(f"Не удалось пересчитать отчёт: {exc}")
    else:
        print(compare(_read(args.before), _read(args.after)))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
