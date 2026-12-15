import { Volume2 } from 'lucide-react';
import type { AudioApi } from '../lib/audio';
import { ProgressBar } from '../components/ui';
import { ArtworkVisual } from './player-artwork';
import { PlaybackIcon, LocalPlaybackButton } from './PlayerPlayback';
import type { LocalPlaybackView } from './PlayerPlayback';
import { PlayerVolume } from './PlayerVolume';
import type { ArtworkDescriptor } from './player-utils';

export interface HeroModel {
  slug: string;
  stationName: string;
  artwork: ArtworkDescriptor;
  title: string;
  subtitle: string;
  progress: number | null;
  localView: LocalPlaybackView;
  audioError: string | null;
  audioHint: string | null;
  stationStopped: boolean;
  unavailable?: boolean;
  loading: boolean;
  error: string | null;
  stale: boolean;
  artValidHelper?: boolean;
}

export function PlayerHeroCard({
  model,
  audio,
  interactive,
  outgoing = false,
}: {
  model: HeroModel;
  audio?: AudioApi;
  interactive: boolean;
  outgoing?: boolean;
}) {
  const showProgress =
    !model.stationStopped && !model.unavailable && model.progress !== null && !model.loading;
  return (
    <article
      className={`player-card ${interactive ? 'public-hero' : ''} ${outgoing ? 'player-card--outgoing' : ''}`.trim()}
      data-station-slug={model.slug}
      aria-hidden={outgoing ? 'true' : undefined}
    >
      <div className={`player-card__cover ${interactive ? 'public-hero__cover' : ''}`.trim()}>
        <ArtworkVisual descriptor={model.artwork} variant="hero" />
      </div>

      <div className={`player-card__info ${interactive ? 'public-hero__info' : ''}`.trim()}>
        <div className="player-card__text">
          <h1
            className={`player-card__title ${interactive ? 'public-hero__title' : ''}`.trim()}
            id={interactive ? 'now-title' : undefined}
            title={model.title}
          >
            {model.title}
          </h1>
          <p
            className={`player-card__artist ${interactive ? 'public-hero__artist' : ''}`.trim()}
            title={model.subtitle}
          >
            {model.subtitle}
          </p>
        </div>

        {showProgress && (
          <div className={`player-card__progress ${interactive ? 'public-hero__progress' : ''}`.trim()}>
            <ProgressBar value={model.progress ?? 0} className="player-progress" label="Прогресс текущего трека" />
          </div>
        )}

        {model.stale && (
          <p className="player-card__stale" role="status">
            Нет связи с сервером — данные могли устареть.
          </p>
        )}

        <div className={`player-card__controls ${interactive ? 'public-hero__controls' : ''}`.trim()}>
          {interactive && audio ? (
            <>
              <LocalPlaybackButton audio={audio} stationStopped={model.stationStopped} />
              <PlayerControlsAudio audio={audio} />
            </>
          ) : (
            <>
              <div className="player-playback">
                <span className="player-card__play-visual" aria-hidden="true">
                  <PlaybackIcon icon={model.localView.icon} />
                </span>
                <div className="public-hero__controls-text">
                  <span className="player-card__controls-title">{model.localView.label}</span>
                </div>
              </div>
              <span className="player-volume__static" aria-hidden="true">
                <Volume2 size={19} />
              </span>
            </>
          )}
        </div>

        {model.localView.showError && model.audioError && (
          <p className="player-card__error" role="alert">
            {model.audioError}
          </p>
        )}
        {model.localView.hint && (
          <p className="player-card__hint">{model.localView.hint}</p>
        )}
      </div>
    </article>
  );
}

function PlayerControlsAudio({ audio }: { audio: AudioApi }) {
  const disabled = !audio.canPlay && audio.intent === 'idle';
  return <PlayerVolume volume={audio.volume} onChange={audio.setVolume} disabled={disabled} />;
}
