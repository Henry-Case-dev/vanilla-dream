import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Clock, Radio } from 'lucide-react';
import { Button } from './ui';
import { Cover } from './Cover';
import { Modal } from './Modal';
import { useToast } from './Toasts';
import { useLive } from '../lib/live';
import { ApiError, api, errorMessage } from '../lib/api';
import { notifyDataChanged } from '../lib/refresh';
import { pluralRu } from '../lib/format';
import { describeTrackDeleteFailure, describeTrackDeleteResult } from '../lib/delete-feedback';
import type { TrackDeleteOutcome } from '../lib/delete-feedback';
import type { DeleteMode, Track } from '../lib/types';

interface DeleteTrackDialogProps {
  track: Track | null;
  open: boolean;
  onClose: () => void;
  onDeleted?: (trackId?: string) => void;
}

export function DeleteTrackDialog({ track, open, onClose, onDeleted }: DeleteTrackDialogProps) {
  const toast = useToast();
  const { now } = useLive();
  const [mode, setMode] = useState<DeleteMode>('after');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorHint, setErrorHint] = useState<string | null>(null);
  const [result, setResult] = useState<TrackDeleteOutcome | null>(null);
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const requestSeq = useRef(0);
  const trackIdRef = useRef<string | null>(track?.id ?? null);
  const resultRef = useRef<HTMLDivElement | null>(null);
  trackIdRef.current = track?.id ?? null;
  const current = Boolean(track && now?.track?.id === track.id);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      requestSeq.current += 1;
    };
  }, []);

  useEffect(() => {
    requestSeq.current += 1;
    if (busyRef.current) return;
    setMode('after');
    setError(null);
    setErrorHint(null);
    setResult(null);
    setBusy(false);
  }, [open, track?.id]);

  useEffect(() => {
    if (result && resultRef.current) {
      resultRef.current.focus();
    }
  }, [result]);

  if (!track) return null;

  const confirm = async () => {
    if (busyRef.current || busy) return;
    const targetId = track.id;
    const requestMode = mode;
    const wasCurrent = current;
    const seq = ++requestSeq.current;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setErrorHint(null);
    let closed = false;
    try {
      const response = await api.admin.tracks.remove(targetId, requestMode);
      if (!mounted.current || seq !== requestSeq.current || trackIdRef.current !== targetId) return;
      const outcome = describeTrackDeleteResult(response, {
        mode: requestMode,
        wasCurrent,
      });
      if (outcome.refresh) {
        notifyDataChanged();
        onDeleted?.(targetId);
      }
      toast.notify(outcome.toastKind, outcome.toastMessage);
      setResult(outcome);
      if (outcome.closeDialog) {
        closed = true;
        busyRef.current = false;
        setBusy(false);
        onClose();
      }
    } catch (caught) {
      if (!mounted.current || seq !== requestSeq.current || trackIdRef.current !== targetId) return;
      const message = errorMessage(caught);
      const failure =
        caught instanceof ApiError
          ? describeTrackDeleteFailure({
              status: caught.status,
              code: caught.code,
              message: caught.message,
              detail: caught.detail,
              mode: requestMode,
              wasCurrent,
              trackId: targetId,
            })
          : null;
      if (failure) {
        // Сервер уже пометил трек pending_delete и исключил его из медиатеки:
        // показываем фактическое ожидающее состояние, а не «ничего не изменилось».
        setError(null);
        setErrorHint(null);
        setResult(failure);
        notifyDataChanged();
        onDeleted?.(targetId);
        toast.notify(failure.toastKind, failure.toastMessage);
        return;
      }
      setResult(null);
      setError(message);
      if (caught instanceof ApiError) {
        const code = caught.code.toLowerCase();
        const stage = String(caught.detail?.stage ?? '').toLowerCase();
        if (
          code.includes('unlink') ||
          code.includes('cleanup') ||
          code.includes('purge') ||
          stage.includes('unlink') ||
          stage.includes('cleanup')
        ) {
          setErrorHint('Файл не удалось удалить с диска. Намерение удаления сохранено — повторите попытку.');
        } else if (caught.status === 403) {
          setErrorHint('Действие отклонено сервером; файл не удалён.');
        } else if (caught.status === 404) {
          setErrorHint('Трек не найден. Список обновлён; закройте диалог, если трека больше нет.');
        } else if (caught.status === 409) {
          setErrorHint('Состояние изменилось. Список и данные обновлены; проверьте фактическое состояние и повторите попытку.');
        } else if (caught.status >= 500) {
          setErrorHint('Удаление не выполнено. Проверьте диагностику и повторите попытку; файл мог остаться на диске.');
        }
        if (
          caught.status === 404 ||
          caught.status === 409 ||
          caught.status === 502 ||
          caught.status === 503
        ) {
          notifyDataChanged();
        }
      }
      toast.notify('error', message);
    } finally {
      if (!closed && mounted.current && seq === requestSeq.current) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  };

  const playlistCount = track.playlistsCount ?? 0;
  const resultIcon =
    result?.state === 'pending' || result?.state === 'unconfirmed' ? (
      <Clock size={18} aria-hidden="true" />
    ) : result?.state === 'removed' || result?.state === 'shared_preserved' ? (
      <CheckCircle2 size={18} aria-hidden="true" />
    ) : (
      <AlertTriangle size={18} aria-hidden="true" />
    );

  return (
    <Modal
      open={open}
      onClose={() => (busy ? undefined : onClose())}
      title="Удалить трек из медиатеки?"
      size="sm"
      footer={
        result ? (
          result.retryable ? (
            <>
              <Button variant="ghost" onClick={onClose} disabled={busy}>
                Закрыть
              </Button>
              <Button variant="danger" onClick={() => void confirm()} loading={busy} disabled={busy}>
                Повторить
              </Button>
            </>
          ) : (
            <Button variant="primary" onClick={onClose}>
              Закрыть
            </Button>
          )
        ) : (
          <>
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              Отмена
            </Button>
            <Button variant="danger" onClick={() => void confirm()} loading={busy} disabled={busy}>
              {error ? 'Повторить' : 'Удалить'}
            </Button>
          </>
        )
      }
    >
      <div className="delete-track">
        <Cover src={track.coverUrl} alt="" size="md" />
        <div className="delete-track__text">
          <strong>{track.title}</strong>
          <span>{track.artist ?? '—'}</span>
          <span>
            {playlistCount > 0
              ? `Входит в ${playlistCount} ${pluralRu(playlistCount, ['плейлист', 'плейлиста', 'плейлистов'])}`
              : track.playlistsCount === 0
                ? 'Не входит в пользовательские плейлисты'
                : 'Состав плейлистов уточняется'}
          </span>
        </div>
        {current && (
          <span className="delete-track__air">
            <Radio size={13} aria-hidden="true" /> Сейчас в эфире
          </span>
        )}
      </div>

      {result ? (
        <div
          ref={resultRef}
          className={`delete-result delete-result--${result.state}`}
          role="status"
          tabIndex={-1}
        >
          <span className="delete-result__icon">{resultIcon}</span>
          <div className="delete-result__text">
            <strong className="delete-result__title">{result.title}</strong>
            <p className="delete-result__detail">{result.detail}</p>
            {result.reason && (
              <p className="delete-result__reason">Причина: {result.reason}</p>
            )}
            {result.state === 'pending' && (
              <p className="delete-result__note">
                Список и счётчики уже обновлены; файл ещё занимает место на диске.
              </p>
            )}
          </div>
        </div>
      ) : (
        <>
          <div className="delete-mode" role="radiogroup" aria-label="Когда удалить файл">
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'after'}
              className={`delete-mode__option ${mode === 'after' ? 'is-active' : ''}`.trim()}
              onClick={() => setMode('after')}
              disabled={busy}
            >
              <strong>После эфира</strong>
              <span>После завершения трека эфир не прервётся; файл удалится, когда движок его освободит.</span>
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={mode === 'now'}
              className={`delete-mode__option ${mode === 'now' ? 'is-active' : ''}`.trim()}
              onClick={() => setMode('now')}
              disabled={busy}
            >
              <strong>Сейчас</strong>
              <span>
                {current
                  ? 'Сразу после подтверждения эфир переключится на следующий доступный трек, затем файл удалится.'
                  : 'Сразу после подтверждения файл будет удалён с диска, если движок его не использует.'}
              </span>
            </button>
          </div>

          <p className="delete-track__note">
            Трек исчезнет из медиатеки, «Всей медиатеки» и плейлистов. Действие необратимо. Файл на
            диске удаляется только после подтверждения движком.
          </p>

          {error && (
            <div className="delete-error" role="alert">
              <strong>Не удалось удалить трек</strong>
              <p className="delete-error__message">{error}</p>
              {errorHint && <p className="delete-error__hint">{errorHint}</p>}
            </div>
          )}
        </>
      )}
    </Modal>
  );
}
