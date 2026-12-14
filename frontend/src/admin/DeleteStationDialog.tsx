import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, Download, Radio } from 'lucide-react';
import { Button, TextField } from '../components/ui';
import { Modal } from '../components/Modal';
import { ErrorState, LoadingState, InlineError } from '../components/States';
import { CopyButton } from '../components/CopyButton';
import { api, errorMessage } from '../lib/api';
import { stationUrl } from '../lib/routes';
import { formatBytes, formatCount } from '../lib/format';
import type { StationDeletePreview } from '../lib/types';

interface DeleteStationDialogProps {
  open: boolean;
  slug: string;
  name: string;
  onClose: () => void;
  onDeleted: (slug: string) => void;
}

/** Необратимое удаление станции: только владелец, подтверждение названием. */
export function DeleteStationDialog({
  open,
  slug,
  name,
  onClose,
  onDeleted,
}: DeleteStationDialogProps) {
  const [preview, setPreview] = useState<StationDeletePreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirmName, setConfirmName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  const requestSeq = useRef(0);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const loadPreview = async () => {
    if (!slug) return;
    const seq = ++requestSeq.current;
    setLoading(true);
    setLoadError(null);
    try {
      const data = await api.stations.deletePreview(slug);
      if (!mounted.current || seq !== requestSeq.current) return;
      setPreview(data);
    } catch (caught) {
      if (!mounted.current || seq !== requestSeq.current) return;
      if (mounted.current) setLoadError(errorMessage(caught));
    } finally {
      if (mounted.current && seq === requestSeq.current) setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) {
      requestSeq.current += 1;
      setPreview(null);
      setLoading(false);
      setLoadError(null);
      setConfirmName('');
      setError(null);
      setBusy(false);
      busyRef.current = false;
      return;
    }
    setConfirmName('');
    setError(null);
    setBusy(false);
    busyRef.current = false;
    void loadPreview();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, slug]);

  const expectedName = preview?.name || name;
  const matches = Boolean(preview && expectedName) && confirmName === expectedName;

  const remove = async () => {
    if (!matches || busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      await api.stations.remove(slug, confirmName);
      if (!mounted.current) return;
      onDeleted(slug);
    } catch (caught) {
      if (!mounted.current) return;
      setError(errorMessage(caught));
    } finally {
      if (mounted.current) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  };

  return (
    <Modal
      open={open}
      onClose={() => (busy ? undefined : onClose())}
      title="Удалить радио?"
      description="Действие необратимо. Будут удалены медиатека, плейлисты, история и данные только этой станции."
      size="md"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Отмена
          </Button>
          <Button
            variant="danger"
            onClick={() => void remove()}
            loading={busy}
            disabled={!matches}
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
          <ErrorState message={loadError} onRetry={() => void loadPreview()} />
        ) : preview ? (
          <div className="delete-preview">
            <div className="delete-preview__row">
              <Radio size={16} aria-hidden="true" />
              <span>
                Станция <strong>{preview.name}</strong> · /{preview.slug}/
              </span>
            </div>
            <dl className="delete-preview__facts">
              <div>
                <dt>Объём данных</dt>
                <dd>
                  {preview.bytes !== null ? formatBytes(preview.bytes) : 'неизвестно'}
                  {preview.musicBytes !== null ? ` · музыка ${formatBytes(preview.musicBytes)}` : ''}
                  {preview.coverBytes !== null ? ` · обложки ${formatBytes(preview.coverBytes)}` : ''}
                  {preview.dbBytes !== null ? ` · БД ${formatBytes(preview.dbBytes)}` : ''}
                </dd>
              </div>
              <div>
                <dt>Треков</dt>
                <dd>{preview.tracks !== null ? formatCount(preview.tracks) : 'неизвестно'}</dd>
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
                      <a href={stationUrl(slug, '/library')} target="_blank" rel="noreferrer noopener">
                        Медиатека и экспорт
                      </a>
                    </li>
                    <li>
                      <a href={stationUrl(slug, '/playlists')} target="_blank" rel="noreferrer noopener">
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

        <div className="banner banner--warning" role="status">
          <AlertTriangle size={16} aria-hidden="true" />
          <div>
            <strong>Подтвердите удаление</strong>
            <p>
              Введите название станции <strong>{expectedName || '…'}</strong>, чтобы удалить её
              без возможности восстановления.
            </p>
          </div>
        </div>

        <TextField
          label={`Название станции для подтверждения`}
          value={confirmName}
          onChange={(event) => setConfirmName(event.target.value)}
          placeholder={expectedName}
          autoComplete="off"
          disabled={busy || !preview}
          error={
            confirmName && !matches
              ? 'Название не совпадает'
              : null
          }
        />

        {error && <InlineError message={error} />}
      </div>
    </Modal>
  );
}
