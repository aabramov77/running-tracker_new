# #43 — ИИ-тренер в Telegram

- Issue: https://github.com/aabramov77/running-tracker_new/issues/43
- OpenSpec change: [`openspec/changes/telegram-ai-coach/`](../../openspec/changes/telegram-ai-coach/)
  — `proposal.md`, `design.md`, `specs/` (`telegram-bot`, `user-access`,
  `ai-coach-dialog`, `privacy-policy`, `user-help`), `tasks.md`
- PR: —
- Ветка: `Dev`
- Связано: #107 (Garmin — данные Garmin в боте за флагом `TELEGRAM_GARMIN`),
  #108 (политика конфиденциальности — новая редакция в этом change)
- Решения владельца (2026-12-18): у бота свой разбор «Telegram · дата»
  (`/new` — следующий); в боте только вопросы, предложения правок
  показываются, применяются на сайте; данные Garmin — за флагом, по
  умолчанию выключен; политика обновляется в этом же change.
- Garmin: до включения `TELEGRAM_GARMIN` — уведомление Garmin за 30 дней
  (п. 6.6 соглашения программы) с макетами; отправляет владелец.
- Статус: change подготовлен и согласован владельцем 2026-12-18 (в том числе
  жирный и списки в ответах бота, `/unlink` без подтверждения, QR-код
  библиотекой из репозитория). Готов к реализации агентом-разработчиком по
  `tasks.md`, 0/23 задач.
