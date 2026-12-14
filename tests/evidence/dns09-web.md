# DNS-09 WEB — локальная поставка 9b3c627

Кандидат: `9b3c62777e252a6b5ceb390ee556b46a5e51173e`, родитель
`22f584f7680132fe5122e508191388ca402cd0ee`, дерево
`a20e3c6b4b467875209bc39f14460adcaba8380e`. Цель — локальная ветка `main`.
Независимый Reviewer: **APPROVED / READY_TO_SHIP** по P1, A1 и S2; материалы —
`plans/dns09-web-fixes-independent/candidate-9b3c627/` (вне Git).

**Вердикт:** локальная `main` содержала ровно проверенный кандидат; оба коммита
(`22f584f`, `9b3c627`) — предки `main` и меняют только `frontend/`. Повторный
`git archive 9b3c627` совпал с проверенным (`974c38c1…ba048`, 4 270 080 байт);
245/245 tracked blob совпали с `git ls-tree -r 9b3c627`; рабочая копия и индекс
`frontend/` совпадают с HEAD, `git diff --check` чист. Push, SSH и production
не выполнялись.

## Что проверено

- **P1** (1920×1080, 1366×768, 390×844): уже играющий слушатель после внешней
  остановки получает «Остановить прослушивание» в hero и footer с совпадающими
  `aria-label`/`title`; клик останавливает, обе кнопки disabled, у `<audio>` нет
  `src`; после resume — «Слушать эфир» без автозапуска.
- **A1 direct**: внешняя остановка без reload сразу согласует шапку, eyebrow,
  героя и нижнюю панель («Эфир остановлен»/«Остановлен»); инструкция оператору
  видна, запуск enabled.
- **A1 reverse**: после реального 15-секундного runtime-опроса с `off` внешний
  resume согласует состояние за 0,53–1,70 с (Browser Use) / <6 с (Playwright);
  поздний устаревший `off` не возвращает «Эфир остановлен».
- **S2**: stale/error → «Автопродление: нет данных»; свежий
  `renewal_unsupported` → «не поддерживается»; `auto_renew=false` без ошибки →
  «выключено».
- Playwright: exit 0, 14 passed (4 авторских + 10 независимых), без
  console/page errors, overflow и reload.
- Полный `tests/e2e/dns_failover_origins.py`: exit 0, 23 PASS, 0 UNEXPECTED
  console errors, 57 снимков.

## Границы

Production не проверялся: реальные DNS, HTTPS/Caddy, Icecast/Liquidsoap,
systemd и VPS не затрагивались. Browser-проверки — mock/SSE; P1 проверял
media-boundary через init-script, реальное сетевое MP3-воспроизведение покрыто
только локальным E2E. Unit-тесты на exact SHA при поставке не перезапускались;
полный Playwright-набор проекта независимо также не перезапускался.
