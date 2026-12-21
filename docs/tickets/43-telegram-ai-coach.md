# #43 — ИИ-тренер в Telegram

- Issue: https://github.com/aabramov77/running-tracker_new/issues/43
- OpenSpec change (в архиве с 2026-12-20): [`openspec/changes/archive/2026-12-20-telegram-ai-coach/`](../../openspec/changes/archive/2026-12-20-telegram-ai-coach/);
  спека бота — [`openspec/specs/telegram-bot/`](../../openspec/specs/telegram-bot/).
  В change — `proposal.md`, `design.md`, `specs/` (`telegram-bot`, `user-access`,
  `ai-coach-dialog`, `privacy-policy`, `user-help`), `tasks.md`
- PR: #118 (`Dev → main`, смержен 2026-12-20)
- Ветка: `Dev`
- Связано: #107 (Garmin — данные Garmin в боте за флагом `TELEGRAM_GARMIN`),
  #108 (политика конфиденциальности — новая редакция в этом change)
- Решения владельца (2026-12-18): у бота свой разбор «Telegram · дата»
  (`/new` — следующий); в боте только вопросы, предложения правок
  показываются, применяются на сайте; данные Garmin — за флагом, по
  умолчанию выключен; политика обновляется в этом же change.
- Garmin: до включения `TELEGRAM_GARMIN` — уведомление Garmin за 30 дней
  (п. 6.6 соглашения программы) с макетами; отправляет владелец. Текст —
  [`docs/garmin-mockups/telegram-email.md`](../garmin-mockups/telegram-email.md);
  до отправки — подпись Garmin в `/last` и скриншоты с dev.
- Доработка после закрытия: change (в архиве с 2026-12-21)
  [`garmin-attribution-coach-runs`](../../openspec/changes/archive/2026-12-21-garmin-attribution-coach-runs/)
  — подпись «Garmin [модель]» в `/last`, на плашке пробежки и в названии
  разбора. Код `d37fea3`, исправления по ревью `29348e5`; 12/12 задач;
  проверено владельцем на dev 2026-12-21 (`runs-api-dev-00065`,
  `TELEGRAM_GARMIN=on`). Дальше — PR `Dev → main`, затем письмо в Garmin.
- Статус: change подготовлен и согласован владельцем 2026-12-18 (в том числе
  жирный и списки в ответах бота, `/unlink` без подтверждения, QR-код
  библиотекой из репозитория). Реализация 2026-12-18: группы 1–9 (23 задачи)
  сделаны агентом-разработчиком. Ревью кода 2026-12-18: 8 замечаний, план
  уточнён (решения 4, 6, 10, 11, 14 в `design.md`, поле `garmin` в
  `GET /telegram`), исправления — группа 10 `tasks.md`, ждут
  агента-разработчика; затем повторное ревью. Исправления группы 10 сделаны
  агентом-разработчиком 2026-12-18 (8/8, полный прогон 2256 passed).
  Повторное ревью 2026-12-18 (коммит `43757d8`): замечаний, блокирующих
  выпуск, нет. На dev 2026-12-20 (`runs-api-dev-00064`, режим `admin`, бот
  `dev_runningtracker_bot`): вебхук и команды меню зарегистрированы, привязка
  и ответы бота работают; владелец подтвердил проверку стенда. Все задачи
  выполнены (32/32), change в архиве с 2026-12-20. PR #118 смержен
  2026-12-20, тикет закрыт; прод — `runs-api-00048`, бот там выключен.
- Выпуск на проде (владелец, по [`DEPLOY.md`](../../DEPLOY.md), раздел
  «Telegram»): отдельный бот, секреты `telegram-bot-token-prod` и
  `telegram-webhook-secret-prod`, очередь `telegram-prod`, переменные
  `TELEGRAM_BOT_PROD`, `APP_URL_PROD`, `TELEGRAM_MODE_PROD=admin`, деплой,
  затем вебхук и команды. Без `TELEGRAM_MODE_PROD` бота на проде нет.
