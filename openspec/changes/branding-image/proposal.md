# Proposal

Связано с #107 (интеграция с Garmin). Отдельного тикета нет — мелкая правка.

## Why

При регистрации приложения в Garmin Connect Developer Program портал просит
«Branding image» — картинку, которую Garmin показывает пользователю, когда тот
подключает свой аккаунт к нашему приложению. Нужен URL уже размещённой
картинки размером не больше 300×300. Своих растровых изображений у приложения
нет: знак приложения существует только как SVG-символ внутри `index.html`.

## What Changes

- Новый файл `brand/logo-300.png` — знак приложения (зелёный скруглённый
  квадрат `#1D9E75` с белой линией пульса, как символ `rt-mark` в
  `index.html`), PNG 300×300 с прозрачными углами.
- Постоянный публичный адрес на проде:
  `https://aabramov77.github.io/running-tracker_new/brand/logo-300.png`;
  на dev-стенде — `https://running-tracker-new-4ih.pages.dev/brand/logo-300.png`.
- Тест: картинка — PNG и не больше 300×300.
- `brand/` исключается из образа Cloud Run, как остальной фронтенд.

Вне этого изменения:
- иконки приложения (favicon, манифест PWA) и `og:image` — отдельная задача,
  если понадобится;
- смена самого знака.

## Capabilities

### New Capabilities
- `brand-assets`: публичные материалы бренда для внешних сервисов — где
  лежат, по каким адресам доступны, каким ограничениям соответствуют.

### Modified Capabilities
<!-- нет -->

## Impact

- Новый статичный файл `brand/logo-300.png` (раздают GitHub Pages и
  Cloudflare Pages).
- `.gcloudignore`, `tests/test_deploy_files.py` — `brand/` не уходит в образ
  бэкенда. Правка `.gcloudignore` запускает передеплой бэкенда стенда — без
  изменений в коде.
- Новый тест `tests/test_brand_assets.py`.
- Внешнее: URL вписывается в портал Garmin после merge в `main`.
