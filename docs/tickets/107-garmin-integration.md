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
- OpenSpec change: [`openspec/changes/garmin-connect-integration/`](../../openspec/changes/garmin-connect-integration/)
  — `proposal.md`, `design.md`, `specs/`, `tasks.md`
- Зависимость: #111 — пользовательское соглашение (Terms of Use); без него
  выпуск для всех пользователей не делаем
- Документы программы Garmin — конфиденциальные, вне репозитория
  (`D:\My Docs\Dev\garmin-docs\`)
- PR: —
- Ветка: `Dev`
- Статус: 43 из 48 задач — исправления после ревью (группа 10) сделаны,
  dev-стенд проверен 2026-12-13 и 2026-12-14 в режиме `admin`; группа 11
  (остаточные следы Garmin, решение 14) запланирована. Дальше — выпуск: мокапы в Garmin, адреса уведомлений на прод,
  `GARMIN_MODE_PROD`, архив change и PR `Dev → main` (после #111).
