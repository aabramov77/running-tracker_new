# Заявка на Garmin Connect Developer Program — Starter (#107)

Текст для формы https://www.garmin.com/en-US/forms/StarterGarminConnectDeveloperAccess/.

Поля формы мы не видели: страница рендерится JavaScript'ом. Список ниже
собран по описанию формы у Sahha (sahha.ai, декабрь 2026) и по текстам
партнёрского портала Garmin. Если в форме есть поле, которого здесь нет, —
подобрать ближайший блок; если поле одно на несколько блоков — объединить.

Почему Starter, а не Personal API: условия личного ключа запрещают передавать
его третьим лицам и использовать в приложениях для нескольких пользователей
(Supplemental Terms при создании ключа; FAQ: *"not intended for commercial
applications serving multiple end users"*).

## Перед отправкой

- [x] Политика конфиденциальности опубликована на проде (#108, PR #109).
- [ ] Посмотреть в админке («Настройки ИИ»), какой LLM-провайдер стоит в
      проде. Если форма просит один сервис — указать только его.
- [ ] Решить про Training API (см. «APIs requested»). По умолчанию не
      запрашиваем: чем меньше API, тем проще одобрение.

## Поля формы

**Organization / Company name**

> Running Tracker (individual developer)

Лимит поля — 100 символов (первую заявку Garmin вернул из-за длины). То, что
юрлица нет и компания Abgus Software только планируется, сказано в
«Describe your business model».

**Business type** — если есть «Individual developer» / «Other», выбрать его;
иначе ближайший к «Health & Fitness app».

**Company website URL**

> https://aabramov77.github.io/running-tracker_new/

**Privacy Policy URL**

> https://aabramov77.github.io/running-tracker_new/privacy-en.html

**Contact name / email**

> Alexander, abgussoft@gmail.com

**Are you developing this integration on behalf of another company or organization?**

> No.

**Describe your business model**

> Running Tracker is a free, non-commercial hobby project developed and operated by a single individual developer; registration of a company (Abgus Software) is planned. It has no paid plans, no advertising, and it does not sell, license or share user data with anyone.
>
> It is a web app for runners: training plans for upcoming races, a run log with detailed activity analysis (laps, pace, heart rate, cadence), training load tracking, and an optional coach mode where an athlete can give a coach of their choice access to their own plans and log.
>
> Access is invite-only: users sign in with Google and the administrator approves each account manually. Today users import their Garmin activities by downloading .FIT/CSV files from Garmin Connect and uploading them by hand. We would like to replace this manual step with an official Garmin Connect integration, so that new runs appear in the athlete's log automatically after they explicitly connect their Garmin account.

**Provide a brief overview of your application, the user experience and how the APIs will be used**

> Running Tracker is a web app for runners preparing for races. An athlete builds a training plan, logs runs and sees each run compared with the planned workout: distance, pace, laps, heart rate and cadence, plus weekly training load. Optionally, the athlete can give a coach of their choice access to their plan and log, and can ask an AI coach for advice based on their own workouts.
>
> User experience: in their profile the athlete clicks "Connect Garmin", signs in to Garmin Connect and approves access (OAuth 2.0). From then on, every new running activity recorded on their Garmin device appears in their run log automatically, without exporting and uploading files by hand. The athlete can disconnect Garmin in the profile at any time; we then stop receiving their data and deregister the user from the Garmin API.
>
> How the APIs will be used: we use the Activity API only. When Garmin notifies our backend about a new activity, we fetch its summary and the .FIT file, keep running activities and create an entry in that user's own log; other activity types are ignored. Data is used only to show the athlete their own training (and to the coach they chose), never for advertising, sale or AI model training. We only read data and do not write anything back to Garmin Connect.

**APIs / data requested**

> Activity API — activity summaries and .FIT files for running activities, to create entries in the user's run log. We do not need Health, Women's Health or Golf data.

Необязательная строка — только если планируем отправлять тренировки плана на
часы:

> Training API — to send planned workouts from the user's training plan to their Garmin device (future feature).

**Expected number of users in the next 12 months**

> 0–100

**Third-party services that will process Garmin data**

> - Google Cloud (Cloud Run and Cloud Storage, EU): hosting and storage of the user's own data. Data is isolated per user and visible only to that user and to a coach the user has explicitly chosen.
> - Optional AI coach: summaries of the user's workouts (distance, pace, heart rate, training plan) are sent to an LLM API — Anthropic, OpenAI or DeepSeek, chosen by the administrator — only to generate training advice for that same user. The data is not used by us to train or fine-tune any AI model. If Garmin's terms require it, we will exclude Garmin-sourced data from the AI feature entirely.
> - No analytics, advertising or data-broker services receive Garmin data.

**Additional comments**

> I'm applying for Starter access rather than asking users to share their Personal API keys, since the Personal API is not meant for multi-user apps.
>
> The app keeps an append-only history of user data. If Garmin requires data removal when a user disconnects, Garmin-sourced data will be removed from all views, and I'm ready to discuss physical deletion if the agreement requires it.

## После отправки

- Записать сюда дату отправки и ответ Garmin.
- Под условия одобрения проектируется #107 (OpenSpec change): push-эндпоинт
  на бэкенде, OAuth и хранение токенов пользователей, пометка тренировок из
  Garmin. Отдельно решить:
  - запрет Garmin на обработку его данных ИИ, если он есть в соглашении;
  - требование физического удаления — это было бы первое явное исключение из
    правила append-only в `CLAUDE.md`.

| Дата | Событие |
|------|---------|
| 2026-12-12 | заявка отправлена |
| 2026-12-12 | Garmin вернул: название компании длиннее 100 символов; подать заново с коротким названием |
| 2026-12-12 | заявка подана повторно, название «Running Tracker (individual developer)» |
