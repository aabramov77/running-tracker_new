# #107 — Интеграция с Garmin Connect

- Issue: https://github.com/aabramov77/running-tracker_new/issues/107
- Путь: Garmin Connect Developer Program, Starter — официальный OAuth и
  push-уведомления о новых активностях. Личный API-ключ (вариант B)
  отложен: условия ключа не рассчитаны на приложения для нескольких
  пользователей.
- Заявка и журнал: [`docs/garmin-starter-application.md`](../garmin-starter-application.md)
  — одобрена 2026-12-12
- В портале Garmin зарегистрирован OAuth redirect URL:
  `https://aabramov77.github.io/running-tracker_new/` (только прод;
  dev-стенд `https://running-tracker-new-4ih.pages.dev/` не вписан)
- Связано: #108 (политика конфиденциальности — нужна для заявки)
- OpenSpec change (в архиве с 2026-12-14): [`openspec/changes/archive/2026-12-14-garmin-connect-integration/`](../../openspec/changes/archive/2026-12-14-garmin-connect-integration/); спека —
  [`openspec/specs/garmin-connect/`](../../openspec/specs/garmin-connect/)
  — `proposal.md`, `design.md`, `specs/`, `tasks.md`
- Зависимость: #111 — пользовательское соглашение (Terms of Use); без него
  выпуск для всех пользователей не делаем
- Документы программы Garmin — конфиденциальные, вне репозитория
  (`D:\My Docs\Dev\garmin-docs\`)
- PR: #112 (`Dev → main`, 2026-12-14) — код на проде; #114 (2026-12-15) —
  атрибуция Garmin; закрывающий PR #115 с `Closes #107` — 2026-12-15, до
  включения для всех (решение пользователя): оставшиеся шаги выпуска ведутся
  в этой карточке.
- Ветка: `Dev`
- Статус: issue закрыт 2026-12-15; на проде режим `admin`. Открыть всем
  (`GARMIN_MODE_PROD=all`) — не раньше 2027-01-14, лучше после проверки
  соглашения юристом.

## Выпуск

- [x] Атрибуция по правилам бренда Garmin — change
  `openspec/changes/archive/2026-12-15-garmin-brand-attribution/`
  — выпущено на прод PR #114 (2026-12-15, `runs-api-00045`, режим `admin`)
- [x] Мокапы (`docs/garmin-mockups/`) отправлены в Garmin на
  connect-support@developer.garmin.com 2026-12-15 (п. 6.6 соглашения:
  уведомление не меньше чем за 30 дней) — `all` не раньше 2027-01-14,
  если Garmin не возразит
  Ответ Garmin 2026-12-15 (шаблон): Starter — самообслуживание, ревью
  интеграций не проводится; по п. 6.6, 15.10, 15.11 можно действовать по
  плану, Garmin может запросить информацию позже. Возражений нет.
- [x] #111 — пользовательское соглашение (Terms of Use) на проде (PR #113, 2026-12-15)
- [x] Endpoint Configuration в портале Garmin → прод (`garmin-push-key-prod`),
  проверка домена Garmin пройдена; после этого dev уведомлений не получает
  (2026-12-14: первое уведомление пришло через ~3 мин)
- [x] `GARMIN_MODE_PROD=admin`, деплой `main`, проверка своим аккаунтом:
  подключение, пробежка с часов, отключение (раздел 6
  `docs/dev-stand-checklist.md`, но на проде) — 2026-12-14, ревизия
  `runs-api-00043`: подключение с первой попытки, пробежка с часов дошла;
  отключение на проде не проверялось
- [ ] `GARMIN_MODE_PROD=all` — не раньше 2027-01-14 (30 дней после письма в Garmin)
- [x] PR #115 `Dev → main` с `Closes #107` (2026-12-15, до включения для всех)
