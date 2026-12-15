# Final independent rendered verification (2.1.2)

Скопировано без изменений из независимого non-authoring прогона
`/scratch/vdr-u14-render/tests/evidence/usability-14-render-final4/`
(исполнитель DeepSeek V4.1 Flash / `deepseek-flash`) для code candidate
`c470679` / evidence commit `ecc1140`.

- Вердикт и сценарии: [`verification-summary.md`](verification-summary.md)
- Структурированное evidence: [`rendered-evidence.json`](rendered-evidence.json)
- Свежие скриншоты: `shots/` (57 PNG)
- Логи и JSON сценариев: `logs/` (13 файлов, включая `playwright-full.log`,
  `typecheck-unit-build.log`, `browser-use-observations.json`, `results-*.json`,
  `verify-*.log`)

Стенд: локальный mock на `127.0.0.1:4199` + временные live/origin harness
(остановлены); production/VPS/Adminbot не затрагивались. Реальные production
домены, systemd/Liquidsoap/Icecast и live global recovery проверяются после
deploy. Секреты не публиковались; evidence содержит mock-данные и
диагностические ID.
