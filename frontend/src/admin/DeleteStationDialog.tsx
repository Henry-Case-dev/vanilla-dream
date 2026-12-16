import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { AlertTriangle, Download, Radio, RefreshCw } from 'lucide-react';
import { Button, IconButton, TextField } from '../components/ui';
import { Modal } from '../components/Modal';
import { ErrorState, LoadingState, InlineError } from '../components/States';
import { CopyButton } from '../components/CopyButton';
import { ApiError, api, errorMessage } from '../lib/api';
import { useAuth } from '../lib/auth';
import { useStationDeletion } from '../lib/station-deletion';
import {
  pinStationDeletion,
  updateStationDeletionPin,
} from '../lib/station-deletion-state';
import { stationUrl } from '../lib/routes';
import { useDataChanged } from '../lib/refresh';
import { formatBytes, tracksLabel } from '../lib/format';
import type { StationDeletePreview } from '../lib/types';

interface DeleteStationDialogProps {
  open: boolean;
  slug: string;
  name: string;
  onClose: () => void;
  onDeleted: (slug: string, stationId?: string | null) => void;
}

const UNKNOWN = 'Неизвестно';
const STATION_GONE_HINT =
  'Станция не найдена или уже удалена. Закройте окно, чтобы вернуться к списку станций.';

/** Необратимое удаление станции: только владелец, подтверждение названием. */
export function DeleteStationDialog({
  open,
  slug,
  name,
  onClose,
  onDeleted,
}: DeleteStationDialogProps) {
  const deletion = useStationDeletion();
  const auth = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [preview, setPreview] = useState<StationDeletePreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirmName, setConfirmName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorHint, setErrorHint] = useState<string | null>(null);
  const [stationGone, setStationGone] = useState(false);
  const [stationMayBeGone, setStationMayBeGone] = useState(false);
  const busyRef = useRef(false);
  const requestSeq = useRef(0);
  const deleteSeq = useRef(0);
  const mounted = useRef(true);
  const activeSlug = useRef(slug);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const loadPreview = async (targetSlug: string) => {
    if (!targetSlug) return;
    const seq = ++requestSeq.current;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await api.stations.deletePreview(targetSlug);
      if (!mounted.current || seq !== requestSeq.current || activeSlug.current !== targetSlug) return;
      setPreview(data);
      setStationGone(false);
    } catch (caught) {
      if (!mounted.current || seq !== requestSeq.current || activeSlug.current !== targetSlug) return;
      if (caught instanceof ApiError && (caught.status === 403 || caught.status === 404)) {
        setPreview(null);
        if (caught.status === 404) {
          setStationGone(true);
          setStationMayBeGone(true);
          setConfirmName('');
        }
      }
      setLoadError(errorMessage(caught));
    } finally {
      if (mounted.current && seq === requestSeq.current && activeSlug.current === targetSlug) {
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    activeSlug.current = slug;
    requestSeq.current += 1;
    deleteSeq.current += 1;
    if (!open) {
      setPreview(null);
      setLoading(false);
      setLoadError(null);
      setConfirmName('');
      setError(null);
      setErrorHint(null);
      setBusy(false);
      setStationGone(false);
      setStationMayBeGone(false);
      busyRef.current = false;
      return;
    }
    // При смене станции старый preview не должен становиться основанием для удаления.
    setPreview(null);
    setLoadError(null);
    setConfirmName('');
    setError(null);
    setErrorHint(null);
    setBusy(false);
    setStationGone(false);
    setStationMayBeGone(false);
    busyRef.current = false;
    void loadPreview(slug);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, slug]);

  // Пока диалог открыт (включая состояние ошибки/tombstone/retry), удерживаем
  // контекст удаляемой станции: SettingsPage и диалог не размонтируются, даже
  // если backend уже скрыл станцию из auth.stations и фоновые запросы дают 404.
  useEffect(() => {
    if (!open) return undefined;
    const release = pinStationDeletion({ slug, name });
    return () => {
      release();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, slug]);

  useEffect(() => {
    if (!open) return;
    updateStationDeletionPin(slug, {
      name: preview?.name ?? name ?? null,
      stationId: preview?.stationId ?? null,
    });
  }, [open, slug, name, preview?.name, preview?.stationId]);

  useDataChanged(() => {
    if (!open || busyRef.current) return;
    void loadPreview(slug);
  });

  const expectedName = preview?.name || name;
  const matches = Boolean(preview && expectedName) && confirmName === expectedName;
  const previewFresh = Boolean(preview) && !loading && !loadError;
  const canConfirm = matches && previewFresh && !busy;

  const closeDialog = () => {
    if (busyRef.current || busy) return;
    const routeMatch = /^\/admin\/stations\/([^/]+)(?:\/|$)/.exec(location.pathname);
    const routeSlug = routeMatch ? decodeURIComponent(routeMatch[1] ?? '') : null;
    const listed = auth.stations.some(
      (station) =>
        station.slug === slug ||
        (Boolean(preview?.stationId) && station.id === preview?.stationId),
    );
    const missingFromList = !auth.stationsLoading && !listed;
    const shouldLeaveMissingStation =
      routeSlug === slug && (stationMayBeGone || stationGone || missingFromList);
    onClose();
    if (shouldLeaveMissingStation) {
      navigate('/admin/all-stations', { replace: true });
    }
  };

  const remove = async () => {
    if (!canConfirm || busyRef.current || busy) return;
    const targetSlug = slug;
    const targetName = confirmName;
    const targetStationId = preview?.stationId ?? null;
    const targetRevision = preview?.revision ?? null;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setErrorHint(null);
    updateStationDeletionPin(targetSlug, {
      phase: 'deleting',
      error: null,
      stationId: targetStationId,
      name: preview?.name ?? targetName,
    });
    const attempt = ++deleteSeq.current;
    let completed = false;
    try {
      // Централизованное завершение удаления (onboarding, session, auth,
      // уведомление, переход) выполняет остающийся смонтированным провайдер,
      // поэтому успех не зависит от размонтирования диалога/страницы.
      await deletion.removeStation({
        slug: targetSlug,
        confirmName: targetName,
        stationId: targetStationId,
        revision: targetRevision,
      });
      completed = true;
      busyRef.current = false;
      if (
        mounted.current &&
        attempt === deleteSeq.current &&
        activeSlug.current === targetSlug
      ) {
        setBusy(false);
        onDeleted(targetSlug, targetStationId);
      }
    } catch (caught) {
      if (!mounted.current || attempt !== deleteSeq.current || activeSlug.current !== targetSlug) {
        return;
      }
      setError(errorMessage(caught));
      updateStationDeletionPin(targetSlug, {
        phase: 'error',
        error: errorMessage(caught),
      });
      if (caught instanceof ApiError) {
        const incomplete =
          caught.code === 'delete_incomplete' || caught.detail?.repairable === true;
        if (incomplete) {
          setStationMayBeGone(true);
          setErrorHint(
            'Станция не удалена полностью. Повторите удаление: сервер продолжит очистку именно этой станции.',
          );
          if (caught.status === 409 || caught.status === 400 || caught.status === 422) {
            setConfirmName('');
          }
          // После начала очистки backend уже увеличил revision (tombstone),
          // поэтому берём свежий preview перед повтором.
          void loadPreview(targetSlug);
        } else if (caught.status === 403) {
          setErrorHint('Действие отклонено сервером; удаление не выполнено.');
        } else if (caught.status === 404) {
          setStationMayBeGone(true);
          setStationGone(true);
          setErrorHint(STATION_GONE_HINT);
          setPreview(null);
          setConfirmName('');
        } else if (caught.status === 409 || caught.status === 400 || caught.status === 422) {
          setErrorHint(
            'Состояние станции изменилось. Проверьте обновлённые данные и повторите подтверждение.',
          );
          // Сервер повторно проверил актуальное состояние — показываем свежие данные.
          setConfirmName('');
          void loadPreview(targetSlug);
        } else if (caught.code === 'delete_timeout') {
          setStationMayBeGone(true);
          setErrorHint(
            'Сервер мог ещё завершать удаление. Проверьте данные станции и повторите попытку или закройте окно.',
          );
          // Сервер мог продолжить/завершить очистку после обрыва клиента:
          // обновляем preview, чтобы увидеть tombstone, 404 или свежую revision.
          void loadPreview(targetSlug);
        } else if (caught.status >= 500) {
          setStationMayBeGone(true);
          setErrorHint('Удаление не завершено. Проверьте диагностику и повторите попытку.');
          void loadPreview(targetSlug);
        } else if (caught.code === 'network' || caught.status === 0) {
          setStationMayBeGone(true);
          setErrorHint('Нет связи с сервером. Проверьте состояние станции и повторите попытку.');
          void loadPreview(targetSlug);
        } else {
          setStationMayBeGone(true);
          setErrorHint('Проверьте состояние станции и повторите попытку.');
          void loadPreview(targetSlug);
        }
      } else {
        setStationMayBeGone(true);
        setErrorHint('Проверьте состояние станции и повторите попытку.');
        void loadPreview(targetSlug);
      }
    } finally {
      if (!completed && mounted.current && attempt === deleteSeq.current) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  };

  const pendingTracks = preview?.pendingDeleteTracks ?? null;
  const pendingBytes = preview?.pendingDeleteBytes ?? null;
  const hasPendingDelete = (pendingTracks ?? 0) > 0 || (pendingBytes ?? 0) > 0;
  const pendingParts: string[] = [];
  if (pendingTracks !== null) pendingParts.push(tracksLabel(pendingTracks));
  if (pendingBytes !== null) pendingParts.push(formatBytes(pendingBytes));
  else if (pendingTracks !== null && pendingTracks > 0) pendingParts.push('объём неизвестен');
  const pendingValue = pendingParts.length > 0 ? pendingParts.join(' · ') : UNKNOWN;
  const previewSlug = preview?.slug || slug;

  return (
    <Modal
      open={open}
      onClose={() => (busy ? undefined : closeDialog())}
      title="Удалить радио?"
      description="Действие необратимо. Будут удалены медиатека, плейлисты, история и данные только этой станции."
      size="md"
      footer={
        <>
          <Button variant="ghost" onClick={closeDialog} disabled={busy}>
            Отмена
          </Button>
          <Button
            variant="danger"
            onClick={() => void remove()}
            loading={busy}
            disabled={!canConfirm}
          >
            Удалить навсегда
          </Button>
        </>
      }
    >
      <div className="form-grid">
        {loading && !preview ? (
          <LoadingState label="Проверяем данные станции…" rows={2} />
        ) : loadError && !preview ? (
          <ErrorState message={loadError} onRetry={() => void loadPreview(slug)} />
        ) : preview ? (
          <div className="delete-preview">
            <div className="delete-preview__row delete-preview__row--head">
              <Radio size={16} aria-hidden="true" />
              <span className="delete-preview__station">
                Станция <strong>{preview.name}</strong> · /{previewSlug}/
              </span>
              <IconButton
                icon={RefreshCw}
                label="Обновить данные станции перед удалением"
                title="Обновить данные"
                size="sm"
                loading={loading}
                disabled={busy || loading}
                onClick={() => void loadPreview(slug)}
              />
            </div>
            <dl className="delete-preview__facts">
              <div>
                <dt>Треков (активных)</dt>
                <dd>{preview.tracks !== null ? tracksLabel(preview.tracks) : UNKNOWN}</dd>
              </div>
              {hasPendingDelete && (
                <div className="delete-preview__pending">
                  <dt>Ожидают удаления файлов</dt>
                  <dd>{pendingValue}</dd>
                </div>
              )}
              <div>
                <dt>Объём данных</dt>
                <dd>{preview.bytes !== null ? formatBytes(preview.bytes) : UNKNOWN}</dd>
              </div>
              <div>
                <dt>Музыка</dt>
                <dd>{preview.musicBytes !== null ? formatBytes(preview.musicBytes) : UNKNOWN}</dd>
              </div>
              <div>
                <dt>Обложки</dt>
                <dd>{preview.coverBytes !== null ? formatBytes(preview.coverBytes) : UNKNOWN}</dd>
              </div>
              <div>
                <dt>База данных</dt>
                <dd>{preview.dbBytes !== null ? formatBytes(preview.dbBytes) : UNKNOWN}</dd>
              </div>
              <div>
                <dt>Эфир</dt>
                <dd>
                  {preview.activeAir === true
                    ? 'Сейчас в эфире — будет остановлен'
                    : preview.activeAir === false
                      ? 'Остановлен'
                      : 'Состояние неизвестно'}
                </dd>
              </div>
              <div>
                <dt>Материалы перед удалением</dt>
                <dd>
                  {preview.downloadLinks.length > 0
                    ? 'Доступно скачивание перед удалением'
                    : preview.backupsAvailable === true
                      ? 'На странице платформы можно создать резервную копию'
                      : preview.backupsAvailable === false
                        ? 'Резервные копии для станции недоступны'
                        : preview.downloadAvailable === false
                          ? 'Скачайте нужные материалы заранее в медиатеке и плейлистах'
                          : 'Скачайте нужные материалы заранее в медиатеке, плейлистах или на странице платформы'}
                </dd>
              </div>
            </dl>
            <p className="delete-preview__note">
              {hasPendingDelete
                ? 'Файлы, ожидающие удаления, занимают место на диске, пока очистка не завершится. '
                : ''}
              Освободится не весь объём сразу: часть места могут удерживать файловая система и
              открытые файлы.
            </p>
            {loading && (
              <p className="delete-preview__refreshing" role="status">
                Обновляем данные станции…
              </p>
            )}
            {preview.downloadLinks.length > 0 && (
              <ul className="delete-preview__downloads">
                {preview.downloadLinks.map((link) => (
                  <li key={`${link.label}-${link.url}`}>
                    <a href={link.url} target="_blank" rel="noreferrer noopener">
                      <Download size={14} aria-hidden="true" /> {link.label}
                    </a>
                    <CopyButton value={link.url} showLabel={false} label={`Копировать ссылку ${link.label}`} />
                  </li>
                ))}
              </ul>
            )}
            {preview.downloadLinks.length === 0 && (preview.downloadAvailable || preview.backupsAvailable) && (
              <ul className="delete-preview__downloads">
                {preview.downloadAvailable && (
                  <>
                    <li>
                      <a href={stationUrl(previewSlug, '/library')} target="_blank" rel="noreferrer noopener">
                        Медиатека и экспорт
                      </a>
                    </li>
                    <li>
                      <a href={stationUrl(previewSlug, '/playlists')} target="_blank" rel="noreferrer noopener">
                        Плейлисты
                      </a>
                    </li>
                  </>
                )}
                {preview.backupsAvailable && (
                  <li>
                    <a href="/admin/platform" target="_blank" rel="noreferrer noopener">
                      Резервные копии на странице платформы
                    </a>
                  </li>
                )}
              </ul>
            )}
          </div>
        ) : null}

        {loadError && preview && (
          <div className="delete-preview__retry">
            <ErrorState
              title="Данные устарели"
              message="Не удалось получить свежие данные станции. Обновите их перед удалением."
              onRetry={() => void loadPreview(slug)}
            />
          </div>
        )}

        <div className="banner banner--warning" role="status">
          <AlertTriangle size={16} aria-hidden="true" />
          <div>
            <strong>Подтвердите удаление</strong>
            <p>
              Введите название станции <strong>{expectedName || '…'}</strong>, чтобы удалить её
              без возможности восстановления. Сервер повторно проверит актуальное состояние при
              подтверждении.
            </p>
          </div>
        </div>

        <TextField
          label={`Название станции для подтверждения`}
          value={confirmName}
          onChange={(event) => setConfirmName(event.target.value)}
          placeholder={expectedName}
          autoComplete="off"
          disabled={busy || loading || !preview || Boolean(loadError)}
          error={
            confirmName && !matches
              ? 'Название не совпадает'
              : null
          }
        />

        {error && (
          <div className="delete-preview__delete-error">
            <InlineError message={error} />
            {errorHint && <p className="delete-preview__hint">{errorHint}</p>}
            {stationGone && !errorHint?.includes('Станция не найдена или уже удалена') && (
              <p className="delete-preview__hint">{STATION_GONE_HINT}</p>
            )}
          </div>
        )}
        {!error && stationGone && (
          <p className="delete-preview__hint" role="status">
            {STATION_GONE_HINT}
          </p>
        )}
      </div>
    </Modal>
  );
}
