import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Button, Spinner, TextAreaField, TextField } from '../components/ui';
import { Modal } from '../components/Modal';
import { StationLogo } from '../components/StationLogo';
import { api, ApiError, errorMessage } from '../lib/api';
import { describeCreateStationFailure, type CreateStationFailure } from '../lib/create-station-error';
import { createIdempotencyKey, createStationDraftFingerprint } from '../lib/idempotency';
import { beginStationCreateAttempt, isLatestStationCreateAttempt } from '../lib/onboarding';
import { suggestSlug, validateSlug } from '../lib/slugs';
import type { LogoChoice, StationSummary } from '../lib/types';

interface CreateStationDialogProps {
  open: boolean;
  existingSlugs: string[];
  onClose: () => void;
  onCreated: (station: StationSummary, meta?: { attemptId?: number }) => void;
  /** Открыть созданную станцию в новой вкладке и остаться здесь. */
  onOpenCreatedInNewTab?: (station: StationSummary) => void;
}

type SlugCheck = 'idle' | 'checking' | 'available' | 'taken' | 'invalid' | 'unknown';

export function CreateStationDialog({
  open,
  existingSlugs,
  onClose,
  onCreated,
  onOpenCreatedInNewTab,
}: CreateStationDialogProps) {
  const [name, setName] = useState('');
  const [slug, setSlug] = useState('');
  const [slugTouched, setSlugTouched] = useState(false);
  const [description, setDescription] = useState('');
  const [logo, setLogo] = useState<LogoChoice | null>(null);
  const [logoLoading, setLogoLoading] = useState(false);
  const [logoError, setLogoError] = useState<string | null>(null);
  const [slugCheck, setSlugCheck] = useState<SlugCheck>('idle');
  const [slugMessage, setSlugMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [createFailure, setCreateFailure] = useState<CreateStationFailure | null>(null);
  const [created, setCreated] = useState<StationSummary | null>(null);

  const existingKey = existingSlugs.join('|');
  const mounted = useRef(true);
  const openToken = useRef(0);
  const logoTicket = useRef(0);
  const logoBusyRef = useRef(false);
  const createBusyRef = useRef(false);
  const checkSeq = useRef(0);
  const checkAbort = useRef<AbortController | null>(null);
  const idempotencyKeyRef = useRef<string | null>(null);
  const idempotencyDraftRef = useRef<string | null>(null);
  const invalidateIdempotency = useCallback(() => {
    idempotencyKeyRef.current = null;
    idempotencyDraftRef.current = null;
  }, []);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      openToken.current += 1;
      checkAbort.current?.abort();
    };
  }, []);

  const loadLogo = useCallback(async (token: number) => {
    if (logoBusyRef.current || token !== openToken.current) return;
    logoBusyRef.current = true;
    const ticket = ++logoTicket.current;
    setLogoLoading(true);
    setLogoError(null);
    try {
      const next = await api.stations.logoRandomDraft();
      if (!mounted.current || ticket !== logoTicket.current || token !== openToken.current || createBusyRef.current) {
        return;
      }
      setLogo(next);
      invalidateIdempotency();
    } catch (caught) {
      if (!mounted.current || ticket !== logoTicket.current || token !== openToken.current) return;
      setLogoError(errorMessage(caught));
    } finally {
      if (ticket === logoTicket.current) {
        logoBusyRef.current = false;
        if (mounted.current) setLogoLoading(false);
      }
    }
  }, [invalidateIdempotency]);

  useEffect(() => {
    if (!open) {
      openToken.current += 1;
      logoTicket.current += 1;
      logoBusyRef.current = false;
      createBusyRef.current = false;
      invalidateIdempotency();
      checkAbort.current?.abort();
      return;
    }
    openToken.current += 1;
    const token = openToken.current;
    setName('');
    setSlug('');
    setSlugTouched(false);
    setDescription('');
    setLogo(null);
    setLogoLoading(false);
    setLogoError(null);
    setSlugCheck('idle');
    setSlugMessage(null);
    setCreateFailure(null);
    setBusy(false);
    setCreated(null);
    invalidateIdempotency();
    logoBusyRef.current = false;
    createBusyRef.current = false;
    void loadLogo(token);
  }, [open, loadLogo]);

  useEffect(() => {
    if (!open) return;
    if (!slugTouched) {
      setSlug(name.trim() ? suggestSlug(name, existingSlugs) : '');
    }
  }, [name, slugTouched, existingKey, open]);

  useEffect(() => {
    if (!open) return;
    checkAbort.current?.abort();
    const seq = ++checkSeq.current;
    if (!slug) {
      setSlugCheck('idle');
      setSlugMessage(null);
      return;
    }
    const invalid = validateSlug(slug);
    if (invalid) {
      setSlugCheck('invalid');
      setSlugMessage(invalid);
      return;
    }
    if (existingSlugs.includes(slug)) {
      setSlugCheck('taken');
      setSlugMessage('Адрес уже занят');
      return;
    }
    setSlugCheck('checking');
    setSlugMessage(null);
    const timer = window.setTimeout(() => {
      const controller = new AbortController();
      checkAbort.current = controller;
      api.public
        .station(slug, '', controller.signal)
        .then(() => {
          if (seq !== checkSeq.current || controller.signal.aborted) return;
          setSlugCheck('taken');
          setSlugMessage('Адрес уже занят');
        })
        .catch((caught) => {
          if (seq !== checkSeq.current || controller.signal.aborted) return;
          if (caught instanceof ApiError && (caught.status === 404 || caught.status === 410)) {
            setSlugCheck('available');
            setSlugMessage(null);
          } else if (caught instanceof DOMException && caught.name === 'AbortError') {
            /* отменено более новым запросом */
          } else {
            setSlugCheck('unknown');
            setSlugMessage('Не удалось проверить адрес');
          }
        });
    }, 320);
    return () => window.clearTimeout(timer);
  }, [slug, existingKey, open, created]);

  const urlPrefix = useMemo(() => `${window.location.origin}/`, []);
  const slugError =
    slugCheck === 'invalid' || slugCheck === 'taken'
      ? slugMessage
      : createFailure?.slugField
        ? createFailure.message
        : null;
  const canCreate =
    Boolean(name.trim()) &&
    Boolean(slug) &&
    slugCheck !== 'invalid' &&
    slugCheck !== 'taken' &&
    slugCheck !== 'checking' &&
    !busy;

  const submit = async () => {
    if (!canCreate || createBusyRef.current || busy) return;
    createBusyRef.current = true;
    setBusy(true);
    setCreateFailure(null);
    logoTicket.current += 1;
    logoBusyRef.current = false;
    setLogoLoading(false);
    const draft = {
      name: name.trim(),
      slug: slug.trim(),
      description: description.trim(),
      genre: '',
      icon: logo?.icon ?? null,
      color: logo?.color ?? null,
    };
    const fingerprint = createStationDraftFingerprint(draft);
    if (!idempotencyKeyRef.current || idempotencyDraftRef.current !== fingerprint) {
      idempotencyKeyRef.current = createIdempotencyKey();
      idempotencyDraftRef.current = fingerprint;
    }
    const idempotencyKey = idempotencyKeyRef.current;
    const attemptId = beginStationCreateAttempt();
    try {
      const station = await api.stations.create(
        {
          name: draft.name,
          slug: draft.slug,
          description: draft.description,
          genre: draft.genre,
          icon: draft.icon ?? undefined,
          color: draft.color ?? undefined,
        },
        { idempotencyKey },
      );
      if (!mounted.current) return;
      if (!isLatestStationCreateAttempt(attemptId)) {
        createBusyRef.current = false;
        setBusy(false);
        return;
      }
      setCreated(station);
      createBusyRef.current = false;
      setBusy(false);
      onCreated(station, { attemptId });
    } catch (caught) {
      if (!mounted.current) return;
      createBusyRef.current = false;
      setBusy(false);
      const failure = describeCreateStationFailure(caught);
      if (failure.slugTaken) {
        setSlugCheck('taken');
        setSlugMessage(failure.message || 'Адрес уже занят');
      }
      setCreateFailure(failure);
    }
  };

  const retryLogo = () => {
    if (logoBusyRef.current || busy) return;
    void loadLogo(openToken.current);
  };

  return (
    <Modal
      open={open}
      onClose={() => (busy ? undefined : onClose())}
      title="Создать радио"
      description="Новая станция создаётся пустой и остановленной."
      size="md"
      footer={
        created ? (
          <>
            {onOpenCreatedInNewTab && (
              <Button
                variant="secondary"
                onClick={() => {
                  onOpenCreatedInNewTab(created);
                  onClose();
                }}
              >
                Открыть в новой вкладке
              </Button>
            )}
            <Button variant="primary" onClick={onClose}>
              Готово
            </Button>
          </>
        ) : (
          <>
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              Отмена
            </Button>
            <Button variant="primary" onClick={() => void submit()} loading={busy} disabled={!canCreate}>
              Создать радио
            </Button>
          </>
        )
      }
    >
      <div className="form-grid">
        <TextField
          label="Название"
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            invalidateIdempotency();
          }}
          placeholder="Например: Сиреневый маяк"
          disabled={busy}
        />
        <TextField
          label="Адрес станции"
          value={slug}
          onChange={(event) => {
            setSlugTouched(true);
            setSlug(event.target.value.toLowerCase().trim());
            invalidateIdempotency();
            setCreateFailure(null);
          }}
          placeholder="radio-name"
          spellCheck={false}
          autoCapitalize="none"
          disabled={busy}
          error={slugError}
          hint={
            slugCheck === 'checking'
              ? 'Проверяем адрес…'
              : slugCheck === 'taken'
                ? null
                : `Полный адрес: ${urlPrefix}${slug || '…'}/`
          }
        />
        {slugCheck === 'unknown' && !slugError && (
          <p className="field__hint" role="status">
            Не удалось проверить адрес заранее — сервер проверит его при создании.
          </p>
        )}
        <TextAreaField
          label="Описание"
          rows={2}
          value={description}
          onChange={(event) => {
            setDescription(event.target.value);
            invalidateIdempotency();
          }}
          placeholder="Необязательно"
          disabled={busy}
        />

        <div className="station-logo-picker">
          <StationLogo icon={logo?.icon} color={logo?.color} size={60} />
          <div className="station-logo-picker__text">
            <span className="station-logo-picker__label">Значок станции</span>
            <span className="station-logo-picker__hint">Меняется только в черновике до создания</span>
            <div className="station-logo-picker__actions">
              <Button
                variant="secondary"
                size="sm"
                icon={RefreshCw}
                loading={logoLoading}
                disabled={busy || logoLoading}
                onClick={retryLogo}
              >
                Другой значок
              </Button>
              {logoError && (
                <span className="station-logo-picker__error" role="alert">
                  {logoError}
                </span>
              )}
            </div>
          </div>
        </div>

        {createFailure && !slugError && (
          <div className="form-error create-station-error" role="alert">
            <span>{createFailure.message}</span>
            {createFailure.ids.length > 0 && (
              <span className="create-station-error__id">
                ID ошибки: {createFailure.ids.join(' · ')}
              </span>
            )}
          </div>
        )}
        {busy && (
          <p className="muted inline-loading" role="status">
            <Spinner size={14} /> Создаём радио…
          </p>
        )}
      </div>
    </Modal>
  );
}
