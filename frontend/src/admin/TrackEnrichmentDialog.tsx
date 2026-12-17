import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode, RefObject } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  PencilLine,
  Search,
  Tags,
} from 'lucide-react';
import { Button, IconButton, Spinner, TextField } from '../components/ui';
import { Cover } from '../components/Cover';
import { Modal } from '../components/Modal';
import { api, ApiError, enrichmentCandidateCoverUrl, errorMessage } from '../lib/api';
import {
  ENRICHMENT_TAG_LABELS,
  candidateOptionLabel,
  defaultCoverSelection,
  defaultTagSelection,
  editorEnrichmentActionLabel,
  enrichmentActionsLabel,
  formatEnrichmentValue,
  offeredTagFields,
  safeExternalUrl,
} from '../lib/enrichment';

// candidateOptionLabel используется для подписи доступного варианта.
import { formatDuration } from '../lib/format';
import type {
  EnrichmentCandidate,
  EnrichmentProposal,
  EnrichmentTagField,
  Track,
  TrackEnrichmentInfo,
} from '../lib/types';

export type EnrichmentSurfaceStatus =
  | 'loading'
  | 'proposal'
  | 'searching'
  | 'no_match'
  | 'unavailable'
  | 'disabled'
  | 'complete'
  | 'stale'
  | 'load_error';

export interface EnrichmentResolveInfo {
  kind: 'applied' | 'rejected' | 'stale';
  track: Track | null;
}

export interface UseTrackEnrichmentSessionOptions {
  active: boolean;
  trackId: string | null;
  initialTrack: Track | null;
  initialHasProposal: boolean;
  autoSearch: boolean;
  onResolved: (info: EnrichmentResolveInfo) => void | Promise<void>;
}

export interface TrackEnrichmentSession {
  status: EnrichmentSurfaceStatus;
  loadError: string | null;
  track: Track | null;
  proposal: EnrichmentProposal | null;
  info: TrackEnrichmentInfo | null;
  version: string;
  candidate: EnrichmentCandidate | null;
  candidateIndex: number;
  selectCandidate: (candidateId: string) => void;
  goCandidate: (delta: number) => void;
  offeredFields: EnrichmentTagField[];
  selectedFields: EnrichmentTagField[];
  tagsAllSelected: boolean;
  tagsSomeSelected: boolean;
  tagsRef: RefObject<HTMLInputElement>;
  toggleField: (field: EnrichmentTagField) => void;
  toggleAllTags: () => void;
  hasCandidateCover: boolean;
  coverFailed: boolean;
  coverAvailable: boolean;
  coverSelected: boolean;
  toggleCover: () => void;
  markCoverFailed: (candidateId: string) => void;
  refineOpen: boolean;
  setRefineOpen: (open: boolean) => void;
  refine: { title: string; artist: string; album: string };
  setRefineField: (field: 'title' | 'artist' | 'album', value: string) => void;
  submitRefine: () => void;
  retrySearch: () => void;
  retryLoad: () => void;
  refresh: () => void;
  apply: () => void;
  reject: () => void;
  applying: boolean;
  rejecting: boolean;
  actionError: { kind: 'stale' | 'error' | 'cover'; message: string } | null;
  primaryLabel: string;
  canApply: boolean;
  pending: boolean;
  audioNote: boolean;
}

function isSearchingStatus(status: string | null | undefined): boolean {
  return (
    status === 'queued' ||
    status === 'leased' ||
    status === 'processing' ||
    status === 'staging' ||
    status === 'searching'
  );
}

function makeIdempotencyKey(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID();
    }
  } catch {
    /* fallback ниже */
  }
  return `enrich-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function useTrackEnrichmentSession(
  options: UseTrackEnrichmentSessionOptions,
): TrackEnrichmentSession {
  const { active, trackId, initialTrack, initialHasProposal, autoSearch, onResolved } = options;
  const onResolvedRef = useRef(onResolved);
  onResolvedRef.current = onResolved;

  const activeRef = useRef(false);
  const seqRef = useRef(0);
  const mountedRef = useRef(true);
  const postSearchRef = useRef(false);
  const pendingMutationRef = useRef(false);
  const staleNotifiedRef = useRef(false);
  const refineInitializedRef = useRef(false);
  const lastRefinementRef = useRef<{ title?: string; artist?: string; album?: string }>({});
  const applyKeyRef = useRef<{ signature: string; key: string } | null>(null);
  const selectedCandidateIdRef = useRef<string | null>(null);

  const [status, setStatus] = useState<EnrichmentSurfaceStatus>('loading');
  const [loadError, setLoadError] = useState<string | null>(null);
  const [track, setTrack] = useState<Track | null>(initialTrack);
  const [proposal, setProposal] = useState<EnrichmentProposal | null>(null);
  const [info, setInfo] = useState<TrackEnrichmentInfo | null>(null);
  const [version, setVersion] = useState('');
  const [selectedCandidateId, setSelectedCandidateId] = useState<string | null>(null);
  const [selectedFields, setSelectedFields] = useState<EnrichmentTagField[]>([]);
  const [coverSelected, setCoverSelected] = useState(false);
  const [failedCoverIds, setFailedCoverIds] = useState<Set<string>>(new Set());
  const [refineOpen, setRefineOpen] = useState(false);
  const [refine, setRefine] = useState({ title: '', artist: '', album: '' });
  const [applying, setApplying] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [actionError, setActionError] = useState<TrackEnrichmentSession['actionError']>(null);
  const tagsRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      activeRef.current = false;
      seqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    activeRef.current = active;
    return () => {
      activeRef.current = false;
    };
  }, [active]);

  const candidate = useMemo(() => {
    if (!proposal) return null;
    return (
      proposal.candidates.find((item) => item.id === selectedCandidateId) ??
      proposal.candidates[0] ??
      null
    );
  }, [proposal, selectedCandidateId]);
  const candidateIndex = proposal && candidate
    ? Math.max(0, proposal.candidates.findIndex((item) => item.id === candidate.id))
    : 0;

  useEffect(() => {
    selectedCandidateIdRef.current = selectedCandidateId;
  }, [selectedCandidateId]);

  const offeredFields = useMemo(
    () => (candidate ? offeredTagFields(candidate) : []),
    [candidate],
  );

  const hasCandidateCover = Boolean(candidate?.cover?.available && candidate.cover.previewUrl);
  const coverFailed = Boolean(candidate && hasCandidateCover && failedCoverIds.has(candidate.id));
  const coverAvailable = Boolean(hasCandidateCover && !coverFailed);
  const effectiveCoverSelected = coverSelected && coverAvailable;
  const effectiveSelectedFields = useMemo(
    () => selectedFields.filter((field) => offeredFields.includes(field)),
    [selectedFields, offeredFields],
  );
  const tagsAllSelected =
    offeredFields.length > 0 && effectiveSelectedFields.length === offeredFields.length;
  const tagsSomeSelected = effectiveSelectedFields.length > 0;

  useEffect(() => {
    if (tagsRef.current) {
      tagsRef.current.indeterminate = tagsSomeSelected && !tagsAllSelected;
    }
  }, [tagsSomeSelected, tagsAllSelected]);

  const loadEnrichment = useCallback(
    async (silent = false) => {
      if (!trackId) return;
      const seq = seqRef.current + 1;
      seqRef.current = seq;
      if (!silent) setStatus('loading');
      setLoadError(null);
      try {
        const res = await api.admin.tracks.enrichment.get(trackId);
        if (!activeRef.current || seq !== seqRef.current || !mountedRef.current) return;
        setTrack(res.track);
        setInfo(res.enrichment);
        setVersion(res.version);
        if (res.proposal) {
          setProposal(res.proposal);
          setSelectedCandidateId((current) =>
            res.proposal?.candidates.some((item) => item.id === current)
              ? current
              : (res.proposal?.candidates[0]?.id ?? null),
          );
          setStatus('proposal');
          return;
        }
        setProposal(null);
        if (res.enrichment.complete) {
          setStatus('complete');
          if (!staleNotifiedRef.current) {
            staleNotifiedRef.current = true;
            void onResolvedRef.current({ kind: 'stale', track: res.track });
          }
          return;
        }
        if (isSearchingStatus(res.enrichment.status)) {
          setStatus('searching');
          return;
        }
        if (res.enrichment.status === 'error' || res.enrichment.status === 'deferred') {
          setStatus('unavailable');
          return;
        }
        if (initialHasProposal) {
          setStatus('stale');
          if (!staleNotifiedRef.current) {
            staleNotifiedRef.current = true;
            void onResolvedRef.current({ kind: 'stale', track: res.track });
          }
        } else {
          setStatus('no_match');
        }
        setRefineOpen(true);
      } catch (caught) {
        if (!activeRef.current || seq !== seqRef.current || !mountedRef.current) return;
        setLoadError(errorMessage(caught));
        setStatus('load_error');
      }
    },
    [trackId, initialHasProposal],
  );

  const runSearch = useCallback(
    async (refinement: { title?: string; artist?: string; album?: string } = {}) => {
      if (!trackId || postSearchRef.current) return;
      const seq = seqRef.current + 1;
      seqRef.current = seq;
      postSearchRef.current = true;
      lastRefinementRef.current = { ...refinement };
      setActionError(null);
      setLoadError(null);
      setStatus('searching');
      try {
        const res = await api.admin.tracks.enrichment.search(trackId, refinement);
        if (!activeRef.current || seq !== seqRef.current || !mountedRef.current) return;
        if (res.track) setTrack(res.track);
        if (res.version) setVersion(res.version);
        if (res.proposal) {
          setProposal(res.proposal);
          setSelectedCandidateId(res.proposal.candidates[0]?.id ?? null);
          setStatus('proposal');
        } else {
          setProposal(null);
          setStatus('searching');
        }
      } catch (caught) {
        if (!activeRef.current || seq !== seqRef.current || !mountedRef.current) return;
        if (caught instanceof ApiError) {
          if (caught.code === 'not_available') {
            const refreshed = await api.admin.tracks.enrichment.get(trackId).catch(() => null);
            if (!activeRef.current || seq !== seqRef.current || !mountedRef.current) return;
            if (refreshed) {
              setTrack(refreshed.track);
              setInfo(refreshed.enrichment);
              setVersion(refreshed.version);
              setProposal(refreshed.proposal);
              if (refreshed.enrichment.complete) {
                setStatus('complete');
                if (!staleNotifiedRef.current) {
                  staleNotifiedRef.current = true;
                  void onResolvedRef.current({ kind: 'stale', track: refreshed.track });
                }
                return;
              }
              if (refreshed.proposal) {
                setStatus('proposal');
                return;
              }
            }
          }
          if (caught.code === 'enrichment_disabled') {
            setStatus('disabled');
            return;
          }
        }
        setStatus('unavailable');
      } finally {
        postSearchRef.current = false;
      }
    },
    [trackId],
  );

  // Открытие/смена трека.
  useEffect(() => {
    if (!active || !trackId) {
      return;
    }
    seqRef.current += 1;
    staleNotifiedRef.current = false;
    refineInitializedRef.current = false;
    postSearchRef.current = false;
    pendingMutationRef.current = false;
    applyKeyRef.current = null;
    lastRefinementRef.current = {};
    setTrack(initialTrack);
    setProposal(null);
    setInfo(null);
    setVersion('');
    setSelectedCandidateId(null);
    setSelectedFields([]);
    setCoverSelected(false);
    setFailedCoverIds(new Set());
    setRefine({ title: '', artist: '', album: '' });
    setRefineOpen(false);
    setActionError(null);
    setLoadError(null);
    setApplying(false);
    setRejecting(false);
    if (autoSearch && !initialHasProposal) {
      void runSearch({});
    } else {
      void loadEnrichment(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, trackId, autoSearch, initialHasProposal]);

  // Заполняем поля уточнения из текущего трека один раз; ввод пользователя не трогаем.
  useEffect(() => {
    if (!active || refineInitializedRef.current || !track) return;
    refineInitializedRef.current = true;
    setRefine({
      title: track.title ?? '',
      artist: track.artist ?? '',
      album: track.album ?? '',
    });
  }, [active, track]);

  // Сброс выбора при смене кандидата/предложения.
  useEffect(() => {
    if (!candidate || !proposal) return;
    setSelectedFields(defaultTagSelection(track, candidate));
    setCoverSelected(defaultCoverSelection(track, candidate));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [proposal?.id, candidate?.id]);

  // Опрос состояния, пока открыто окно и идёт поиск.
  useEffect(() => {
    if (!active || !trackId || status !== 'searching') return;
    let cancelled = false;
    let timer: number | null = null;
    const poll = async () => {
      if (cancelled) return;
      try {
        const res = await api.admin.tracks.enrichment.get(trackId);
        if (cancelled || !activeRef.current || !mountedRef.current) return;
        setTrack(res.track);
        setInfo(res.enrichment);
        setVersion(res.version);
        if (res.proposal) {
          setProposal(res.proposal);
          setSelectedCandidateId((current) =>
            res.proposal?.candidates.some((item) => item.id === current)
              ? current
              : (res.proposal?.candidates[0]?.id ?? null),
          );
          setStatus('proposal');
          return;
        }
        if (res.enrichment.complete) {
          setStatus('complete');
          if (!staleNotifiedRef.current) {
            staleNotifiedRef.current = true;
            void onResolvedRef.current({ kind: 'stale', track: res.track });
          }
          return;
        }
        if (isSearchingStatus(res.enrichment.status)) {
          timer = window.setTimeout(() => void poll(), 850);
          return;
        }
        if (res.enrichment.status === 'error' || res.enrichment.status === 'deferred') {
          setStatus('unavailable');
          return;
        }
        setStatus('no_match');
        setRefineOpen(true);
      } catch {
        if (cancelled || !activeRef.current || !mountedRef.current) return;
        setStatus('unavailable');
      }
    };
    timer = window.setTimeout(() => void poll(), 650);
    return () => {
      cancelled = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [active, trackId, status]);

  const clearTransientError = () => {
    setActionError((current) => (current?.kind === 'stale' ? current : null));
  };

  const selectCandidate = (candidateId: string) => {
    if (pendingMutationRef.current || applying || rejecting) return;
    setSelectedCandidateId(candidateId);
    clearTransientError();
  };

  const goCandidate = (delta: number) => {
    if (!proposal || !candidate) return;
    const nextIndex = Math.min(
      proposal.candidates.length - 1,
      Math.max(0, candidateIndex + delta),
    );
    const next = proposal.candidates[nextIndex];
    if (next) selectCandidate(next.id);
  };

  const toggleField = (field: EnrichmentTagField) => {
    if (pendingMutationRef.current || status !== 'proposal') return;
    clearTransientError();
    setSelectedFields((current) =>
      current.includes(field) ? current.filter((item) => item !== field) : [...current, field],
    );
  };

  const toggleAllTags = () => {
    if (pendingMutationRef.current || status !== 'proposal') return;
    clearTransientError();
    if (tagsAllSelected) setSelectedFields([]);
    else setSelectedFields([...offeredFields]);
  };

  const toggleCover = () => {
    if (pendingMutationRef.current || !coverAvailable) return;
    clearTransientError();
    setCoverSelected((value) => !value);
  };

  const markCoverFailed = (candidateId: string) => {
    setFailedCoverIds((current) => {
      const next = new Set(current);
      next.add(candidateId);
      return next;
    });
    if (selectedCandidateIdRef.current === candidateId) setCoverSelected(false);
  };

  const setRefineField = (field: 'title' | 'artist' | 'album', value: string) => {
    setRefine((current) => ({ ...current, [field]: value }));
  };

  const submitRefine = () => {
    if (status === 'searching') return;
    setRefineOpen(true);
    void runSearch({
      title: refine.title,
      artist: refine.artist,
      album: refine.album,
    });
  };

  const retrySearch = () => {
    if (status === 'searching') return;
    void runSearch(lastRefinementRef.current);
  };

  const retryLoad = () => {
    void loadEnrichment(false);
  };

  const refresh = () => {
    setActionError(null);
    void loadEnrichment(false);
  };

  const pending = applying || rejecting;
  const hasTags = effectiveSelectedFields.length > 0;
  const hasCover = effectiveCoverSelected;
  const primaryLabel = hasTags && hasCover
    ? 'Применить'
    : hasCover
      ? 'Установить обложку'
      : hasTags
        ? 'Применить теги'
        : 'Применить';
  const canApply = Boolean(
    status === 'proposal' &&
      candidate &&
      proposal &&
      (hasTags || hasCover) &&
      actionError?.kind !== 'stale' &&
      !pending,
  );

  const scopeLabel = (): string => {
    if (hasTags && hasCover) return 'Не удалось сохранить. Повторить';
    if (hasCover) return 'Не удалось сохранить обложку. Повторить';
    return 'Не удалось сохранить теги. Повторить';
  };

  const reject = () => {
    if (!proposal || pendingMutationRef.current || pending) return;
    const id = trackId;
    if (!id) return;
    pendingMutationRef.current = true;
    setRejecting(true);
    setActionError(null);
    void (async () => {
      try {
        const res = await api.admin.tracks.enrichment.reject(
          id,
          proposal.id,
          proposal.expectedVersion ?? version,
          'all',
        );
        if (!activeRef.current || !mountedRef.current) return;
        const updated = res.track ?? track;
        setProposal(res.proposal);
        if (updated) setTrack(updated);
        await onResolvedRef.current({ kind: 'rejected', track: updated });
      } catch (caught) {
        if (!activeRef.current || !mountedRef.current) return;
        if (caught instanceof ApiError && (caught.code === 'stale_conflict' || caught.code === 'proposal_stale')) {
          if (caught.code === 'proposal_stale') {
            const refreshed = await api.admin.tracks.enrichment.get(id).catch(() => null);
            if (activeRef.current && mountedRef.current && refreshed?.enrichment.complete) {
              setTrack(refreshed.track);
              setInfo(refreshed.enrichment);
              setVersion(refreshed.version);
              setProposal(null);
              setStatus('complete');
              if (!staleNotifiedRef.current) {
                staleNotifiedRef.current = true;
                await onResolvedRef.current({ kind: 'stale', track: refreshed.track });
              }
              return;
            }
          }
          setActionError({ kind: 'stale', message: 'Данные изменились.' });
        } else {
          setActionError({ kind: 'error', message: 'Не удалось сохранить. Повторить' });
        }
      } finally {
        pendingMutationRef.current = false;
        if (mountedRef.current) setRejecting(false);
      }
    })();
  };

  const apply = () => {
    if (!proposal || !candidate || !canApply || pendingMutationRef.current) return;
    const id = trackId;
    if (!id) return;
    const actions: { tags?: { fields: EnrichmentTagField[] }; cover?: true } = {};
    if (hasTags) actions.tags = { fields: [...effectiveSelectedFields] };
    if (hasCover) actions.cover = true;
    if (!actions.tags && !actions.cover) return;
    const expectedVersion = proposal.expectedVersion ?? version;
    const signature = [
      proposal.id,
      candidate.id,
      expectedVersion,
      effectiveSelectedFields.join(','),
      hasCover ? 'cover' : '',
    ].join('|');
    if (applyKeyRef.current?.signature !== signature) {
      applyKeyRef.current = { signature, key: makeIdempotencyKey() };
    }
    const idempotencyKey = applyKeyRef.current.key;
    pendingMutationRef.current = true;
    setApplying(true);
    setActionError(null);
    void (async () => {
      try {
        const res = await api.admin.tracks.enrichment.apply(id, {
          proposalId: proposal.id,
          candidateId: candidate.id,
          expectedVersion,
          actions,
          idempotencyKey,
        });
        if (!activeRef.current || !mountedRef.current) return;
        applyKeyRef.current = null;
        const updated = res.track ?? track;
        if (updated) setTrack(updated);
        setProposal(res.proposal);
        await onResolvedRef.current({ kind: 'applied', track: updated });
      } catch (caught) {
        if (!activeRef.current || !mountedRef.current) return;
        if (caught instanceof ApiError) {
          if (caught.code === 'stale_conflict') {
            setActionError({ kind: 'stale', message: 'Данные изменились.' });
            return;
          }
          if (caught.code === 'proposal_stale' || caught.code === 'not_available') {
            const refreshed = await api.admin.tracks.enrichment.get(id).catch(() => null);
            if (!activeRef.current || !mountedRef.current) return;
            if (refreshed) {
              setTrack(refreshed.track);
              setInfo(refreshed.enrichment);
              setVersion(refreshed.version);
              if (refreshed.enrichment.complete) {
                setProposal(null);
                setStatus('complete');
                if (!staleNotifiedRef.current) {
                  staleNotifiedRef.current = true;
                  void onResolvedRef.current({ kind: 'stale', track: refreshed.track });
                }
                return;
              }
              if (refreshed.proposal) {
                setProposal(refreshed.proposal);
                setVersion(refreshed.version);
                setActionError({ kind: 'stale', message: 'Данные изменились.' });
                return;
              }
            }
            setActionError({ kind: 'stale', message: 'Данные изменились.' });
            return;
          }
          if (caught.code === 'cover_unavailable') {
            markCoverFailed(candidate.id);
            setActionError({ kind: 'cover', message: 'Обложка недоступна.' });
            return;
          }
          setActionError({ kind: 'error', message: scopeLabel() });
          return;
        }
        setActionError({ kind: 'error', message: scopeLabel() });
      } finally {
        pendingMutationRef.current = false;
        if (mountedRef.current) setApplying(false);
      }
    })();
  };

  const audioNote = Boolean(
    info &&
      !info.audioAvailable &&
      info.config.audioRecognitionEnabled &&
      (status === 'searching' || status === 'no_match' || status === 'unavailable'),
  );

  return {
    status,
    loadError,
    track,
    proposal,
    info,
    version,
    candidate,
    candidateIndex,
    selectCandidate,
    goCandidate,
    offeredFields,
    selectedFields: effectiveSelectedFields,
    tagsAllSelected,
    tagsSomeSelected,
    tagsRef,
    toggleField,
    toggleAllTags,
    hasCandidateCover,
    coverFailed,
    coverAvailable,
    coverSelected: effectiveCoverSelected,
    toggleCover,
    markCoverFailed,
    refineOpen,
    setRefineOpen,
    refine,
    setRefineField,
    submitRefine,
    retrySearch,
    retryLoad,
    refresh,
    apply,
    reject,
    applying,
    rejecting,
    actionError,
    primaryLabel,
    canApply,
    pending,
    audioNote,
  };
}

function EnrichmentCover({
  src,
  alt,
  className = '',
  onError,
}: {
  src: string | null;
  alt: string;
  className?: string;
  onError?: () => void;
}) {
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setLoaded(false);
    setFailed(false);
  }, [src]);
  const showImage = Boolean(src) && !failed;
  return (
    <div className={`enrich-cover ${className}`.trim()}>
      {showImage && (
        <img
          key={src ?? 'empty'}
          src={src ?? undefined}
          alt={alt}
          className={loaded ? 'is-loaded' : undefined}
          onLoad={() => setLoaded(true)}
          onError={() => {
            setFailed(true);
            onError?.();
          }}
        />
      )}
      {(!loaded || !showImage) && (
        <Cover src={null} alt="" size="fill" rounded="md" className="enrich-cover__fallback" />
      )}
    </div>
  );
}

function FieldValue({
  value,
  missing,
  changed,
  mobileLabel,
}: {
  value: string;
  missing: boolean;
  changed?: boolean;
  mobileLabel: string;
}) {
  return (
    <div className={`enrich-field-value ${missing ? 'is-missing' : ''} ${changed ? 'is-changed' : ''}`.trim()}>
      <span className="enrich-mobile-label">{mobileLabel}</span>
      <span className="enrich-field-value__text">{value}</span>
    </div>
  );
}

function ComparisonGrid({ session }: { session: TrackEnrichmentSession }) {
  const { track, proposal, candidate, offeredFields, selectedFields } = session;
  if (!track || !proposal || !candidate) return null;
  const active = (field: EnrichmentTagField) => offeredFields.includes(field);
  const selected = (field: EnrichmentTagField) => selectedFields.includes(field);
  const changed = (field: EnrichmentTagField) => Boolean(candidate.changes[field]);
  const currentValue = (field: EnrichmentTagField): string => {
    switch (field) {
      case 'year':
        return formatEnrichmentValue(track.year);
      case 'title':
        return formatEnrichmentValue(track.title);
      case 'artist':
        return formatEnrichmentValue(track.artist);
      case 'album':
        return formatEnrichmentValue(track.album);
      case 'genre':
        return formatEnrichmentValue(track.genre);
    }
  };
  const foundValue = (field: EnrichmentTagField): string => {
    const change = candidate.changes[field];
    const fallback = change?.to ?? candidate.tags[field];
    return formatEnrichmentValue(fallback);
  };
  const rows: Array<{ field: EnrichmentTagField; show: boolean }> = [
    { field: 'title', show: true },
    { field: 'artist', show: true },
    { field: 'album', show: true },
    { field: 'year', show: Boolean(track.year || candidate.tags.year || candidate.changes.year) },
    { field: 'genre', show: Boolean(track.genre || candidate.tags.genre || candidate.changes.genre) },
  ];
  const durationCurrent = track.duration != null ? formatDuration(track.duration) : 'Не указано';
  const durationFound = candidate.duration != null ? formatDuration(candidate.duration) : 'Не указано';
  const durationDiffers =
    track.duration != null &&
    candidate.duration != null &&
    Math.abs(track.duration - candidate.duration) >= 1;

  return (
    <div className="enrich-grid">
      <div className="enrich-grid__label" aria-hidden="true" />
      <div className="enrich-grid__head">Сейчас</div>
      <div className="enrich-grid__head">Найдено</div>

      <div className="enrich-grid__label">
        <span>Обложка</span>
      </div>
      <div className="enrich-grid__cell enrich-grid__cell--cover">
        <span className="enrich-mobile-label">Сейчас</span>
        <EnrichmentCover src={track.coverUrl} alt={`Текущая обложка ${track.title}`} />
      </div>
      <div className="enrich-grid__cell enrich-grid__cell--cover">
        <span className="enrich-mobile-label">Найдено</span>
        {candidate.cover?.previewUrl && candidate.cover.available ? (
          <EnrichmentCover
            src={enrichmentCandidateCoverUrl(track.id, candidate.id)}
            alt={`Найденная обложка ${candidateOptionLabel(candidate)}`}
            onError={() => session.markCoverFailed(candidate.id)}
          />
        ) : (
          <EnrichmentCover src={null} alt="" />
        )}
      </div>

      {rows
        .filter((row) => row.show)
        .map(({ field }) => {
          const fieldActive = active(field);
          const fieldChanged = changed(field);
          const label = ENRICHMENT_TAG_LABELS[field];
          return (
            <FragmentRow key={field}>
              <div className={`enrich-grid__label ${fieldChanged ? 'is-changed' : ''}`.trim()}>
                {fieldActive ? (
                  <label className="enrich-field-check">
                    <input
                      type="checkbox"
                      checked={selected(field)}
                      disabled={session.pending}
                      onChange={() => session.toggleField(field)}
                    />
                    <span>{label}</span>
                  </label>
                ) : (
                  <span className="enrich-field-label">{label}</span>
                )}
                {fieldChanged && (
                  <span className="enrich-change-mark" title="Поле изменится">
                    <PencilLine size={12} aria-hidden="true" />
                    <span className="visually-hidden">Поле изменится</span>
                  </span>
                )}
              </div>
              <div className="enrich-grid__cell">
                <FieldValue
                  value={currentValue(field)}
                  missing={currentValue(field) === 'Не указано'}
                  mobileLabel="Сейчас"
                />
              </div>
              <div className="enrich-grid__cell">
                <FieldValue
                  value={foundValue(field)}
                  missing={foundValue(field) === 'Не указано'}
                  changed={fieldChanged}
                  mobileLabel="Найдено"
                />
              </div>
            </FragmentRow>
          );
        })}

      <div className={`enrich-grid__label ${durationDiffers ? 'is-different' : ''}`.trim()}>
        <span className="enrich-field-label">Длительность</span>
      </div>
      <div className="enrich-grid__cell">
        <FieldValue value={durationCurrent} missing={durationCurrent === 'Не указано'} mobileLabel="Сейчас" />
      </div>
      <div className="enrich-grid__cell">
        <FieldValue
          value={durationFound}
          missing={durationFound === 'Не указано'}
          changed={durationDiffers}
          mobileLabel="Найдено"
        />
      </div>
    </div>
  );
}

function FragmentRow({ children }: { children: ReactNode }) {
  return <>{children}</>;
}

function RefineBlock({ session }: { session: TrackEnrichmentSession }) {
  const searching = session.status === 'searching';
  return (
    <details
      className="enrich-refine"
      open={session.refineOpen}
      onToggle={(event) => session.setRefineOpen(event.currentTarget.open)}
    >
      <summary>Уточнить поиск</summary>
      <div className="enrich-refine__body">
        <div className="enrich-refine__grid">
          <TextField
            label="Название"
            value={session.refine.title}
            onChange={(event) => session.setRefineField('title', event.target.value)}
            disabled={searching || session.pending}
          />
          <TextField
            label="Исполнитель"
            value={session.refine.artist}
            onChange={(event) => session.setRefineField('artist', event.target.value)}
            disabled={searching || session.pending}
          />
          <TextField
            label="Альбом"
            value={session.refine.album}
            onChange={(event) => session.setRefineField('album', event.target.value)}
            disabled={searching || session.pending}
          />
        </div>
        <Button
          variant="secondary"
          size="sm"
          icon={Search}
          onClick={session.submitRefine}
          loading={searching}
          disabled={searching || session.pending}
        >
          Искать
        </Button>
      </div>
    </details>
  );
}

function VariantSwitcher({ session }: { session: TrackEnrichmentSession }) {
  const { proposal, candidate, candidateIndex } = session;
  if (!proposal || !candidate || proposal.candidates.length <= 1) return null;
  const count = proposal.candidates.length;
  return (
    <>
      <div className="enrich-variant-bar">
        <span className="enrich-variant-count" aria-live="polite">
          Вариант {candidateIndex + 1} из {count}
        </span>
        <div className="enrich-variant-nav">
          <IconButton
            icon={ChevronLeft}
            size="sm"
            label="Предыдущий вариант"
            onClick={() => session.goCandidate(-1)}
            disabled={candidateIndex === 0 || session.pending}
          />
          <IconButton
            icon={ChevronRight}
            size="sm"
            label="Следующий вариант"
            onClick={() => session.goCandidate(1)}
            disabled={candidateIndex >= count - 1 || session.pending}
          />
        </div>
      </div>
      <div className="enrich-candidate-summary">
        <div className="enrich-candidate-thumb">
          {candidate.cover?.available && candidate.cover.previewUrl ? (
            <EnrichmentCover
              src={enrichmentCandidateCoverUrl(session.track?.id ?? proposal.trackId, candidate.id)}
              alt=""
              onError={() => session.markCoverFailed(candidate.id)}
            />
          ) : (
            <EnrichmentCover src={null} alt="" />
          )}
        </div>
        <div className="enrich-candidate-text">
          <span className="enrich-candidate-title">
            {candidate.tags.title?.trim() || candidate.releaseTitle?.trim() || 'Без названия'}
          </span>
          <span className="enrich-candidate-meta">
            {[
              candidate.tags.artist?.trim(),
              candidate.tags.album?.trim(),
              candidate.tags.year ?? candidate.releaseYear,
            ]
              .filter((value) => value !== null && value !== undefined && value !== '')
              .join(' · ') || 'Не указано'}
          </span>
          {(candidate.versionLabel || candidate.releaseTitle) && (
            <span className="enrich-candidate-meta">
              {[candidate.versionLabel, candidate.releaseTitle].filter(Boolean).join(' · ')}
            </span>
          )}
        </div>
      </div>
    </>
  );
}

export function EnrichmentDialogBody({ session }: { session: TrackEnrichmentSession }) {
  const { status, proposal, candidate, track } = session;
  if (status === 'loading') {
    return (
      <div className="enrich-state" role="status">
        <Spinner size={16} />
        <span>Загружаем варианты…</span>
      </div>
    );
  }
  if (status === 'load_error') {
    return (
      <div className="enrich-state">
        <p className="enrich-state__text">Не удалось загрузить варианты.</p>
        <Button variant="secondary" size="sm" onClick={session.retryLoad}>
          Повторить
        </Button>
      </div>
    );
  }
  if (status === 'complete') {
    return (
      <div className="enrich-state" role="status">
        <p className="enrich-state__text">Данные уже обновлены</p>
      </div>
    );
  }
  if (status === 'searching') {
    return (
      <div className="enrich-state-stack">
        <div className="enrich-state" role="status" aria-live="polite">
          <Spinner size={16} />
          <span>Ищем…</span>
        </div>
        {session.audioNote && <p className="enrich-note">Распознавание по аудио недоступно</p>}
      </div>
    );
  }
  if (status === 'unavailable') {
    return (
      <div className="enrich-state-stack">
        <div className="enrich-state">
          <p className="enrich-state__text">Источник временно недоступен.</p>
          <Button variant="secondary" size="sm" onClick={session.retrySearch}>
            Повторить
          </Button>
        </div>
        {session.audioNote && <p className="enrich-note">Распознавание по аудио недоступно</p>}
        <RefineBlock session={session} />
      </div>
    );
  }
  if (status === 'disabled') {
    return (
      <div className="enrich-state-stack">
        <div className="enrich-state">
          <p className="enrich-state__text">Поиск тегов и обложек отключён в настройках.</p>
        </div>
        <RefineBlock session={session} />
      </div>
    );
  }
  if (status === 'no_match') {
    return (
      <div className="enrich-state-stack">
        <div className="enrich-state">
          <p className="enrich-state__text">Ничего не найдено</p>
        </div>
        {session.audioNote && <p className="enrich-note">Распознавание по аудио недоступно</p>}
        <RefineBlock session={session} />
      </div>
    );
  }
  if (status === 'stale' || !proposal || !candidate || !track) {
    return (
      <div className="enrich-state-stack">
        <div className="enrich-state">
          <p className="enrich-state__text">Данные изменились.</p>
          <Button variant="secondary" size="sm" onClick={session.refresh}>
            Обновить
          </Button>
        </div>
        <RefineBlock session={session} />
      </div>
    );
  }

  const reasons = proposal.reasons.slice(0, 2);
  const releaseUrl = safeExternalUrl(proposal.releaseUrl);
  return (
    <div className="enrich-dialog">
      <VariantSwitcher session={session} />

      <div className="enrich-options" role="group" aria-label="Что применить">
        {session.offeredFields.length > 0 && (
          <label className="enrich-option">
            <input
              ref={session.tagsRef}
              type="checkbox"
              checked={session.tagsAllSelected}
              disabled={session.pending}
              onChange={session.toggleAllTags}
            />
            <span>Теги</span>
          </label>
        )}
        {(session.hasCandidateCover || session.coverFailed) && (
          <label className={`enrich-option ${session.coverFailed ? 'is-disabled' : ''}`.trim()}>
            <input
              type="checkbox"
              checked={session.coverSelected}
              disabled={!session.coverAvailable || session.pending}
              onChange={session.toggleCover}
            />
            <span>Обложка</span>
            {session.coverFailed && (
              <span className="enrich-option__note">Обложка недоступна</span>
            )}
          </label>
        )}
      </div>

      {session.actionError && (
        <div className="enrich-alert" role="alert">
          <span>{session.actionError.message}</span>
          {session.actionError.kind === 'stale' && (
            <Button variant="secondary" size="sm" onClick={session.refresh}>
              Обновить
            </Button>
          )}
        </div>
      )}

      {(reasons.length > 0 || proposal.sourceLabel || releaseUrl) && (
        <div className="enrich-meta">
          {reasons.length > 0 && (
            <div className="enrich-reasons">
              {reasons.map((reason) => (
                <span key={reason}>{reason}</span>
              ))}
            </div>
          )}
          {(proposal.sourceLabel || releaseUrl) && (
            <div className="enrich-source">
              {proposal.sourceLabel && <span>{proposal.sourceLabel}</span>}
              {releaseUrl && (
                <a href={releaseUrl} target="_blank" rel="noopener noreferrer">
                  Релиз
                  <ExternalLink size={12} aria-hidden="true" />
                </a>
              )}
            </div>
          )}
        </div>
      )}

      <ComparisonGrid session={session} />

      <RefineBlock session={session} />
    </div>
  );
}

export function EnrichmentDialogFooter({
  session,
  onClose,
}: {
  session: TrackEnrichmentSession;
  onClose: () => void;
}) {
  if (session.status !== 'proposal') {
    return (
      <div className="enrich-footer" key="enrich-status-footer">
        <Button
          key="enrich-close-button"
          data-enrich-action="close"
          variant="ghost"
          onClick={onClose}
          disabled={session.pending}
        >
          Закрыть
        </Button>
      </div>
    );
  }
  return (
    <div className="enrich-footer" key="enrich-proposal-footer">
      <Button
        key="enrich-reject-button"
        data-enrich-action="reject"
        variant="ghost"
        onClick={session.reject}
        loading={session.rejecting}
        disabled={session.pending || !session.proposal}
      >
        Оставить как есть
      </Button>
      <Button
        key="enrich-apply-button"
        data-enrich-action="apply"
        variant="primary"
        onClick={session.apply}
        loading={session.applying}
        disabled={!session.canApply}
      >
        {session.primaryLabel}
      </Button>
    </div>
  );
}

/**
 * Не теряет фокус, когда загрузка/поиск сменяет содержимое открытого окна.
 * При переходе к готовому предложению фокус явно уходит на безопасный элемент
 * сравнения (первый доступный checkbox), а не остаётся на кнопке отказа.
 */
export function useEnrichmentModalFocus(active: boolean, status: string) {
  const previousStatus = useRef<string | null>(null);
  useEffect(() => {
    if (!active) {
      previousStatus.current = null;
      return;
    }
    const previous = previousStatus.current;
    previousStatus.current = status;
    const statusChanged = previous !== status;
    const timer = window.setTimeout(() => {
      const panel = document.querySelector<HTMLElement>('.modal__panel');
      if (!panel) return;
      const current = document.activeElement;
      const inside =
        current instanceof HTMLElement &&
        current !== document.body &&
        panel.contains(current) &&
        current.getClientRects().length > 0;
      const onReject =
        current instanceof HTMLElement &&
        current.closest('[data-enrich-action="reject"]') !== null;
      if (status === 'proposal' && statusChanged) {
        const safe =
          panel.querySelector<HTMLElement>(
            '.enrich-dialog .enrich-options input[type="checkbox"]:not([disabled])',
          ) ??
          panel.querySelector<HTMLElement>(
            '.enrich-dialog input[type="checkbox"]:not([disabled])',
          ) ??
          panel.querySelector<HTMLElement>(
            '.enrich-dialog button:not([disabled]), .enrich-dialog input:not([disabled]), .enrich-dialog select:not([disabled])',
          ) ??
          panel;
        try {
          safe.focus();
        } catch {
          /* фокус не критичен для работы окна */
        }
        return;
      }
      if (inside && !onReject) return;
      const target =
        status === 'proposal'
          ? (panel.querySelector<HTMLElement>(
              '.enrich-dialog .enrich-options input[type="checkbox"]:not([disabled])',
            ) ?? panel)
          : (panel.querySelector<HTMLElement>('.modal__footer button:not([disabled])') ?? panel);
      try {
        target.focus();
      } catch {
        /* фокус не критичен для работы окна */
      }
    }, 0);
    return () => window.clearTimeout(timer);
  }, [active, status]);
}

export interface TrackEnrichmentDialogProps {
  open: boolean;
  track: Track | null;
  autoSearch?: boolean;
  onClose: () => void;
  onResolved: (info: EnrichmentResolveInfo) => void | Promise<void>;
  fallbackFocus?: () => HTMLElement | null;
}

export function TrackEnrichmentDialog({
  open,
  track,
  autoSearch = false,
  onClose,
  onResolved,
  fallbackFocus,
}: TrackEnrichmentDialogProps) {
  const session = useTrackEnrichmentSession({
    active: open,
    trackId: track?.id ?? null,
    initialTrack: track,
    initialHasProposal: Boolean(track?.proposal),
    autoSearch,
    onResolved,
  });
  useEnrichmentModalFocus(open && track !== null, session.status);
  const title = 'Теги и обложка';
  return (
    <Modal
      open={open && track !== null}
      onClose={() => {
        if (session.pending) return;
        onClose();
      }}
      title={title}
      size="lg"
      footer={<EnrichmentDialogFooter session={session} onClose={onClose} />}
      fallbackFocus={fallbackFocus}
    >
      <EnrichmentDialogBody session={session} />
    </Modal>
  );
}

export function EnrichmentIcon({ size = 14 }: { size?: number }) {
  return <Tags size={size} aria-hidden="true" />;
}

export function enrichmentButtonLabel(actions: readonly ('tags' | 'cover')[]): string {
  return enrichmentActionsLabel(actions);
}

export function enrichmentEditorLabel(missing: readonly string[], hasProposal: boolean): string {
  return editorEnrichmentActionLabel(missing, hasProposal);
}
