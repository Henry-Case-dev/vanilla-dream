import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useLive } from './live';
import { platformAllowedOrigins } from './origins';
import {
  PlaybackController,
  type PlaybackAdapter,
  type PlaybackIntent,
  type PlaybackSnapshot,
  type PlaybackState,
} from './player-controller';

const VOLUME_KEY = 'vd-radio-volume';

export type LocalPlaybackState = PlaybackState;

export interface AudioApi {
  /** Локальное прослушивание потока — не влияет на эфир и очередь станции. */
  playing: boolean;
  busy: boolean;
  volume: number;
  error: string | null;
  canPlay: boolean;
  unavailableReason: string | null;
  state: LocalPlaybackState;
  intent: PlaybackIntent;
  play: () => Promise<void>;
  stop: () => void;
  cancel: () => void;
  reconnect: () => void;
  toggle: () => Promise<void>;
  setVolume: (value: number) => void;
}

const AudioContext = createContext<AudioApi | null>(null);

function readVolume(): number {
  try {
    const raw = window.localStorage.getItem(VOLUME_KEY);
    const value = raw === null ? Number.NaN : Number(raw);
    if (Number.isFinite(value) && value >= 0 && value <= 1) return value;
  } catch {
    /* приватный режим */
  }
  return 0.8;
}

const IDLE_SNAPSHOT: PlaybackSnapshot = {
  intent: 'idle',
  state: 'idle',
  error: null,
  attempts: 0,
};

function stationStreamUrls(
  slug: string,
  streamUrlRaw: string,
  origins: Array<{ origin: string }>,
  preferredOrigin: string,
): { streamUrl: string; alternatives: string[] } {
  const resolvedServer = streamUrlRaw
    ? (() => {
        try {
          return new URL(streamUrlRaw, window.location.href).href;
        } catch {
          return '';
        }
      })()
    : '';
  if (!slug) {
    return { streamUrl: resolvedServer, alternatives: [] };
  }
  if (origins.length === 0) {
    return { streamUrl: resolvedServer, alternatives: [] };
  }
  const path = `/${encodeURIComponent(slug)}/radio.mp3`;
  const urls = Array.from(new Set(origins.map((item) => `${item.origin}${path}`)));
  const preferredUrl = preferredOrigin ? `${originWithoutSlash(preferredOrigin)}${path}` : '';
  const primary = (preferredUrl && urls.includes(preferredUrl) ? preferredUrl : '')
    || (resolvedServer && urls.includes(resolvedServer) ? resolvedServer : '')
    || urls[0]
    || resolvedServer;
  const alternatives = urls.filter((url) => url !== primary);
  const serverResolved = resolvedServer && resolvedServer !== primary ? resolvedServer : '';
  if (serverResolved && !alternatives.includes(serverResolved)) alternatives.push(serverResolved);
  return { streamUrl: primary, alternatives };
}

function originWithoutSlash(origin: string): string {
  return origin.endsWith('/') ? origin.slice(0, -1) : origin;
}

export function AudioProvider({ children }: { children: ReactNode }) {
  const { now, setPlaybackOrigin, stationSlug, stationKey, lastWorkingOrigin, notFound, stationForbidden } = useLive();
  const unavailable = notFound || stationForbidden;
  const slug = stationSlug ?? now?.station.slug ?? '';
  const stationOrigins = now?.station.publicOrigins ?? [];
  const allowedOrigins = platformAllowedOrigins(stationOrigins);
  const origins = allowedOrigins.map((origin) => ({ origin }));
  // Предпочтение применяется к новым подключениям. Уже идущий/подключаемый
  // поток остаётся на своём source: PlaybackController.setStation не меняет
  // src при смене streamUrl той же станции.
  const preferredOrigin = lastWorkingOrigin || window.location.origin;

  const resolved = stationStreamUrls(
    slug,
    now?.station.streamUrl ?? '',
    origins,
    preferredOrigin,
  );
  const streamUrl = resolved.streamUrl;
  const alternativesKey = resolved.alternatives.join('|');
  const desired = unavailable ? 'stopped' : (now?.station.desired ?? 'stopped');
  const status = unavailable ? 'unknown' : (now?.station.status ?? 'unknown');
  const unavailableReason = unavailable
    ? stationForbidden
      ? 'Доступ к станции отозван'
      : 'Станция удалена или недоступна'
    : !now
      ? 'Данные станции ещё не получены'
      : !streamUrl
        ? 'Ссылка на поток ещё не получена от сервера'
        : desired !== 'playing'
          ? 'Сначала запустите эфир'
          : null;

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [snapshot, setSnapshot] = useState<PlaybackSnapshot>(IDLE_SNAPSHOT);
  const [volume, setVolumeState] = useState(readVolume);
  const volumeRef = useRef(volume);
  const station = {
    stationKey,
    desired,
    status,
    streamUrl,
    alternatives: resolved.alternatives,
  };
  const stationRef = useRef(station);
  const controllerRef = useRef<PlaybackController | null>(null);
  const previousKeyRef = useRef(stationKey);

  volumeRef.current = volume;
  stationRef.current = station;
  useEffect(() => {
    const confirmed = snapshot.confirmedUrl;
    let origin = '';
    if (confirmed) {
      try {
        origin = new URL(confirmed, window.location.href).origin;
      } catch {
        origin = '';
      }
    }
    setPlaybackOrigin(origin);
  }, [snapshot.confirmedUrl, setPlaybackOrigin]);

  useEffect(() => {
    const element = audioRef.current;
    if (element) element.volume = volume;
    try {
      window.localStorage.setItem(VOLUME_KEY, String(volume));
    } catch {
      /* приватный режим */
    }
  }, [volume]);

  useEffect(() => {
    const element = audioRef.current;
    if (!element) return;
    const adapter: PlaybackAdapter = {
      setSource: (url) => {
        element.src = url;
        element.load();
      },
      play: () => element.play(),
      pause: () => element.pause(),
      reset: () => {
        element.pause();
        element.removeAttribute('src');
        element.load();
      },
      isPlaying: () => !element.paused && !element.ended && element.readyState >= 2,
      currentTime: () => element.currentTime,
    };
    const controller = new PlaybackController({
      adapter,
      getStation: () => stationRef.current,
      resolveSourceUrl: (url) => new URL(url, window.location.href).href,
      onChange: setSnapshot,
    });
    controllerRef.current = controller;
    controller.setStation(stationRef.current);
    controller.start();

    const onOnline = () => controller.accelerate();
    window.addEventListener('online', onOnline);

    return () => {
      window.removeEventListener('online', onOnline);
      controller.destroy();
      controllerRef.current = null;
    };
  }, []);

  // Смена станции: немедленно закрыть старый поток, сохранив намерение слушать.
  useEffect(() => {
    if (previousKeyRef.current === stationKey) return;
    previousKeyRef.current = stationKey;
    controllerRef.current?.switchAway();
  }, [stationKey]);

  useEffect(() => {
    controllerRef.current?.setStation(stationRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stationKey, desired, status, streamUrl, alternativesKey]);

  // Станция удалена или доступ отозван: локальное прослушивание и попытки
  // переподключения должны прекратиться сразу, без ожидания таймера.
  useEffect(() => {
    if (!unavailable) return;
    controllerRef.current?.stop();
  }, [unavailable, stationKey]);

  const play = useCallback(async () => {
    controllerRef.current?.play();
  }, []);

  const stop = useCallback(() => {
    controllerRef.current?.stop();
  }, []);

  const cancel = useCallback(() => {
    controllerRef.current?.cancel();
  }, []);

  const reconnect = useCallback(() => {
    controllerRef.current?.reconnect();
  }, []);

  const toggle = useCallback(async () => {
    if (snapshot.state === 'blocked' || snapshot.state === 'unavailable') {
      reconnect();
      return;
    }
    if (snapshot.intent !== 'idle') {
      stop();
      return;
    }
    await play();
  }, [snapshot.intent, snapshot.state, play, reconnect, stop]);

  const setVolume = useCallback((value: number) => {
    const clamped = Math.min(1, Math.max(0, value));
    setVolumeState(clamped);
  }, []);

  const value = useMemo<AudioApi>(
    () => ({
      playing: snapshot.state === 'playing',
      busy: snapshot.state === 'connecting' || snapshot.state === 'reconnecting',
      volume,
      error: snapshot.error,
      canPlay: Boolean(streamUrl) && desired === 'playing' && !unavailable,
      unavailableReason,
      state: snapshot.state,
      intent: snapshot.intent,
      play,
      stop,
      cancel,
      reconnect,
      toggle,
      setVolume,
    }),
    [
      snapshot.state,
      snapshot.error,
      snapshot.intent,
      volume,
      streamUrl,
      desired,
      unavailable,
      unavailableReason,
      play,
      stop,
      cancel,
      reconnect,
      toggle,
      setVolume,
    ],
  );

  return (
    <AudioContext.Provider value={value}>
      {children}
      <audio
        ref={audioRef}
        data-local-audio="1"
        preload="none"
        onPlaying={(event) => controllerRef.current?.notify('playing', event.currentTarget.currentSrc)}
        onPause={(event) => controllerRef.current?.notify('pause', event.currentTarget.currentSrc)}
        onEnded={(event) => controllerRef.current?.notify('ended', event.currentTarget.currentSrc)}
        onWaiting={(event) => controllerRef.current?.notify('waiting', event.currentTarget.currentSrc)}
        onStalled={(event) => controllerRef.current?.notify('stalled', event.currentTarget.currentSrc)}
        onError={(event) => controllerRef.current?.notify('error', event.currentTarget.currentSrc)}
        onAbort={(event) => controllerRef.current?.notify('abort', event.currentTarget.currentSrc)}
        onEmptied={(event) => controllerRef.current?.notify('emptied', event.currentTarget.currentSrc)}
        onTimeUpdate={(event) => controllerRef.current?.notify('timeupdate', event.currentTarget.currentSrc)}
      />
    </AudioContext.Provider>
  );
}

export function useAudio(): AudioApi {
  const context = useContext(AudioContext);
  if (!context) throw new Error('AudioProvider отсутствует в дереве компонентов');
  return context;
}
