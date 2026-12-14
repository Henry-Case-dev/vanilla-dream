# DNS-09 web fixes: P1, A1, S2

Кандидат: `22f584f7680132fe5122e508191388ca402cd0ee`
Родитель: `261f19542f6c5aea8e7969da7fce4b1ddf827ffa`
Исходное ревью: `9fd8c29292f5685709ca8f4bac695fe485c710f1`

## Изменения

- P1: при `station_off` и активном намерении слушателя кнопка hero и footer
  называется «Остановить прослушивание», `aria-label`/`title` совпадают, клик
  выполняет локальный stop. `LISTENER_DETAILS.off` больше не обещает кнопку
  «Слушать эфир»; для прослушивания без управления показывается нейтральный
  текст о приостановленном вещании.
- A1: Overview выводит остановку из свежего `now`/SSE (`desired=stopped` или
  `status=off`) сразу, не дожидаясь 15-секундного опроса runtime. Шапка, герой
  и нижняя панель согласованы, в герое видна инструкция оператору; техническая
  тишина/восстановление по-прежнему берутся из runtime.
- S2: ошибка `renewal_unsupported` показывается как текущий факт только при
  свежей отметке проверки. При устаревших данных или ошибке загрузки карточка
  показывает «Автопродление: нет данных».

## Проверки

- `npm run build`: 0.
- `npm run test:unit`: 9 файлов, 106 тестов, все passed.
- Focused Playwright `tests/dns09-web-fixes.spec.ts`: 3 passed.
  Снимки 1920×1080, 1366×768, 390×844:
  `p1-listening-stopped-*.png`, `a1-admin-external-stop-*.png`,
  `s2-autorenew-stale-*.png`.
- Полный Playwright: 94 passed после исключения двух независимых падений,
  воспроизводимых на неизменённом `9fd8c29`:
  `core03.spec.ts` «pending playlist setting…» и `replenish.spec.ts`
  «pending engine sync…». Логи старого кода:
  `old-code-core03.log`, `old-code-replenish.log`.
- Регрессионные проверки на старом коде:
  `old-code-failure.log` — 3 focused tests failed по существу
  (P1: «Эфир остановлен» вместо stop; A1: шапка «В эфире» через 6 с;
  S2: «Автопродление не поддерживается» при stale данных);
  `old-code-unit-failure.log` — unit copy test failed.
- Playwright полный прогон с обоими baseline-падениями:
  `playwright-full.log`; финальный чистый прогон:
  `playwright-full-clean.log`.

## Процессы и уборка

- Завершённых/зависших `mock-server`, `playwright` и `vite` после проверок нет.
- Удалены временные `frontend/C:/` (снимки старых прогонов), `frontend/test-results`
  и старый checkout `/tmp/opencode/old9fd-*`.
- Сохранены только снимки и журналы в `plans/dns09-web-fixes/`; production не
  затрагивался.
