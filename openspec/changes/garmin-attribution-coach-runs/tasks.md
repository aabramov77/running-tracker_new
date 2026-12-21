# Tasks

## 1. Правило подписи на сервере

- [x] 1.1 `garmin.source_label(run)` (design, решение 1): `None` для пробежки не из Garmin; «Garmin» без модели или с пустой моделью; модель как есть, если она начинается со слова «Garmin» без учёта регистра; иначе «Garmin <модель>». Проверка — тест в `tests/test_garmin.py` на примерах `Forerunner 965`, `Garmin Fenix 8`, `garmin edge 540`, `"  "`, без поля, `source: "manual"`; в `tests/test_frontend_sanity.py` — `garminSourceLabel` из `app.js` даёт те же ответы на тех же примерах (кроме `source`, которого JS-функция не проверяет).

## 2. Снимок подписи у ИИ-тренера

- [x] 2.1 `ai_turn.py`: у вопроса с прикреплённой пробежкой из Garmin рядом с `run_title` сохраняется `run_attribution` из `garmin.source_label`; у ручной пробежки поля нет (design, решение 2). Проверка — тест в `tests/test_ai_coach.py`: вопрос с пробежкой из Garmin (`device` «Forerunner 965») хранит `run_attribution: "Garmin Forerunner 965"`, вопрос с ручной пробежкой — без поля; содержимое контекста модели для обоих не меняется (имеющиеся тесты контекста зелёные без правок).
- [x] 2.2 `create_ai_thread`: карточка разбора, открытого у пробежки из Garmin, хранит `run_attribution`; `list_ai_threads` отдаёт у элемента `run_id` и `run_attribution` (design, решения 2 и 3). Проверка — тест в `tests/test_ai_coach.py`: разбор у пробежки из Garmin в `GET /ai-coach/threads` и в `GET /ai-coach/threads/{id}` несёт подпись, а после скрытия пробежки (логическое удаление `DELETE /`, как кнопкой «Удалить» в журнале) подпись в списке остаётся; разбор у ручной пробежки и общий разбор — без поля.
- [x] 2.3 Удаление данных из Garmin (design, решение 5): `_unlink_garmin_run_questions` убирает `run_attribution` вместе с `run_title`, `_neutralize_garmin_threads` — вместе с названием и `run_id`. Проверка — тесты `test_erase_unlinks_garmin_run_from_questions` и `test_erase_rewrites_garmin_run_thread_and_keeps_athlete_words` в `tests/test_garmin.py` дополнены: после удаления в вопросе и в карточке нет `run_attribution`; в бакете нигде не остаётся строки модели устройства этого пользователя.

## 3. Бот

- [x] 3.1 `telegram_bot.py`: строка `/last` — «Разбираю пробежку: {run_title} · {подпись}», если `garmin.source_label` дал подпись, иначе как раньше (design, решение 6; спека `telegram-bot`, сценарий «Разбор последней пробежки из Garmin»). Проверка — тест в `tests/test_telegram.py`: при `TELEGRAM_GARMIN=on`, согласии и пробежке из Garmin с `device` «Forerunner 965» бот пишет «Разбираю пробежку: … · Garmin Forerunner 965»; `test_last_command_reviews_the_latest_run` и `test_last_on_a_garmin_run_is_refused_without_spending` зелёные без правок.

## 4. Сайт

- [x] 4.1 `app.js` (design, решение 4): подпись `<span class="garmin-badge">` после названия на плашке `aiRunChipHtml` у вопроса (из `m.run_attribution`), у вопроса, ожидающего ответа (`garminBadgeHtml(run)`), в списке разборов и в заголовке разбора (из `run_attribution`); без поля при известном `run_id` — из пробежки в `runs`, если она из Garmin. Проверка — статические проверки в `tests/test_frontend_sanity.py`: плашка, список и заголовок используют `run_attribution` и запасной путь через `runs`; подпись выводится через `escapeHtml`/`textContent`. В Browser pane на dev — сценарии «Пробежка из Garmin прикреплена к вопросу ИИ-тренеру», «Разбор пробежки из Garmin в списке» и «Ручная пробежка у ИИ-тренера» из спеки `garmin-connect`.

## 5. Итог

- [x] 5.1 Полный прогон `python -m pytest` зелёный (с поправкой на известный флаки `test_ai_dialog_memory.py`); `grep` — в новом коде нет `blob.delete`/`delete_blob`, кроме уже существующего стирания данных Garmin.

## 6. Исправления по ревью кода (2026-12-21)

- [x] 6.1 Список разборов (`aiRenderThreads` в `app.js`): между названием и подписью нет пробела — выходит «2026-12-14Garmin Forerunner 965». Добавить пробел перед подписью, только когда она есть (design, решение 4). Проверка — в `tests/test_frontend_sanity.py` разметка строки списка с подписью содержит пробел перед `garmin-badge`, без подписи лишнего пробела нет.
- [x] 6.2 Заголовок разбора: `#ai-title-badge` — отдельный ребёнок `.week-header` (`justify-content: space-between`), поэтому на широком экране подпись стоит посередине строки, далеко от названия. Объединить `#ai-title` и `#ai-title-badge` в один блок слева с отступом между ними; без подписи заголовок выглядит как раньше (design, решение 4). Проверка — в `tests/test_frontend_sanity.py`: оба элемента лежат в одной обёртке внутри `.week-header`; в Browser pane или headless-браузере на 390 и 1000 px подпись стоит рядом с названием, счётчик лимита — справа.
- [x] 6.3 Плашка «открыть тренировку» (`#ai-focus` в `aiRender`): без подписи Garmin — сейчас она повторяет подпись из заголовка строкой выше (design, решение 4). Проверка — в `tests/test_frontend_sanity.py`: плашка под заголовком подписи не несёт, плашка у вопроса несёт.
- [x] 6.4 `index.html`: поднять `app.js?v=70` до `v=71` (и `style.css?v=`, если меняется `style.css`) — правило `README.md`; версия 70 уже на проде, без этого браузер может отдать старый `app.js` из кэша. Проверка — `git diff origin/main -- index.html` показывает новую версию.
- [x] 6.5 Полный прогон `python -m pytest` зелёный (с поправкой на известный флаки `test_ai_dialog_memory.py`).

## Workflow follow-up

- Ревью кода Claude Code по этому change.
- Проверка на dev: Browser pane (задача 4.1); `/last` на пробежке из Garmin — с `TELEGRAM_GARMIN_DEV=on` (бот на dev только у администратора), заодно скриншоты для письма в Garmin.
- `/opsx:archive`, затем PR `Dev → main`.
- Владелец: письмо в Garmin (`docs/garmin-mockups/telegram-email.md`); `TELEGRAM_GARMIN_PROD=on` — не раньше чем через 30 дней после отправки.
