import React from 'react';
import {
  AlertTriangle,
  ListMusic,
  Maximize2,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react';
import { usePlayer } from '../../context/playerContextValue';
import { TrackArtwork } from '../ui/TrackArtwork';
import { PlayerControls } from './PlayerControls';
import { formatSourceTierBadge } from './playerFormatters';

export const PersistentPlayerBar: React.FC = () => {
  const {
    currentTrack,
    playbackState,
    isPlaying,
    isLoading,
    currentTime,
    duration,
    volume,
    muted,
    canSeek,
    restoredFromBackend,
    queue,
    repeatMode,
    shuffleEnabled,
    activeSession,
    selectedSource,
    resolution,
    error,
    queueOpen,
    expandedOpen,
    setQueueOpen,
    setExpandedOpen,
    togglePlayPause,
    stop,
    previousTrack,
    nextTrack,
    seek,
    setVolume,
    toggleMute,
    toggleShuffle,
    cycleRepeatMode,
    clearError,
  } = usePlayer();

  const hasTrack = currentTrack !== null || activeSession !== null;
  const badge = formatSourceTierBadge(selectedSource);
  const cover =
    currentTrack?.hd_cover_url ||
    currentTrack?.cover_url ||
    resolution?.cover_url ||
    null;

  return (
    <footer
      aria-label="Barra persistente do player global"
      className="shrink-0 z-30 bg-[#14171D] border-t border-[#282E3A] px-3.5 py-2"
    >
      {error && (
        <div className="mb-1.5 px-2.5 py-1 rounded bg-[#EF4444]/12 border border-[#EF4444]/35 text-[#FCA5A5] text-[11px] flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 min-w-0">
            <AlertTriangle className="w-3.5 h-3.5 text-[#F87171] shrink-0" />
            <span className="truncate">{error}</span>
          </div>
          <button
            type="button"
            onClick={clearError}
            aria-label="Fechar aviso de erro"
            className="text-[#FCA5A5] hover:text-white shrink-0"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-12 items-center gap-3">
        {/* Left: Cover + Track Info + Source Badge */}
        <div className="md:col-span-4 flex items-center gap-2.5 min-w-0">
          <TrackArtwork
            src={cover}
            alt={currentTrack?.title || 'Capa da faixa'}
            size="md"
          />

          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5 min-w-0">
              <span className="text-xs font-semibold text-[#EEF1F6] truncate">
                {currentTrack?.title ||
                  (hasTrack ? `Faixa #${activeSession?.track_id}` : 'Player Híbrido Global')}
              </span>
              {selectedSource && (
                <span
                  className={`px-1.5 py-0.5 rounded text-[9px] font-mono-tech border shrink-0 ${badge.toneClass}`}
                >
                  {badge.label}
                </span>
              )}
            </div>
            <div className="text-[11px] text-[#9BA6B8] truncate">
              {currentTrack?.artist ||
                (restoredFromBackend
                  ? 'Sessão restaurada do backend (pausada)'
                  : `Estado: ${playbackState}`)}
            </div>
          </div>
        </div>

        {/* Center: Playback Controls + Progress */}
        <div className="md:col-span-5">
          <PlayerControls
            compact
            isPlaying={isPlaying}
            isLoading={isLoading}
            hasTrack={hasTrack}
            currentTime={currentTime}
            duration={duration}
            canSeek={canSeek}
            volume={volume}
            muted={muted}
            shuffleEnabled={shuffleEnabled}
            repeatMode={repeatMode}
            onTogglePlayPause={() => void togglePlayPause()}
            onStop={() => void stop()}
            onPrevious={() => void previousTrack(true)}
            onNext={() => void nextTrack(true)}
            onSeek={seek}
            onVolumeChange={setVolume}
            onToggleMute={toggleMute}
            onToggleShuffle={() => void toggleShuffle()}
            onCycleRepeat={() => void cycleRepeatMode()}
          />
        </div>

        {/* Right: Volume + Queue + Expand */}
        <div className="md:col-span-3 flex items-center justify-end gap-2">
          <div className="hidden sm:flex items-center gap-1.5">
            <button
              type="button"
              onClick={toggleMute}
              aria-label={muted ? 'Ativar som' : 'Silenciar'}
              className="p-1.5 rounded hover:bg-[#232833] text-[#9BA6B8] hover:text-[#EEF1F6]"
            >
              {muted || volume === 0 ? (
                <VolumeX className="w-4 h-4 text-[#F87171]" />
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
              aria-label="Volume global"
              onChange={(e) => setVolume(Number(e.target.value))}
              className="studio-fader w-20 h-1.5"
            />
          </div>

          <button
            type="button"
            onClick={() => setQueueOpen(!queueOpen)}
            aria-label="Abrir fila de reprodução"
            className={`px-2 py-1.5 rounded text-[11px] font-mono-tech border inline-flex items-center gap-1 transition-colors ${
              queueOpen
                ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#58C4EA]'
                : 'bg-[#1C2028] border-[#282E3A] text-[#C5CDD9] hover:text-[#EEF1F6]'
            }`}
          >
            <ListMusic className="w-3.5 h-3.5" />
            <span>{queue.total_items}</span>
          </button>

          <button
            type="button"
            onClick={() => setExpandedOpen(!expandedOpen)}
            aria-label="Expandir player global"
            title="Expandir player"
            className={`p-1.5 rounded border transition-colors ${
              expandedOpen
                ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#58C4EA]'
                : 'bg-[#1C2028] border-[#282E3A] text-[#C5CDD9] hover:text-[#EEF1F6]'
            }`}
          >
            <Maximize2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    </footer>
  );
};
