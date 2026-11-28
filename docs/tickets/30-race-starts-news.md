# #30 — Новостной раздел, часть 1: старты из планов и новости из своих данных

- Issue: https://github.com/aabramov77/running-tracker_new/issues/30
- Ветка: `Dev`
- Коммиты: `feat: #30 …`
- PR: — (`Dev → main`; `Refs #30` — часть 2 остаётся)
- OpenSpec: change `race-starts-news` — `openspec/changes/race-starts-news/`
  (proposal, design, дельты `race-starts`, `news-feed`, `mobile-layout`,
  `user-help`, tasks). Требования — в дельтах, этот файл держит контекст,
  решения и результаты проверки.
- Статус: 2026-11-28 реализовано в `Dev`, проверено тестами и на стенде
  headless Edge; каталог и подборка фактов утверждены пользователем,
  `Dev` запушен. Дальше — проверка на dev-стенде.

**Отличия от плана:**
- Отсчёт до старта — одна новость с настоящим числом дней, а не отдельная
  новость на каждую отметку; отметки 60/30/14/7/3/1 задают её дату в ленте
  (дельта `news-feed` поправлена при реализации).
- Ключ старта — `[0-9a-z-]` (дата и id каталога или хэш названия), а не
  `[0-9a-f-]` из задачи 5.5.
- Фактов 18 вместо 30–40: взяты только те, что удалось сверить с текстом
  источника (см. «Сезонные факты»).
- В каталог не вошли Казанский и Берлинский марафоны — сайты не проверены.
- Добавлено по ходу: серия в каталоге (SuperHalfs, 12 полумарафонов) —
  ссылка «Новости серии» рядом с сайтом старта; требование «Серия стартов»
  в дельте `race-starts`, задача 2.3.

## Контекст

Issue: новостной раздел для спортсмена. В первую очередь — новости о
стартах, на которые он зарегистрирован, затем интересные факты о
тренировках в разные сезоны. Только официальные и проверенные источники.

Что есть сейчас:
- **Будущие старты** известны приложению только из планов: карточка гонки
  (название, дата, цель) и дни «СТАРТ …» в неделях. В том числе
  промежуточные старты внутри подготовки — в плане пользователя из Excel
  это «СТАРТ 10 КМ» и «Зелёный марафон · цель 46:00».
- **Вкладка «Старты»** — только результаты прошедших забегов.
- **Внешние данные** уже подключались — погода Open-Meteo (#72).
- **ИИ:** провайдер на проде — DeepSeek, веб-поиска у него нет. OpenAI
  поиск умеет. Anthropic в интерфейсе не предлагается (#38).

## Решения

| Вопрос | Решение | Когда |
|---|---|---|
| Откуда старты | Из планов автоматически: главный — из карточки, промежуточные — из дней «Старт» | 2026-11-28, пользователь |
| Промежуточные старты | Тоже старты, с новостями и погодой | 2026-11-28, пользователь |
| #96 до новостей | Да; сделано, PR #99 | 2026-11-28, пользователь |
| Сайт старта | Найти за пользователя, сохранить после подтверждения | 2026-11-28, пользователь |
| Чем искать сайт | Каталог, затем веб-поиск провайдера ИИ (OpenAI), затем «Найти в Яндексе» и ссылка | 2026-11-28, пользователь; на проде DeepSeek — работают каталог и Яндекс |
| Новости организаторов | Часть 2, отдельно | 2026-11-28 |
| Где хранить каталог и факты | Файлы в репозитории, правка через PR | design.md, 2 и 6 |
| Подтверждения сайта | Версии записей, только добавление | design.md, 3 |

## Изменения

Порядок работ — в `tasks.md`. Коротко:

1. `starts.py`: старты из планов, склейка, дистанция.
2. Каталог стартов `race_catalog.json` — состав утверждает пользователь.
3. Сайт старта: версии подтверждений, поиск OpenAI с кэшем и лимитом,
   маршруты `/starts…`.
4. Лента: отсчёт, подводка, прогноз на день старта, чек-лист, «внесите
   результат»; сезонные факты `seasonal_facts.json` — подборку утверждает
   пользователь; `GET /news`.
5. Интерфейс: «Впереди» во вкладке «Старты», вкладка «Новости», карточка
   на «Сегодня».
6. Справка и README.

## Верификация

- `pytest` целиком; сверка `is_start_day` с `workoutKind` в Node; маршруты
  на `FakeBucket`; поиск OpenAI с подменённым ответом.
- Стенд headless Edge: сценарии всех дельт спек.
- Dev-стенд: свои планы, «Впереди», каталог, ссылка вручную, лента.

### Каталог стартов

**Утверждено пользователем 2026-11-28** (18 стартов, вместе с серией SuperHalfs).

`race_catalog.json`, проверено 2026-11-28: каждый сайт открыт, это страница
именно этого старта. Совпадение — вариант названия целиком и месяц из
«Месяцы».

| id | Варианты названия | Город | Месяцы | Сайт |
|---|---|---|---|---|
| moscow-marathon | Московский марафон, Moscow Marathon | Москва | 9 | https://moscowmarathon.runc.run/ |
| moscow-half | Московский полумарафон, Moscow Half Marathon, Moscow Half | Москва | 4, 5 | https://moscowhalf.runc.run/ |
| white-nights | Белые ночи, White Nights | Санкт-Петербург | 6, 7 | https://wnmarathon.runc.run/ |
| spb-half | Северная столица, СПБ полумарафон | Санкт-Петербург | 8 | https://spbhalf.runc.run/ |
| green-marathon | Зелёный марафон, Green Marathon | — (много городов) | 5, 6 | https://greenmarathon.sberbank.ru/ |
| valencia-half | Полумарафон Валенсия, Валенсийский полумарафон, Полумарафон в Валенсии, Valencia Half Marathon, Medio Maratón Valencia | Валенсия | 10 | https://www.valenciaciudaddelrunning.com/en/half/ |
| valencia-marathon | Марафон Валенсия, Валенсийский марафон, Valencia Marathon, Maratón Valencia | Валенсия | 12 | https://www.valenciaciudaddelrunning.com/en/marathon/ |
| lisbon-half | Лиссабонский полумарафон, Полумарафон Лиссабон, …, Lisbon Half Marathon | Лиссабон | 3 | https://maratonaclubedeportugal.com/en/corrida-marco/edp-lisbon-half-marathon/ |
| prague-half | Пражский полумарафон, Полумарафон Прага, …, Prague Half Marathon | Прага | 3, 4 | https://www.runczech.com/en/events/generali-prague-half-marathon-2027-2 |
| berlin-half | Берлинский полумарафон, …, Berlin Half Marathon, Berliner Halbmarathon | Берлин | 3, 4 | https://www.generali-berliner-halbmarathon.de/en/ |
| copenhagen-half | Копенгагенский полумарафон, …, Copenhagen Half Marathon, CPH Half | Копенгаген | 9 | https://cphhalf.dk/en/ |
| cardiff-half | Кардиффский полумарафон, …, Cardiff Half Marathon | Кардифф | 10 | https://www.cardiffhalfmarathon.co.uk/ |
| naples-half | Неаполитанский полумарафон, …, Napoli City Half Marathon | Неаполь | 2 | https://www.napolirunning.com/cnchm/?lang=en |
| warsaw-half | Варшавский полумарафон, …, Warsaw Half Marathon, Półmaraton Warszawski | Варшава | 3 | https://polmaratonwarszawski.com/en/ |
| belgrade-half | Белградский полумарафон, …, Belgrade Half Marathon | Белград | 4 | https://bgdmarathon.org/superhalfs-europa/?lang=en |
| vienna-half | Венский полумарафон, …, Vienna Half Marathon | Вена | 4 | https://www.vienna-marathon.com/?go=halfmarathon&lang=en |
| riga-half | Рижский полумарафон, …, Rimi Riga Half Marathon | Рига | 5 | https://rimirigamarathon.com/en/riga-half/ |
| stockholm-half | Стокгольмский полумарафон, …, Stockholm Half Marathon | Стокгольм | 8, 9 | https://stockholmhalfmarathon.se/ |

**Серия SuperHalfs** (по просьбе пользователя, 2026-11-28): 12 полумарафонов —
Originals (Лиссабон, Прага, Берлин, Копенгаген, Кардифф, Валенсия) и Europa
(Неаполь, Варшава, Белград, Вена, Рига, Стокгольм), список — с
https://www.superhalfs.com/en/. У каждой записи поле `series` — «Новости
серии SuperHalfs», https://www.superhalfs.com/en/articles/news/; в «Впереди»
это вторая ссылка под сайтом старта. Сайты забегов взяты из ссылок на
superhalfs.com и открыты: на каждом — страница этого полумарафона с датой
2027 года. Месяцы с запасом там, где забег переходит из месяца в месяц
(Прага и Берлин — конец марта или начало апреля, Стокгольм в 2027 году —
август вместо сентября). У Праги адрес — страница забега 2027 года: общей
страницы полумарафона у RunCzech нет, после 2027 года адрес нужно обновить.

Не вошли: Казанский марафон (kazanmarathon.org отвечает 403 — не проверить),
Берлинский марафон (сайт переехал на generali-berlin-marathon.com, новый
адрес не проверен). У «Зелёного марафона» на 2026-11-28 страница-заглушка
«До встречи в 2027» — адрес официальный, город не задан: забег идёт в
нескольких городах, прогноз берётся по городу из профиля.

### Сезонные факты

**Утверждено пользователем 2026-11-28.**

`seasonal_facts.json`: 18 фактов и чек-лист недели старта из 7 пунктов.
Каждый факт сверен с текстом источника; переводы единиц: −19 °F ≈ −28 °C,
0 °F ≈ −18 °C, 15 миль/ч ≈ 7 м/с.

| Источник | Что взято | Факты |
|---|---|---|
| NWS Wind Chill Chart (weather.gov) | обморожение только при минусе; гипотермия — и без обморожения; −19 °F — 30 минут; пример 0 °F и 15 миль/ч | frostbite-needs-frost, frostbite-30-min, wind-chill |
| NATA, Environmental Cold Injuries (PMC2582557) | слои одежды; сильная дрожь — лёгкая гипотермия; пить, даже если не хочется | hypothermia-shivering, cold-layers, cold-hydration |
| ПДД РФ п. 4.1 (КонсультантПлюс) | световозвращающие элементы: в городе рекомендуются, вне населённых пунктов обязательны | reflective-dark, reflective-season |
| ACSM, Exertional Heat Illness, 2007 (аннотация, PubMed 17473783) | > 40 °C с нарушением работы органов; быстрое охлаждение; факторы риска; прохладная погода; судороги | heatstroke-signs, heat-risk-factors, heatstroke-cool-weather, cramps |
| ACSM, Exercise and Fluid Replacement, 2007 (аннотация, PubMed 17277604) | не больше 2 % массы; взвешивание; пить за несколько часов; электролиты и углеводы | dehydration-2-percent, sweat-rate, prehydration, sports-drinks |
| ВОЗ, Ultraviolet radiation | защита от солнца при УФ-индексе 3 и выше | uv-index |
| Bosquet et al., 2007, метаанализ (PubMed 17762369) | 2 недели, объём −41–60 %, интенсивность и частота прежние | taper |

Аннотации PubMed прочитаны через NCBI E-utilities: сама страница PubMed
автоматическому чтению не отдаётся. Не вошли — источник не удалось проверить:
ACSM «Exercising in cold weather» (403), ATS о бронхоспазме нагрузки (PDF не
читается), ВОЗ о физической активности (на странице нет «150–300 минут» и
«2 дня силовых»), углеводная загрузка 10–12 г/кг (в аннотации совместной
позиции 2016 цифр нет). Поэтому фактов 18, а не 30–40 по плану. Пункты
чек-листа — общие советы, без источника, как и задумано требованием.

### Сценарии

Стенд — headless Edge, данные — настоящими `build_user_starts` /
`build_user_news` на `FakeBucket` (сегодня 28.11.2026: главный «Московский
полумарафон» 25.04.2027 из каталога, промежуточный «СТАРТ Зелёный марафон
10 км» через 5 дней, «Забег в парке» через 40 дней, «Осенний полумарафон»
3 дня назад). Остальное — `pytest`.

| Сценарий | Проверка |
|---|---|
| race-starts · Главный старт плана | `test_main_start_comes_from_the_plan_card` |
| · Промежуточный старт | `test_intermediate_start_comes_from_a_start_day`; стенд: «Зелёный марафон · 10 км · промежуточный» |
| · Недатированный план | `test_undated_plan_gives_no_intermediate_starts` |
| · Архивный план | `test_archived_plan_gives_no_starts` |
| · Свой план и план тренера к одному старту | `test_own_and_coach_plan_for_the_same_race_merge` |
| · День гонки в неделях плана | `test_race_day_in_the_weeks_does_not_duplicate_the_main_start` |
| · Дистанция из названия / Дистанции нет | `test_distance_from_the_name`; стенд: «Забег в парке» без км |
| · Ближайший старт сверху | `test_starts_are_sorted_by_date_and_keys_are_path_safe`; стенд: будущие по дате, прошедший с «Внести результат» — первым |
| · Результат полумарафона | стенд `starts`: форма — «Осенний полумарафон», 2026-11-25, «HM», фокус на времени |
| · Результат уже есть | `test_past_start_offers_the_result_until_one_is_saved` |
| · Старт из каталога | `test_catalog_match_needs_the_whole_name_and_the_month`, `test_real_catalog_matches`; стенд: «moscowhalf.runc.run из каталога» |
| · Старт серии SuperHalfs | `test_series_start_carries_the_series_news_link`; стенд: «Пражский полумарафон» — «runczech.com из каталога» и «Новости серии SuperHalfs» |
| · Провайдер без поиска | `test_search_is_not_called_without_a_searching_provider`; стенд: «Найти сайт» нет, есть «Найти в Яндексе» и поле |
| · Повторное открытие | `test_search_uses_one_attempt_and_is_cached` |
| · Вставленная ссылка | `test_manual_site_is_saved_and_suggested_for_the_catalog`; стенд: «park-run.example.org указан вручную» |
| · Отказ от кандидата | `test_rejected_domains_are_not_offered_again`; стенд `startsearch`: «Нет» убирает кандидата |
| · Замена сайта | `test_confirm_replace_and_clear_are_versions` |
| · Новый старт для каталога | `test_catalog_suggestion_is_a_separate_object` |
| news-feed · Пользователь без планов | `test_news_route_without_plans_gives_only_season_and_writes_nothing` |
| · Между отметками / Старт ещё далеко | `test_countdown_shows_the_real_number_of_days_dated_by_the_last_mark`, `test_no_countdown_far_away_or_after_the_start` |
| · Первая неделя подводки | `test_taper_news_in_a_taper_week` |
| · Старт через пять дней | `test_forecast_uses_the_catalog_city_before_the_profile`, `test_race_day_forecast_for_a_start_within_the_window` |
| · Неделя старта | `test_checklist_in_the_race_week_only`; стенд: чек-лист из 7 пунктов |
| · Результат не записан | `test_result_news_only_without_a_result`; стенд: «Внесите результат: «Осенний полумарафон»» с кнопкой формы |
| · Первый мороз / Город не указан | `test_first_frost_brings_the_frost_fact_first`, `test_without_a_city_facts_follow_the_month_only` |
| · Переход к старту | стенд `news` на 1280 и 500 px: «К старту» → вкладка «Старты», карточка подсвечена |
| mobile-layout · Открыть старты на телефоне | стенд `phonenews`: в «Ещё» «🏅 Старты» и «📰 Новости» |
| · Справка на телефоне | без изменений, `test_help_tab_is_wired` |
| · День с тренировкой | без изменений, стенд `todayview` |
| · Новость на «Сегодня» | стенд `todaycountdown` на 500 px: «До старта 5 дней» над последними пробежками, «К старту» → карточка «Зелёный марафон»; заголовок «До старта 3 дня» — `test_countdown_titles` |
| user-help · Старты в справке | `test_help_explains_starts_sites_and_facts` |
| user-help · остальные | без изменений |

Горизонтальной прокрутки на 500 px нет ни на «Новостях», ни на «Стартах».
