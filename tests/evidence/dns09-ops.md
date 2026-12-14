# DNS-09 — OPS-передача 43c838c

Кандидат контролируемого развёртывания — `43c838c6dff5ac1afc3b47564df9cdcc40987efd`
(дерево `24c6f6e0c4f51ecadf3f5dc1675c964d5d7f98ed`), локальная `main`; родитель —
`0a3d47528890a9fa114cbad141faa212084fd566` (дерево
`cde37d9a3ddf18a2fbd4fbb063bd25d1497777c7`). Независимый Reviewer — APPROVED для
контролируемого развёртывания по материалам `plans/dns09-ops-independent/43c838c/`
(каталог вне Git).

**Вердикт:** локальный кандидат совпадает с одобренным OPS-коммитом и материалами;
push и production не выполнялись. Live-проверки ниже остаются обязательными до
завершения контролируемого развёртывания.

## Проверено

- 11 файлов коммита `0a3d475` присутствуют в `main` и в рабочей копии без
  посторонних изменений: `backend/tests/test_corrective_07_permissions.py`,
  `backend/tests/test_deploy_update.py`, `deploy/caddy/site.sh`,
  `deploy/caddy/vanilla-dream.caddy`, `deploy/install.sh`,
  `deploy/permissions.sh`, `deploy/radio_env.py`,
  `deploy/systemd/vanilla-dream-radio-api.service`, `deploy/update.sh`,
  `docs/DNS.md`, `docs/RUNBOOK.md`. Кандидат правит 3 из них —
  `test_deploy_update.py`, `update.sh`, `docs/DNS.md`; остальные 8 совпадают с
  `0a3d475`. `deploy/dns/timers.sh` создан ранее и получает миграцию прав.
- Diff `0a3d475..43c838c` — 4 файла, побайтно равен сохранённому patch
  (`sha256 d91723cc4ec15136641216e7091c7833efa4ec7bd1814da23e6f09fae8a88b19`);
  `git diff --check` чист.
- `deploy/update.sh`: `restore_dns_timers` вызывается первым в `rollback_release`
  (строка 357) — до остановки API, schema-gate и восстановления конфигурации;
  активация таймеров — после успешных проверок (строки 1012–1013).
- `deploy/dns/timers.sh`: `prepare_registration_status` работает от
  `vdrenew:vdradio`, принимает только обычный файл (symlink/hardlink
  отклоняются), берёт worker-lock без ожидания и выставляет `0640` с gid
  каталога; вызывается из `prepare_dns_timers` (install — строка 101, update —
  строка 660). Worker сохраняет режим при перезаписи (`atomic_write_text`),
  каталог `2750` setgid.
- Повторно прогнаны затронутые наборы — **150 passed, 1 skipped**, включая
  `test_early_rollback_restores_dns_timers` (schema/stop-api/stop-timer) и
  `test_registration_status_access_migration`.
- `bash -n` для deploy-скриптов и `py_compile` для `deploy/radio_env.py` — чисто.
- По материалам: полный backend-набор — 779 passed, 1 skipped; отдельные
  проверки Caddy (HTTPS, MIME JS, byte-identical откат), прав и legacy `0600`,
  повторной установки и CLI — exit 0.

## Осталось live

- Реальный root `install.sh --sha 43c838c...` / `update.sh` на VPS.
- `stat` и чтение `registration.json` от `vdradio` после миграции (`0640`,
  группа vdradio; legacy `0600`).
- Реальные таймеры `vanilla-dream-radio-dns-monitor.timer` и
  `vanilla-dream-radio-dnshe-renew.timer` (enabled/active, `list-timers`).
- Production Caddy/ACME: оба HTTPS-хоста, сертификаты, MIME/байты JS, Adminbot
  health до и после; откат только своего site-файла.
- Эфир: реальный MP3 128 kbps и запуск/возврат станции.

Push, production, чужие изменения и секреты не затрагивались; это свидетельство
локальной сверки кандидата, не production-приёмка.
