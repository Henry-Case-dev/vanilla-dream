import { describe, expect, it } from 'vitest';
import { normalizePublicQueue } from '../../src/lib/api';
import {
  buildArtworkDescriptor,
  deckPreviewSide,
  publicSheetLinkGroups,
  stationNeighbors,
} from '../../src/public/player-utils';
import { sheetDragAxis } from '../../src/public/useSheetController';
import { localPlaybackView } from '../../src/public/PlayerPlayback';
import type { AudioApi } from '../../src/lib/audio';
import type { NowStation, NowTrack, PublicOrigin, StationSummary } from '../../src/lib/types';

const origin = (value: string, primary: boolean): PublicOrigin => ({
  id: new URL(value).hostname,
  label: new URL(value).hostname,
  origin: value,
  primary,
  status: 'online',
  checkedAt: null,
  records: [],
  observers: [],
  httpsChecked: false,
  httpsStatusCode: null,
  pageStatusCode: null,
  dnsChecked: false,
  pageChecked: false,
  apiChecked: false,
  connectionChecked: false,
  httpsStatusChecked: false,
  certificateChecked: false,
  connectionStatus: null,
  httpsError: null,
  dnsStatus: 'unknown',
  dnsExpectedIpv4: null,
  pageState: 'unknown',
  apiState: 'unknown',
  certificateExpiresAt: null,
  certificateStatus: null,
  broadcast: null,
});

const summary = (slug: string): StationSummary => ({
  id: `st_${slug}`,
  slug,
  name: slug,
  description: null,
  genre: null,
  streamName: null,
  icon: null,
  color: null,
  visible: true,
  status: 'on_air',
  desired: 'playing',
  listeners: null,
  trackCount: null,
  bytes: null,
  revision: 1,
});

const station = (overrides: Partial<NowStation> = {}): NowStation => ({
  publicOrigins: [origin('https://primary.example', true), origin('https://reserve.example', false)],
  id: 'st_one',
  slug: 'one',
  name: 'One',
  description: null,
  genre: null,
  streamName: null,
  icon: 'Orbit',
  color: '#B9A5E8',
  visible: true,
  status: 'on_air',
  statusLabel: null,
  reason: 'playing',
  desired: 'playing',
  streamUrl: 'https://primary.example/one/radio.mp3',
  m3uUrl: 'https://primary.example/one/radio.m3u',
  plsUrl: 'https://primary.example/one/radio.pls',
  baseUrl: 'https://primary.example',
  bitrate: 128,
  mode: 'playlist',
  programPlaylistId: null,
  effectiveSource: null,
  pendingSource: null,
  override: null,
  repeatGovernedBy: null,
  revision: 1,
  notice: null,
  diagnosticReason: null,
  ...overrides,
});

const track = (overrides: Partial<NowTrack> = {}): NowTrack => ({
  id: 't1',
  title: 'Track',
  artist: 'Artist',
  album: null,
  genre: null,
  year: null,
  coverUrl: '/cover.svg',
  duration: 180,
  startedAt: '2026-12-15T00:00:00Z',
  elapsed: 10,
  progress: 0.05,
  ...overrides,
});

function audio(overrides: Partial<AudioApi> = {}): AudioApi {
  return {
    playing: false,
    busy: false,
    volume: 0.8,
    error: null,
    canPlay: true,
    unavailableReason: null,
    state: 'idle',
    intent: 'idle',
    play: async () => undefined,
    stop: () => undefined,
    cancel: () => undefined,
    reconnect: () => undefined,
    toggle: async () => undefined,
    setVolume: () => undefined,
    ...overrides,
  };
}

describe('experience12 station deck helpers', () => {
  it('uses no arrows/previews for one station, one preview for two and distinct cyclic neighbors for three+', () => {
    const one = stationNeighbors([summary('a')], 'a');
    expect(one.canCycle).toBe(false);
    expect(one.previews).toEqual([]);

    const twoFirst = stationNeighbors([summary('a'), summary('b')], 'a');
    expect(twoFirst.canCycle).toBe(true);
    expect(twoFirst.prev?.slug).toBe('b');
    expect(twoFirst.next?.slug).toBe('b');
    expect(twoFirst.previews).toHaveLength(1);
    expect(twoFirst.previews[0]?.station.slug).toBe('b');
    expect(twoFirst.singleSide).toBe('right');

    const twoSecond = stationNeighbors([summary('a'), summary('b')], 'b');
    expect(twoSecond.previews).toHaveLength(1);
    expect(twoSecond.previews[0]?.station.slug).toBe('a');
    expect(twoSecond.singleSide).toBe('left');
    expect(deckPreviewSide('next')).toBe('right');
    expect(deckPreviewSide('prev')).toBe('left');

    const three = stationNeighbors([summary('a'), summary('b'), summary('c')], 'a');
    expect(three.prev?.slug).toBe('c');
    expect(three.next?.slug).toBe('b');
    expect(three.previews.map((item) => item.station.slug)).toEqual(['c', 'b']);

    const hidden = stationNeighbors([summary('a'), summary('b')], 'hidden');
    expect(hidden.hiddenDirect).toBe(true);
    expect(hidden.prev?.slug).toBe('b');
    expect(hidden.next?.slug).toBe('a');
    expect(hidden.previews).toHaveLength(2);
  });

  it('locks the sheet handle gesture to the dominant axis and ignores horizontal travel', () => {
    expect(sheetDragAxis(0, 0)).toBe('none');
    expect(sheetDragAxis(4, 4)).toBe('none');
    expect(sheetDragAxis(18, 2)).toBe('horizontal');
    expect(sheetDragAxis(-18, 5)).toBe('horizontal');
    expect(sheetDragAxis(3, 18)).toBe('vertical');
    expect(sheetDragAxis(-2, -12)).toBe('vertical');
  });

  it('keys artwork by station, track identity and cover URL, and drops art for stopped stations', () => {
    const base = buildArtworkDescriptor({
      station: station(),
      stationInfo: null,
      slug: 'one',
      track: track(),
      stopped: false,
    });
    const same = buildArtworkDescriptor({
      station: station(),
      stationInfo: null,
      slug: 'one',
      track: track(),
      stopped: false,
    });
    expect(base.key).toBe(same.key);
    expect(base.src).toBe('/cover.svg');

    const newTrack = buildArtworkDescriptor({
      station: station(),
      stationInfo: null,
      slug: 'one',
      track: track({ id: 't2', startedAt: '2026-12-15T00:03:00Z' }),
      stopped: false,
    });
    expect(newTrack.key).not.toBe(base.key);

    const newCover = buildArtworkDescriptor({
      station: station(),
      stationInfo: null,
      slug: 'one',
      track: track({ coverUrl: 'https://reserve.example/cover.svg?v=2' }),
      stopped: false,
    });
    expect(newCover.key).not.toBe(base.key);

    const otherStation = buildArtworkDescriptor({
      station: station({ id: 'st_two', slug: 'two' }),
      stationInfo: null,
      slug: 'two',
      track: track(),
      stopped: false,
    });
    expect(otherStation.key).not.toBe(base.key);

    const stopped = buildArtworkDescriptor({
      station: station({ desired: 'stopped', status: 'off' }),
      stationInfo: null,
      slug: 'one',
      track: track(),
      stopped: true,
    });
    expect(stopped.src).toBeNull();
    expect(stopped.key).not.toBe(base.key);
  });

  it('keeps primary origin first and marks only actual metadata/audio origins without changing roles', () => {
    const idle = publicSheetLinkGroups(station(), 'one', {});
    expect(idle.map((group) => group.role)).toEqual(['primary', 'reserve']);
    expect(idle.every((group) => !group.connected)).toBe(true);

    const metadataReserve = publicSheetLinkGroups(station(), 'one', {
      metadataOrigin: 'https://reserve.example',
      audioOrigin: '',
    });
    expect(metadataReserve.map((group) => group.role)).toEqual(['primary', 'reserve']);
    expect(metadataReserve[0]?.origin?.origin).toBe('https://primary.example');
    expect(metadataReserve[0]?.connected).toBe(false);
    expect(metadataReserve[1]?.connected).toBe(true);
    expect(metadataReserve[0]?.links.map((link) => link.key)).toEqual(['mp3', 'm3u', 'pls', 'player']);
    expect(metadataReserve[1]?.links.find((link) => link.key === 'mp3')?.url).toBe(
      'https://reserve.example/one/radio.mp3',
    );
    expect(metadataReserve[0]?.links.find((link) => link.key === 'player')?.url).toBe(
      'https://primary.example/one/',
    );

    // Метаданные вернулись на primary, а активный аудиопоток ещё идёт с reserve.
    const mixed = publicSheetLinkGroups(station(), 'one', {
      metadataOrigin: 'https://primary.example',
      audioOrigin: 'https://reserve.example',
    });
    expect(mixed[0]?.connected).toBe(true);
    expect(mixed[1]?.connected).toBe(true);
    expect(mixed[0]?.role).toBe('primary');
    expect(mixed[1]?.role).toBe('reserve');
  });
});

describe('experience12 playback labels and queue contract', () => {
  it('labels local listening without confusing server stop and local stop', () => {
    expect(localPlaybackView(audio(), false).actionLabel).toBe('Слушать эфир');
    expect(localPlaybackView(audio({ canPlay: false }), true).actionLabel).toBe('Не в эфире');
    expect(localPlaybackView(audio({ canPlay: false }), true).disabled).toBe(true);
    const playing = localPlaybackView(audio({ playing: true, state: 'playing', intent: 'playing' }), false);
    expect(playing.actionLabel).toBe('Прекратить прослушивание');
    expect(playing.label).toBe('Слушаете эфир');
    const blocked = localPlaybackView(audio({ state: 'blocked', intent: 'wants', error: 'blocked' }), false);
    expect(blocked.actionLabel).toBe('Запустить воспроизведение');
    expect(blocked.showError).toBe(true);
    const off = localPlaybackView(audio({ state: 'station_off', intent: 'wants', canPlay: false }), true);
    expect(off.label).toBe('Ожидание эфира');
    expect(off.actionLabel).toBe('Прекратить прослушивание');
  });

  it('normalizes the public queue contract with positions and stopped state', () => {
    const parsed = normalizePublicQueue({
      queue_revision: 7,
      server_time: '2026-12-15T10:00:00Z',
      stopped: false,
      items: [
        { position: 0, title: 'A', artist: 'X', duration: 120, cover_url: '/a.jpg' },
        { title: 'B', artist: null, duration: null, coverUrl: null },
      ],
    });
    expect(parsed.queueRevision).toBe(7);
    expect(parsed.serverTime).toBe('2026-12-15T10:00:00Z');
    expect(parsed.stopped).toBe(false);
    expect(parsed.items).toEqual([
      { position: 0, title: 'A', artist: 'X', duration: 120, coverUrl: '/a.jpg' },
      { position: 1, title: 'B', artist: null, duration: null, coverUrl: null },
    ]);
    const empty = normalizePublicQueue({ stopped: true, items: [] });
    expect(empty.stopped).toBe(true);
    expect(empty.items).toEqual([]);
  });
});
