"""Клиент LLM: запрос к провайдеру (Anthropic / OpenAI / Deepseek) и разбор ответа.

Без GCS: ключ, модель и уровень рассуждения приходят аргументами, конфиг LLM
читает и пишет storage.py. Промпты собирает llm_prompt.py.
"""
import json
import re

import httpx

from config import LLM_DEFAULT_EFFORT, LLM_EFFORT_LEVELS, LLM_MAX_TOKENS


def _turns(history, user_prompt):
    """Реплики диалога для провайдера: прошлые ходы (#46) и новый вопрос."""
    return [*(history or []), {"role": "user", "content": user_prompt}]


def _call_anthropic(model, api_key, system_prompt, user_prompt, max_tokens=1500,
                    history=None):
    res = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": _turns(history, user_prompt),
        },
        timeout=60.0,
    )
    res.raise_for_status()
    data = res.json()
    text = data["content"][0]["text"]
    return {
        "text": text,
        "input_tokens": data.get("usage", {}).get("input_tokens", 0),
        "output_tokens": data.get("usage", {}).get("output_tokens", 0),
    }


class LLMRefused(Exception):
    """Провайдер не стал отвечать: сработал фильтр или модель отклонила запрос.

    Приходит как HTTP 200, поэтому raise_for_status молчит: в ответе либо
    заполнено message.refusal при content = null, либо finish_reason =
    content_filter. Без явной обработки это доезжало до парсера JSON и
    превращалось в невнятную пятисотку. #38
    """


class LLMTruncated(Exception):
    """Ответ упёрся в бюджет вывода (finish_reason = length) и оборван."""


# Имя параметра лимита вывода. У моделей с рассуждением OpenAI старый
# max_tokens отклоняет, а новый покрывает и рассуждение, и видимый ответ.
# Провайдер, знающий только старое имя, ответит 400 с упоминанием нового —
# тогда повторяем запрос со старым, вместо того чтобы гадать по документации.
BUDGET_PARAM = "max_completion_tokens"
LEGACY_BUDGET_PARAM = "max_tokens"


def _post_chat(base_url, api_key, payload):
    return httpx.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=60.0,
    )


def _call_openai_compatible(base_url, model, api_key, system_prompt, user_prompt,
                            max_tokens=None, effort=None, history=None):
    """Универсальный клиент для OpenAI и Deepseek (одинаковый протокол)."""
    budget = max_tokens or LLM_MAX_TOKENS
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            *_turns(history, user_prompt),
        ],
        "response_format": {"type": "json_object"},
        "reasoning_effort": clean_effort(effort),
    }
    res = _post_chat(base_url, api_key, {**body, BUDGET_PARAM: budget})
    if res.status_code == 400 and BUDGET_PARAM in res.text:
        res = _post_chat(base_url, api_key, {**body, LEGACY_BUDGET_PARAM: budget})
    res.raise_for_status()
    data = res.json()

    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    finish = choice.get("finish_reason")

    if message.get("refusal"):
        raise LLMRefused(message["refusal"])
    if finish == "content_filter":
        raise LLMRefused("сработал фильтр безопасности провайдера")
    if finish == "length":
        raise LLMTruncated("ответ не поместился в бюджет вывода")

    text = message.get("content")
    if not text:
        raise ValueError("провайдер вернул пустой ответ без объяснения")

    usage = data.get("usage", {})
    return {
        "text": text,
        "input_tokens": usage.get("prompt_tokens", 0),
        "output_tokens": usage.get("completion_tokens", 0),
    }


def clean_effort(effort):
    """Неизвестный уровень молча заменяем дефолтом: чужая строка в теле
    запроса даёт 400 от провайдера, а конфиг мог быть записан до #38."""
    return effort if effort in LLM_EFFORT_LEVELS else LLM_DEFAULT_EFFORT


def call_llm(provider, model, api_key, system_prompt, user_prompt, effort=None,
             history=None):
    """history — прошлые реплики диалога [{role: user|assistant, content}] (#46)."""
    if provider == "anthropic":
        # Провайдер вне интерфейса (#38): ключа нет. Уровень рассуждения у
        # Anthropic задаётся не reasoning_effort, а output_config.effort —
        # прокинуть его сюда придётся вместе с возвратом провайдера.
        return _call_anthropic(model, api_key, system_prompt, user_prompt,
                               history=history)
    if provider == "openai":
        return _call_openai_compatible("https://api.openai.com/v1", model, api_key,
                                       system_prompt, user_prompt, effort=effort,
                                       history=history)
    if provider == "deepseek":
        return _call_openai_compatible("https://api.deepseek.com/v1", model, api_key,
                                       system_prompt, user_prompt, effort=effort,
                                       history=history)
    raise ValueError(f"Unknown provider: {provider}")


def parse_llm_json(text):
    """Извлекает первый JSON-объект из ответа LLM."""
    # Сначала пытаемся распарсить весь текст
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Иначе — между первой { и последней }
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise ValueError("No JSON object in LLM response")
    return json.loads(m.group(0))
