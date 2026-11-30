import React from 'react';
import {
  Loader2,
  Pause,
  Play,
  Repeat,
  Repeat1,
  Shuffle,
  SkipBack,
  SkipForward,
  Square,
  Volume2,
  VolumeX,
} from 'lucide-react';
import type { RepeatMode } from '../../types/playback';
import { formatPlaybackTime } from './playerFormatters';

interface PlayerControlsProps {
  compact?: boolean;
  isPlaying: boolean;
  isLoading: boolean;
  hasTrack: boolean;
  currentTime: number;
  duration: number;
  canSeek: boolean;
  volume: number;
  muted: boolean;
  shuffleEnabled: boolean;
  repeatMode: RepeatMode;
  onTogglePlayPause: () => void;
  onStop: () => void;
  onPrevious: () => void;
  onNext: () => void;
  onSeek: (sec: number) => void;
  onVolumeChange: (vol: number) => void;
  onToggleMute: () => void;
  onToggleShuffle: () => void;
  onCycleRepeat: () => void;
}

export const PlayerControls: React.FC<PlayerControlsProps> = ({
  compact = true,
  isPlaying,
  isLoading,
  hasTrack,
  currentTime,
  duration,
  canSeek,
  volume,
  muted,
  shuffleEnabled,
  repeatMode,
  onTogglePlayPause,
  onStop,
  onPrevious,
  onNext,
  onSeek,
  onVolumeChange,
  onToggleMute,
  onToggleShuffle,
  onCycleRepeat,
}) => {
  const safeMax = duration > 0 ? duration : 1;
  const clampedPos = Math.max(0, Math.min(safeMax, currentTime));
  const repeatTitle =
    repeatMode === 'one'
      ? 'Repetir faixa atual (ONE)'
      : repeatMode === 'all'
        ? 'Repetir fila (ALL)'
        : 'Repetição desligada (OFF)';

  return (
    <div className="flex flex-col gap-1.5 w-full">
      <div className="flex items-center justify-center gap-2">
        <button
          type="button"
          onClick={onToggleShuffle}
          aria-label="Alternar aleatório"
          title={shuffleEnabled ? 'Aleatório ligado' : 'Aleatório desligado'}
          className={`p-1.5 rounded border transition-colors ${
            shuffleEnabled
              ? 'bg-cyan-500/20 border-cyan-500/40 text-cyan-300'
              : 'bg-[#0B0D12] border-[#1E2634] text-slate-400 hover:text-white'
          }`}
        >
          <Shuffle className="w-3.5 h-3.5" />
        </button>

        <button
          type="button"
          onClick={onPrevious}
          aria-label="Faixa anterior"
          title="Faixa anterior"
          className="p-1.5 rounded bg-[#0B0D12] border border-[#1E2634] text-slate-300 hover:text-white hover:border-slate-500"
        >
          <SkipBack className="w-4 h-4" />
        </button>

        <button
          type="button"
          onClick={onTogglePlayPause}
          disabled={!hasTrack && !isLoading}
          aria-label={isPlaying ? 'Pausar' : 'Reproduzir'}
          title={isPlaying ? 'Pausar' : 'Reproduzir'}
          className="w-9 h-9 rounded-full bg-cyan-500 hover:bg-cyan-400 disabled:opacity-40 text-[#0B0D12] flex items-center justify-center shadow-[0_0_12px_rgba(56,189,248,0.35)] transition-colors"
        >
          {isLoading ? (
            <Loader2 className="w-4 h-4 animate-spin" />
          ) : isPlaying ? (
            <Pause className="w-4 h-4 fill-current" />
          ) : (
            <Play className="w-4 h-4 fill-current ml-0.5" />
          )}
        </button>

        <button
          type="button"
          onClick={onNext}
          aria-label="Próxima faixa"
          title="Próxima faixa"
          className="p-1.5 rounded bg-[#0B0D12] border border-[#1E2634] text-slate-300 hover:text-white hover:border-slate-500"
        >
          <SkipForward className="w-4 h-4" />
        </button>

        <button
          type="button"
          onClick={onStop}
          disabled={!hasTrack}
          aria-label="Parar reprodução"
          title="Parar reprodução"
          className="p-1.5 rounded bg-[#0B0D12] border border-[#1E2634] text-slate-400 hover:text-rose-300 disabled:opacity-40"
        >
          <Square className="w-3.5 h-3.5" />
        </button>

        <button
          type="button"
          onClick={onCycleRepeat}
          aria-label="Alternar repetição"
          title={repeatTitle}
          className={`p-1.5 rounded border transition-colors ${
            repeatMode !== 'off'
              ? 'bg-cyan-500/20 border-cyan-500/40 text-cyan-300'
              : 'bg-[#0B0D12] border-[#1E2634] text-slate-400 hover:text-white'
          }`}
        >
          {repeatMode === 'one' ? (
            <Repeat1 className="w-3.5 h-3.5" />
          ) : (
            <Repeat className="w-3.5 h-3.5" />
          )}
        </button>

        {!compact && (
          <div className="flex items-center gap-1.5 ml-3">
            <button
              type="button"
              onClick={onToggleMute}
              aria-label={muted ? 'Ativar som' : 'Silenciar'}
              className="p-1 text-slate-400 hover:text-white"
            >
              {muted || volume === 0 ? (
                <VolumeX className="w-4 h-4 text-rose-400" />
              ) : (
                <Volume2 className="w-4 h-4" />
              )}
            </button>
            <input
              type="range"
              min={0}
              max={1}
              step={0.01}
              value={muted ? 0 : volume}
              aria-label="Volume do player"
              onChange={(e) => onVolumeChange(Number(e.target.value))}
              className="studio-fader w-24 h-1.5"
            />
          </div>
        )}
      </div>

      <div className="flex items-center gap-2 text-[10px] font-mono-tech text-slate-400">
        <span className="w-9 text-right">{formatPlaybackTime(currentTime)}</span>
        <input
          type="range"
          min={0}
          max={safeMax}
          step={0.25}
          value={clampedPos}
          disabled={!hasTrack || !canSeek}
          aria-label="Progresso da faixa"
          title={canSeek ? 'Buscar posição na faixa' : 'Seek indisponível para esta origem'}
          onChange={(e) => onSeek(Number(e.target.value))}
          className="studio-fader flex-1 h-1.5 disabled:opacity-45"
        />
        <span className="w-9">{formatPlaybackTime(duration)}</span>
      </div>
    </div>
  );
};

