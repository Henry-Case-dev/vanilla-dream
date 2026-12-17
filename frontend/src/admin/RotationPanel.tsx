import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, ArrowDown, ArrowUp, Eye, Plus, RefreshCw, RotateCw, Trash2 } from 'lucide-react';
import { Button, Chip, IconButton, Panel, SelectField, Switch } from '../components/ui';
import { SearchableSelect } from '../components/SearchableSelect';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { useToast } from '../components/Toasts';
import { applyErrorText } from '../components/ApplyOutcomeNotice';
import { useResource } from '../lib/hooks';
import { api, errorMessage } from '../lib/api';
import {
  isFailedSync,
  isPendingSync,
  isStaleStateError,
} from '../lib/apply-result';
import { rotationModeLabel } from '../lib/format';
import { useUnsavedChanges } from '../lib/unsaved';
import type { Rotation, RotationMode } from '../lib/types';

function cloneRotation(rotation: Rotation): Rotation {
  return {
    mode: rotation.mode,
    items: rotation.items.map((item) => ({ ...item })),
    revision: rotation.revision,
    raw: rotation.raw,
  };
}

function rotationFingerprint(rotation: Rotation): string {
  return JSON.stringify({
    mode: rotation.mode,
    items: rotation.items.map((item, index) => ({
      playlistId: item.playlistId,
      enabled: item.enabled,
      trackCount: item.trackCount,
      position: index,
    })),
  });
}

/**
 * Редактор ротации: вкладка раздела «Плейлисты».
 * Порядок и параметры элементов принадлежат backend; здесь только редактирование.
 */
export function RotationPanel() {
  const toast = useToast();
  const playlists = useResource(() => api.admin.playlists.list(), []);
  const rotation = useResource(() => api.admin.rotation.get(), []);
  const mounted = useRef(true);

  const [draft, setDraft] = useState<Rotation | null>(null);
  const [baselineFp, setBaselineFp] = useState<string | null>(null);
  const baselineFpRef = useRef<string | null>(null);
  const [baselineRevision, setBaselineRevision] = useState<number | null>(null);
  const [conflict, setConflict] = useState<{ remote: Rotation } | null>(null);
  const [saving, setSaving] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [addPlaylistId, setAddPlaylistId] = useState('');

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const draftFp = draft ? rotationFingerprint(draft) : null;
  const dirty = Boolean(draft && baselineFp !== null && draftFp !== baselineFp);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  useUnsavedChanges(Boolean(draft && dirty));

  const adoptBaseline = (remote: Rotation) => {
    const fp = rotationFingerprint(remote);
    baselineFpRef.current = fp;
    setBaselineFp(fp);
    setBaselineRevision(remote.revision ?? null);
    setDraft(cloneRotation(remote));
  };

  useEffect(() => {
    if (!rotation.data) return;
    const fp = rotationFingerprint(rotation.data);
    const currentBaseline = baselineFpRef.current;
    if (currentBaseline === null) {
      adoptBaseline(rotation.data);
      return;
    }
    if (fp === currentBaseline) return;
    if (dirtyRef.current) {
      setConflict((current) => {
        if (current && rotationFingerprint(current.remote) === fp) return current;
        return { remote: cloneRotation(rotation.data as Rotation) };
      });
      return;
    }
    adoptBaseline(rotation.data);
    setConflict(null);
    // Реагируем только на новый ответ useResource, а не на собственные
    // обновления baseline/draft после «Обновить»/сохранения.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rotation.data]);

  const playlistName = (id: string, fallback: string | null): string =>
    playlists.data?.find((playlist) => playlist.id === id)?.name ?? fallback ?? 'Плейлист удалён';

  const updateDraft = (updater: (current: Rotation) => Rotation) => {
    setSyncNotice(null);
    setError(null);
    setDraft((current) => (current ? updater(current) : current));
  };

  const move = (index: number, direction: -1 | 1) => {
    updateDraft((current) => {
      const target = index + direction;
      if (target < 0 || target >= current.items.length) return current;
      const items = [...current.items];
      const [item] = items.splice(index, 1);
      items.splice(target, 0, item);
      return { ...current, items };
    });
  };

  const removeItem = (index: number) => {
    updateDraft((current) => ({
      ...current,
      items: current.items.filter((_, itemIndex) => itemIndex !== index),
    }));
  };

  const addItem = () => {
    if (!addPlaylistId) return;
    const name = playlistName(addPlaylistId, null);
    updateDraft((current) => ({
      ...current,
      items: [
        ...current.items,
        {
          id: null,
          playlistId: addPlaylistId,
          playlistName: name,
          enabled: true,
          trackCount: 1,
          position: current.items.length,
        },
      ],
    }));
    setAddPlaylistId('');
  };

  const loadRemoteIntoDraft = (remote: Rotation) => {
    adoptBaseline(remote);
    setConflict(null);
    setError(null);
    setSyncNotice(null);
  };

  const refreshFromServer = async () => {
    if (refreshing || saving) return;
    setRefreshing(true);
    setError(null);
    try {
      const fresh = await api.admin.rotation.get();
      if (!mounted.current) return;
      const fp = rotationFingerprint(fresh);
      if (dirtyRef.current && baselineFp !== null && fp !== baselineFp) {
        setConflict({ remote: fresh });
        setBaselineRevision(fresh.revision ?? baselineRevision);
        setError('Ротация изменена другим администратором. Черновик не перезаписан.');
        return;
      }
      if (dirtyRef.current) {
        // Сервер не менялся — черновик пользователя остаётся.
        setConflict(null);
        return;
      }
      loadRemoteIntoDraft(fresh);
    } catch (caught) {
      if (!mounted.current) return;
      const message = errorMessage(caught);
      setError(message);
      toast.notify('error', message);
    } finally {
      if (mounted.current) setRefreshing(false);
    }
  };

  const performSave = async (revisionOverride?: number | null, force = false) => {
    if (!draft || saving) return;
    setSaving(true);
    setError(null);
    setSyncNotice(null);
    try {
      let targetRevision = revisionOverride;
      if (!force || targetRevision === undefined || targetRevision === null) {
        const latest = await api.admin.rotation.get();
        if (!mounted.current) return;
        const fp = rotationFingerprint(latest);
        if (baselineFp === null || fp !== baselineFp) {
          setConflict({ remote: latest });
          setBaselineRevision(latest.revision ?? baselineRevision);
          setError(
            'Ротация изменена другим администратором. Загрузите актуальные данные или явно примените свои изменения.',
          );
          return;
        }
        targetRevision = latest.revision;
      }
      if (targetRevision === null || targetRevision === undefined) {
        setError('Не удалось получить ревизию ротации. Обновите данные и повторите.');
        return;
      }
      const result = await api.admin.rotation.save({
        mode: draft.mode,
        items: draft.items.map((item, index) => ({
          playlist_id: item.playlistId,
          enabled: item.enabled,
          track_count: item.trackCount,
          position: index,
        })),
        revision: targetRevision,
      });
      if (!mounted.current) return;
      let confirmed = result.rotation;
      if (!confirmed) {
        try {
          confirmed = await api.admin.rotation.get();
        } catch {
          confirmed = {
            ...cloneRotation(draft),
            revision: result.stateRevision ?? targetRevision ?? baselineRevision,
          };
        }
      }
      if (!mounted.current) return;
      adoptBaseline(confirmed);
      setBaselineRevision(confirmed.revision ?? result.stateRevision ?? null);
      setConflict(null);
      if (isFailedSync(result)) {
        const message = `Ротация сохранена, но движок не подтвердил применение: ${applyErrorText(result.error)}`;
        setError(message);
        toast.notify('error', message);
      } else if (isPendingSync(result)) {
        setSyncNotice('Ротация сохранена, применяется движком…');
        toast.notify('info', 'Ротация сохранена, применяется движком…');
      } else {
        toast.notify('success', 'Ротация сохранена');
      }
    } catch (caught) {
      if (!mounted.current) return;
      const message = errorMessage(caught);
      if (isStaleStateError(caught)) {
        try {
          const fresh = await api.admin.rotation.get();
          if (mounted.current) {
            setConflict({ remote: fresh });
            setBaselineRevision(fresh.revision ?? baselineRevision);
          }
        } catch {
          /* черновик и сообщение конфликта сохраняются */
        }
        const conflictMessage = `${message} Ротация изменена другим администратором: загрузите актуальные данные или явно примените свои изменения.`;
        setError(conflictMessage);
        toast.notify('error', message);
      } else {
        setError(message);
        toast.notify('error', message);
      }
    } finally {
      if (mounted.current) setSaving(false);
    }
  };

  const checkPreview = async () => {
    setPreviewBusy(true);
    try {
      const result = await api.admin.rotation.preview();
      if (!mounted.current) return;
      setPreview(
        result.playlistName
          ? `Следующим по ротации будет: ${result.playlistName}`
          : 'Ротация пока не может выбрать плейлист',
      );
    } catch (caught) {
      if (mounted.current) toast.notify('error', errorMessage(caught));
    } finally {
      if (mounted.current) setPreviewBusy(false);
    }
  };

  const availablePlaylists = (playlists.data ?? []).filter(
    (playlist) => !draft?.items.some((item) => item.playlistId === playlist.id),
  );

  if (rotation.loading && !rotation.data) {
    return <LoadingState label="Загружаем ротацию…" rows={3} />;
  }

  if (rotation.error && !rotation.data) {
    return <ErrorState message={rotation.error} onRetry={() => void rotation.reload()} />;
  }

  return (
    <Panel className="rotation-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">Ротация плейлистов</h2>
          <p className="panel-subtitle">
            Используется, когда активное правило расписания не задаёт плейлист. Пустые и
            отключённые плейлисты пропускаются движком.
          </p>
        </div>
        <div className="panel-head__actions">
          <Button variant="ghost" size="sm" icon={Eye} onClick={() => void checkPreview()} loading={previewBusy}>
            Что дальше
          </Button>
          <Button
            variant="ghost"
            size="sm"
            icon={RefreshCw}
            onClick={() => void refreshFromServer()}
            loading={refreshing}
            disabled={saving}
          >
            Обновить
          </Button>
          <Button
            variant="primary"
            size="sm"
            icon={RotateCw}
            onClick={() => void performSave()}
            loading={saving}
            disabled={!draft || !dirty || refreshing}
          >
            Сохранить
          </Button>
        </div>
      </div>

      {preview && <p className="panel-note">{preview}</p>}

      {conflict && (
        <div className="banner banner--danger" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <div>
            <strong>Ротация изменена другим администратором</strong>
            <p>
              Ваши несохранённые изменения остались в форме и не перезаписали сервер. Загрузите
              актуальную ротацию или явно примените свои изменения поверх неё.
            </p>
            <div className="settings-actions">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => loadRemoteIntoDraft(conflict.remote)}
                disabled={saving}
              >
                Загрузить актуальные
              </Button>
              <Button
                variant="primary"
                size="sm"
                onClick={() => void performSave(conflict.remote.revision, true)}
                loading={saving}
                disabled={!draft}
              >
                Применить мои поверх
              </Button>
            </div>
          </div>
        </div>
      )}

      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      {syncNotice && (
        <p className="panel-note" role="status">
          {syncNotice}
        </p>
      )}

      {draft ? (
        <>
          <div className="rotation-mode">
            <SelectField
              label="Режим ротации"
              value={draft.mode}
              onChange={(event) => updateDraft((current) => ({ ...current, mode: event.target.value as RotationMode }))}
              hint={rotationModeLabel(draft.mode)}
              disabled={saving}
            >
              <option value="sequential">По порядку</option>
              <option value="by_count">По количеству треков</option>
              <option value="random">Случайный выбор</option>
            </SelectField>
          </div>

          {draft.items.length === 0 ? (
            <EmptyState
              compact
              icon={RotateCw}
              title="Ротация пуста"
              description="Добавьте плейлисты — движок будет чередовать их в эфире."
            />
          ) : (
            <ul className="rotation-list">
              {draft.items.map((item, index) => (
                <li key={`${item.playlistId}-${index}`} className="rotation-row">
                  <span className="rotation-row__position">{index + 1}</span>
                  <div className="rotation-row__text">
                    <span className="rotation-row__name">{playlistName(item.playlistId, item.playlistName)}</span>
                    <span className="rotation-row__meta">
                      {draft.mode === 'by_count'
                        ? `Берётся треков: ${item.trackCount}`
                        : draft.mode === 'random'
                          ? 'Случайный выбор'
                          : 'Полный проход плейлиста'}
                    </span>
                  </div>
                  {draft.mode === 'by_count' && (
                    <label className="rotation-row__count">
                      <span className="visually-hidden">Количество треков из плейлиста</span>
                      <input
                        type="number"
                        min={1}
                        max={99}
                        className="input input--mini"
                        value={item.trackCount}
                        disabled={saving}
                        onChange={(event) => {
                          const value = Math.max(1, Math.min(99, Number(event.target.value) || 1));
                          updateDraft((current) => ({
                            ...current,
                            items: current.items.map((entry, itemIndex) =>
                              itemIndex === index ? { ...entry, trackCount: value } : entry,
                            ),
                          }));
                        }}
                      />
                    </label>
                  )}
                  <Switch
                    checked={item.enabled}
                    label="Включён"
                    disabled={saving}
                    onChange={(checked) =>
                      updateDraft((current) => ({
                        ...current,
                        items: current.items.map((entry, itemIndex) =>
                          itemIndex === index ? { ...entry, enabled: checked } : entry,
                        ),
                      }))
                    }
                  />
                  <div className="rotation-row__actions">
                    <IconButton
                      icon={ArrowUp}
                      label="Выше"
                      size="sm"
                      disabled={index === 0 || saving}
                      onClick={() => move(index, -1)}
                    />
                    <IconButton
                      icon={ArrowDown}
                      label="Ниже"
                      size="sm"
                      disabled={index === draft.items.length - 1 || saving}
                      onClick={() => move(index, 1)}
                    />
                    <IconButton
                      icon={Trash2}
                      label="Убрать из ротации"
                      size="sm"
                      tone="danger"
                      disabled={saving}
                      onClick={() => removeItem(index)}
                    />
                  </div>
                </li>
              ))}
            </ul>
          )}

          <div className="rotation-add">
            <SearchableSelect
              label="Добавить плейлист"
              value={addPlaylistId}
              onChange={setAddPlaylistId}
              disabled={saving}
              hint={
                availablePlaylists.length === 0
                  ? 'Все плейлисты уже добавлены'
                  : undefined
              }
              options={[
                { value: '', label: 'Выберите плейлист' },
                ...availablePlaylists.map((playlist) => ({
                  value: playlist.id,
                  label: playlist.name,
                  aliases: [playlist.id],
                })),
              ]}
            />
            <Button variant="secondary" icon={Plus} onClick={addItem} disabled={!addPlaylistId || saving}>
              Добавить
            </Button>
          </div>

          <p className="panel-note">
            <Chip tone="neutral">Подсказка</Chip> Порядок элементов определяет очередь обхода.
            Изменения вступают в силу после сохранения и применяются к будущим трекам.
          </p>
        </>
      ) : (
        <EmptyState compact title="Ротация недоступна" description="Сервер не вернул конфигурацию ротации." />
      )}
    </Panel>
  );
}
