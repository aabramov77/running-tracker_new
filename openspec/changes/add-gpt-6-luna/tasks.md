## 1. Список моделей

- [x] 1.1 `app.js`: в `LLM_MODELS.openai` вторым пунктом `{ id: 'gpt-6-luna', label: 'GPT-6 Luna' }`
- [x] 1.2 `index.html`: `app.js?v=67`

## 2. Проверка

- [x] 2.1 Тест фронтенда: у OpenAI в `LLM_MODELS` есть `gpt-5.6-luna` и `gpt-6-luna`, первой идёт `gpt-5.6-luna`; полный прогон `pytest`
- [ ] 2.2 Dev-стенд: в «Профиле» у OpenAI выбирается GPT-6 Luna, сохранение с ключом и «Проверить ключ» дают ответ модели
