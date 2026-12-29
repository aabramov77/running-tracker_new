# #136 — Публиковать на сайтах только фронтенд, без исходников

- Issue: https://github.com/aabramov77/running-tracker_new/issues/136
- OpenSpec change: [`openspec/changes/archive/2026-12-28-frontend-only-publishing/`](../../openspec/changes/archive/2026-12-28-frontend-only-publishing/)
  — `proposal.md`, `design.md`, `specs/`, `tasks.md`
- PR: #138 (`Dev → main`, смержен 2026-12-28)
- Ветка: `Dev`
- Действия владельца: сборка Cloudflare Pages и источник GitHub Pages «GitHub Actions»
  настроены 2026-12-28, старые деплои Cloudflare с исходниками удалены. Репозиторий пока
  публичный: сначала GitHub Pro, потом приватный
- Статус: реализовано (9/9 задач, код `d147e34`), ревью принято 2026-12-25, проверено
  владельцем на dev-стенде, change в архиве, требования в `openspec/specs/site-publishing`
  и `openspec/specs/ui-design`. PR #138 смержен, issue закрыт, прод отдаёт только
  фронтенд с 2026-12-28.
