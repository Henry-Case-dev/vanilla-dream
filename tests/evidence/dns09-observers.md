# DNS-09 observer identity (P2) — 2026-12-14

Кандидат: `d4e2fcf1010e082f9e37c9199ab3b3801dbc6015`.

Карточка «Домены и доступность» теперь называет конкретного наблюдателя
(например, «Наблюдатель 1.1.1.1: Ошибка DNS»), а не только номер. Для старых
снимков без поля `server` сохранён прежний нумерованный fallback.

- `dns_probes.addresses()` сохраняет адрес настроенного resolver в `server`;
  сравнение A/AAAA и семантика `online`/`dns_error`/`degraded` не изменены.
- `dns_status` санитизирует `detail.observers[].server`; публичный API не менялся,
  поле присутствует только в admin DTO.
- `api.ts` сохраняет `server`; `DomainsCard` показывает его с текущей тональностью.
- Проверки: backend 782 passed, 1 skipped; frontend build/typecheck, unit 106;
  `tests/origins.spec.ts` 7 passed (1920/1366/390).
- В production не развёрнуто: там остаётся `9b3c627` / 1.5.0. Изменение войдёт
  в следующий релиз.
