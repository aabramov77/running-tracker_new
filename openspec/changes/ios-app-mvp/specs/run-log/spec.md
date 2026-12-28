# run-log — дельта

## MODIFIED Requirements

### Requirement: Поля, которые задаёт сервер
Поля, полученные из FIT (`details_available`, `max_hr`, `avg_cadence`, `total_ascent_m`, `calories`, `indoor`), SHALL выставляться только сервером при приложении FIT и переходить в каждую следующую версию; `max_hr` и `indoor` сервер выставляет также при импорте из Apple Health. Поля источника — `source` (`garmin` у пробежек, созданных из Garmin, `apple_health` — из Apple Health; у остальных отсутствует), `garmin_activity_id`, `health_workout_id` и `possible_duplicate_of` (`id` пробежки, которую новая, возможно, дублирует) — SHALL выставляться только сервером при создании пробежки из Garmin или Apple Health и переходить в каждую следующую версию, в том числе при правке спортсменом. Значения всех этих полей в запросе записи или правки пробежки (`POST /`) MUST игнорироваться.

#### Scenario: Клиент пытается задать калории
- **WHEN** клиент присылает пробежку с `calories: 9999` без FIT
- **THEN** у сохранённой пробежки нет `calories: 9999`

#### Scenario: Клиент выдаёт ручную пробежку за Garmin
- **WHEN** клиент сохраняет пробежку с `source: "garmin"`
- **THEN** у сохранённой пробежки нет `source`

#### Scenario: Правка пробежки из Garmin
- **WHEN** спортсмен меняет заметки у пробежки, пришедшей из Garmin
- **THEN** новая версия сохраняет `source: "garmin"` и идентификатор активности

#### Scenario: Клиент выдаёт ручную пробежку за импорт из Apple Health
- **WHEN** клиент сохраняет через `POST /` пробежку с `source: "apple_health"`
- **THEN** у сохранённой пробежки нет `source`
