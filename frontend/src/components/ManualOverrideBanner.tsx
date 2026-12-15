import { useState } from 'react';
import { Hand } from 'lucide-react';
import { Button } from './ui';
import { useStationLifecycle } from '../lib/station-lifecycle';
import { effectiveSourceName } from '../lib/format';

/**
 * Показывается только при реальном override из station/state.
 * Исчезает сразу после «Завершить переключение», не дожидаясь SSE.
 */
export function ManualOverrideBanner({ compact = false }: { compact?: boolean }) {
  const lifecycle = useStationLifecycle();
  const [hiddenKey, setHiddenKey] = useState<string | null>(null);
  const state = lifecycle.state;
  const busy = lifecycle.commandBusy('clear-override');
  const override = state?.override ?? null;

  if (!override || !override.active) return null;

  const key = `${override.id || override.kind}:${override.playlistId ?? ''}:${override.createdAt ?? override.expiresAt ?? '1'}`;
  if (hiddenKey === key) return null;

  const name = override.playlistName ?? (state?.effectiveSource?.kind === 'override'
    ? effectiveSourceName(state.effectiveSource)
    : null);
  const backLabel =
    state?.mode === 'auto' ? 'Вернуться к расписанию' : 'Вернуться к плейлисту';

  const clear = async () => {
    const ok = await lifecycle.clearOverride();
    if (ok) setHiddenKey(key);
  };

  return (
    <div className={`banner banner--accent ${compact ? 'banner--compact' : ''}`.trim()} role="status">
      <Hand size={16} aria-hidden="true" />
      <div className="banner__body">
        <strong>Временное переключение{name ? `: ${name}` : ''}</strong>
        <p>
          {state?.mode === 'auto'
            ? 'Сейчас играет временный источник вместо расписания.'
            : 'Сейчас играет временный источник вместо выбранного плейлиста.'}
        </p>
      </div>
      <Button variant="secondary" size="sm" onClick={() => void clear()} loading={busy}>
        {backLabel}
      </Button>
    </div>
  );
}
