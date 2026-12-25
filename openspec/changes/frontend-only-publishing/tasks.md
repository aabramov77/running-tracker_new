# Tasks

Работать от свежей ветки `Dev`. Код приложения (`*.py` в корне, `app.js`,
`index.html`, стили, `privacy*.html`, `terms*.html`) не менять.

## 1. Сборка сайта

- [ ] 1.1 `scripts/build_site.py` по решениям 1 и 2: список, копирование, очистка каталога вывода, ошибка с именем файла при пропаже файла из списка, неразрешённом типе и файле с точкой в `brand/` или `vendor/`. `_site/` — в `.gitignore`. Проверка — `python scripts/build_site.py` создаёт `_site/` из 11 файлов, `git status` его не показывает, повторный запуск убирает лишний файл, положенный в `_site/` вручную.
- [ ] 1.2 Проверка ссылок по решению 3. Проверка — на нынешних страницах ошибок нет; с временным `<script src="new.js">` в копии `index.html` код выхода 1, в сообщении есть `index.html` и `new.js`.
- [ ] 1.3 `tests/test_site_build.py` собирает сайт во временный каталог. Случаи: состав сборки равен точному списку из 11 файлов (в нём `brand/logo-300.png`, все `privacy*` и `terms*`); содержимое совпадает с исходным побайтно; ошибки из 1.1 и 1.2, включая локальный `url(…)` в стиле; внешние адреса, `data:`, `mailto:`, якоря и `?v=N` ошибкой не считаются; лишний файл из прошлой сборки пропадает. Проверка — тесты зелёные и падают, если убрать из списка `landing.css` или добавить `api.py` (локально, не коммитить).

## 2. Публикация прода

- [ ] 2.1 `.github/workflows/deploy-pages.yml` по решению 4. Проверка — тест в `tests/test_site_build.py` по тексту workflow: публикуется `_site`, `deploy` ждёт `test`, условие на `refs/heads/main` стоит у обоих job, права `pages: write` и `id-token: write` есть только у `deploy`.
- [ ] 2.2 `deploy-cloudrun.yml`: `'!scripts/**'` в фильтре путей после `'**.py'`; `.gcloudignore`: `scripts/`. Проверка — в `tests/test_deploy_files.py` тест, что `scripts/` исключён из образа, как `brand/`; остальные тесты файла зелёные, в `git diff` этого workflow только новая строка фильтра.

## 3. Документация

- [ ] 3.1 `README.md` и `DEPLOY.md` по решению 6, включая раздел «Фронтенд» с настройками, проверкой и откатом. Проверка — по `DEPLOY.md` можно выполнить «Migration Plan» без design; в «Как устроено» нет слов «из корня ветки как есть».
- [ ] 3.2 `docs/env-split-and-cd.md`, `docs/ui/README.md`, `docs/ux/README.md`, `.claude/agents/ui-expert.md` и комментарий `serve_mockups` по решению 6. Проверка — `git grep -n "GitHub Pages" docs/ui docs/ux .claude tests/demo` не находит утверждений, что Pages раздаёт документы или макеты; запреты для макетов в `ui-expert.md` не изменены.

## 4. Проверка на dev-стенде

- [ ] 4.1 Полный прогон `python -m pytest` зелёный; `git diff --stat` не показывает файлов приложения.
- [ ] 4.2 Владелец: шаг 2 «Migration Plan». Проверка — на `running-tracker-new-4ih.pages.dev` работают вход, обе версии политики и соглашения, картинка Garmin и QR-код Telegram в профиле, `brand/logo-300.png`; адреса `llm_prompt.py`, `CLAUDE.md`, `docs/ui/README.md` открывают страницу приложения, а не файл.

## Workflow follow-up

- Ревью кода Claude Code по этому change, затем `/openspec-archive-change`.
- **До merge PR** владелец переключает GitHub Pages на источник «GitHub Actions» (шаг 3). Это же — первой строкой в описании PR.
- После merge: `deploy-pages.yml` завершился успешно, встроенный `pages build and deployment` не запускался; на проде `llm_prompt.py`, `api.py`, `CLAUDE.md` и `docs/ui/README.md` отвечают 404, приложение открывается и вход работает.
- Владелец удаляет старые деплои Cloudflare (шаг 5); адрес любого из них больше не открывает исходники.
- Следующий шаг владельца — тариф GitHub и перевод репозитория в приватный.
