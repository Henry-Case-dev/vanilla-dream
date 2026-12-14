# Независимая Browser Use проверка VD-RADIO-CORRECTIVE-10

Кандидат: `a004d0fe3ce08889e39a93f4cc2a2272ba7ead68` (main, tracked clean).
Среда: локальный стенд только `127.0.0.1:4211` (статика `frontend/dist`,
mock API `127.0.0.1:4210` + сценарный прокси только для `/api/admin/settings/origins*`
и `/api/admin/settings` PUT). Production/VPS не открывались. Headless Chromium
через MCP Browser Use.

## Проверено

- `/admin/settings` на 1920×1080, 1366×768, 390×844:
  - три секции «Адреса станции», «DNS-провайдеры», «Регистрация домена»,
    «Технические подробности» свёрнуты по умолчанию (`open=false`);
  - внутри details подпись «HTTPS проверяется с сервера станции.», A/AAAA,
    наблюдатели, HTTPS, сертификат, Hidden Primary, SOA serial, делегирование;
  - блок регистрации/автопродления не дублируется в details;
  - горизонтального overflow нет (`scrollWidth <= innerWidth`), ошибок
    console/page нет.
- «Сделать основным»:
  - скрыта для непроверенного (`checked_at=null`), stale (`checked_at` 90 мин)
    и ошибочного (`https_error`, `page_status=503`) адреса;
  - появляется только после проверенного online-состояния;
  - ConfirmDialog: «Адрес reserve.example станет основным. radio.example
    останется резервным. Эфир не изменится.», «Отмена» не отправляет PUT,
    подтверждение отправляет `public_base_url=https://reserve.example`,
    карточка и toast обновляются, порядок primary/reserve меняется.
- Page-level HTTPS error: для reserve.example с `http_status=200`,
  `page_status=503`, `certificate_status=valid` показано
  «HTTPS: Ошибка страницы (503)» (`data-tone=danger`), «Ответы HTTPS: API 200,
  страница 503», сертификат предупреждением; зелёного «HTTPS: 200» для этого
  адреса нет.
- Автопродление: «Автопродление включено», «Не настроено», «Требует внимания»
  (включая `never_expires=true` + ошибку credentials и `charge_unconfirmed`),
  «Нет свежих данных» (включая `never_expires=true` и stale-наблюдение),
  «Продление не требуется» (`never_expires=true`, `state=not_required`),
  «Не проверено» (домен/срок без данных), `state=manual`, закрытое окно
  продления (`window`) без ошибки. При `never_expires=true` stale/attention не
  подменяются на «Продление не требуется».
- Фоновое обновление (реальный 30-секундный интервал, без ручного нажатия):
  данные карточки изменились на «Требует внимания», открытый details остался
  открыт, focus и введённый текст в поле «Название станции» сохранены,
  `scrollTop` контейнера `.main` (500) сохранён.
- Публичный `/` на 1920/1366/390: нет DNS-технических сведений («Домены и
  доступность», «DNS-провайдеры», «HTTPS», «SOA serial», «Hidden Primary»,
  «Наблюдатель», «Сертификат» и т.п.), есть «Прямые ссылки…» с `radio.mp3`,
  `radio.m3u`, `radio.pls` и раскрываемыми резервными ссылками, есть «Недавно в
  эфире» с записями истории; overflow и ошибок console/page нет.
- Ошибки console/page: 0 в итоговых сценариях (включая 30с фоновое обновление).

## Снимки (16 файлов, этот каталог)

- `admin-settings-collapsed-1920.png`
- `admin-settings-collapsed-1366.png`
- `admin-settings-collapsed-390.png`
- `admin-details-open-1366.png`
- `admin-https-page-error-1366.png`
- `admin-https-page-error-390.png`
- `admin-primary-confirm-1366.png`
- `admin-primary-confirm-390.png`
- `admin-autorenew-attention-1366.png`
- `admin-autorenew-stale-390.png`
- `admin-autorenew-not-required-390.png`
- `admin-background-refresh-1366.png`
- `public-1920.png`
- `public-1366.png`
- `public-links-history-1366.png`
- `public-390.png`

## Ограничения

- Использованы синтетические данные локального mock-стенда (radio.example /
  reserve.example), не production-данные и не production-домены.
- Первичный прогон полного Playwright дал 5 fail/18 did not run (рядом в
  контейнере работали другие Playwright-процессы, общий порт 4199); все 5
  упавших тестов прошли изолированно, полный повтор — 100/100
  (см. `verification-summary.md`). Причина первого сбоя не доказана.

## Delta-проверка кандидата 498247a

Кандидат: `498247ae14df9cbb1c2c984102be521ebde3f891` (main, HEAD).
Тот же локальный mock-стенд `127.0.0.1:4211`, headless Chromium через MCP
Browser Use; production не использовался.

- `no_data` с реальным DTO `error='Нет свежих данных DNSHE.'`,
  `error_code='unavailable'`, `checked_at=null`: показывает «Нет свежих
  данных» нейтрально, **без** `role=alert` и без «Требует внимания»; «Срок:
  Не проверено», «Последняя успешная проверка: Нет данных»; 1920/1366/390,
  overflow/console/page errors — 0.
- Регрессия состояний автопродления: attention при `neverExpires` по-прежнему
  «Требует внимания» с alert; stale при `neverExpires` — «Нет свежих данных»
  с примечанием; `not_required` — «Продление не требуется».
- Сертификат: при `certificate_status=null` и `unknown` (а также `expired`/
  `invalid`) кнопка «Сделать основным» скрыта, хотя адрес «Доступен»;
  `expiring` и `valid` допускают кнопку. Для `valid` reserve открывается
  ConfirmDialog с «…станет основным. radio.example останется резервным. Эфир
  не изменится.», «Отмена» не отправляет PUT, подтверждение отправляет
  `public_base_url=https://reserve.example`, меняет primary/reserve и toast.
- Page-level HTTPS error: `HTTPS: Ошибка страницы (503)` (`danger`), «Ответы
  HTTPS: API 200, страница 503», сертификат `warning`, зелёного «HTTPS: 200»
  для этого адреса нет.
- Секции/details: без дубля регистрации, подпись «HTTPS проверяется с сервера
  станции.», открытие details сохраняется.
- Фоновое 30-секундное обновление: open details, focus/текст поля «Название
  станции» и `main.main.scrollTop=500` сохранены, карточка обновилась до
  «Требует внимания», console/page errors — 0.
- Публичный `/` на 1366: без DNS-технических сведений, «Недавно в эфире» и
  прямые ссылки MP3/M3U/PLS присутствуют, overflow/errors — 0.

### Новые снимки 498247a (10 файлов)

- `admin-nodata-no-alert-1920.png`
- `admin-nodata-no-alert-1366.png`
- `admin-nodata-no-alert-390.png`
- `admin-cert-null-no-promote-1366.png`
- `admin-cert-unknown-no-promote-390.png`
- `admin-cert-valid-confirm-1366.png`
- `admin-cert-valid-confirm-390.png`
- `admin-https-page-error-498247a-1366.png`
- `admin-refresh-preserved-498247a-1366.png`
- `public-498247a-1366.png`
