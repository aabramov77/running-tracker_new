# Tasks

## 1. Тесты

- [x] 1.1 В `tests/test_project_status.py` — фикстура `autouse=True`: имя и почта автора и коммиттера в `GIT_AUTHOR_*` и `GIT_COMMITTER_*`, `GIT_CONFIG_GLOBAL` указывает на пустое устройство, `GIT_CONFIG_NOSYSTEM=1`. Проверка — файл зелёный при `user.useConfigOnly=true` и пустом `HOME`, где до правки падали 40 тестов; сами проверки в тестах не изменены.

## 2. Итог

- [x] 2.1 Полный прогон `python3 -m pytest` зелёный; `git diff --stat` показывает только `tests/test_project_status.py` и файлы этого change.

## Workflow follow-up

- PR `Dev → main`; после мержа — зелёный Deploy Pages на `main`.
- `/openspec-archive-change`; проверка на dev-стенде не нужна: приложение не меняется.
