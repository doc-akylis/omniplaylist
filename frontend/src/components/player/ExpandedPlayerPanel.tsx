import React, { useEffect } from 'react';
import { Activity, AlertTriangle, CheckCircle2, Disc3, ShieldCheck } from 'lucide-react';
import { usePlayer } from '../../context/playerContextValue';
import type { QualityPreference } from '../../types/playback';
import { getCamelotColor } from '../../utils/camelot';
import { Dialog } from '../ui/Dialog';
import { TrackArtwork } from '../ui/TrackArtwork';
import { PlayerControls } from './PlayerControls';
import { formatSourceTierBadge } from './playerFormatters';

const PREF_LABELS: Record<QualityPreference, string> = {
  lossless_first: 'Lossless Primeiro',
  low_latency: 'Baixa Latência',
  preview_fallback_only: 'Somente Fallback Preview',
};

export const ExpandedPlayerPanel: React.FC = () => {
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
    repeatMode,
    shuffleEnabled,
    activeSession,
    selectedSource,
    resolution,
    diagnostics,
    preference,
    error,
    expandedOpen,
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
    setPreference,
    switchSource,
    refreshDiagnostics,
  } = usePlayer();

  useEffect(() => {
    if (expandedOpen) {
      void refreshDiagnostics();
    }
  }, [expandedOpen, refreshDiagnostics]);

  const badge = formatSourceTierBadge(selectedSource);
  const cover =
    currentTrack?.hd_cover_url ||
    currentTrack?.cover_url ||
    resolution?.cover_url ||
    null;

  return (
    <Dialog
      open={expandedOpen}
      onClose={() => setExpandedOpen(false)}
      title="Player Híbrido Global — Detalhes & Fontes"
      ariaLabel="Player Híbrido Expandido"
      closeLabel="Fechar player expandido"
      icon={<Disc3 className="w-4 h-4 text-[#22A8D8]" />}
      maxWidthClass="max-w-3xl"
    >
      <div className="space-y-4 text-xs">
        {/* Header Track + Artwork */}
        <div className="flex flex-col sm:flex-row gap-4 items-start sm:items-center">
          <TrackArtwork
            src={cover}
            alt={currentTrack?.title || 'Capa da faixa'}
            size="xl"
          />
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`px-2 py-0.5 rounded text-[10px] font-mono-tech border ${badge.toneClass}`}
              >
                {badge.label}
              </span>
              <span className="px-2 py-0.5 rounded text-[10px] font-mono-tech bg-[#0D0F13] border border-[#282E3A] text-[#C5CDD9] uppercase">
                ESTADO: {playbackState}
              </span>
              {restoredFromBackend && (
                <span className="px-2 py-0.5 rounded text-[10px] font-mono-tech bg-[#F59E0B]/15 border border-[#F59E0B]/35 text-[#FBBF24]">
                  Sessão restaurada (clique Play para continuar)
                </span>
              )}
            </div>

            <h2 className="text-lg font-semibold text-[#EEF1F6] truncate">
              {currentTrack?.title || 'Nenhuma faixa selecionada'}
            </h2>
            <p className="text-sm text-[#9BA6B8] truncate">
              {currentTrack?.artist || 'Selecione uma faixa na biblioteca, playlist ou fila'}
              {currentTrack?.album ? ` • ${currentTrack.album}` : ''}
            </p>

            <div className="flex flex-wrap items-center gap-2 pt-1 text-[11px] font-mono-tech text-[#9BA6B8]">
              {currentTrack?.bpm && <span>{currentTrack.bpm.toFixed(1)} BPM</span>}
              {currentTrack?.camelot_code && (
                <span
                  className="px-1.5 py-0.5 rounded text-[10px] font-bold text-[#0D0F13]"
                  style={{ backgroundColor: getCamelotColor(currentTrack.camelot_code) }}
                >
                  {currentTrack.camelot_code}
                </span>
              )}
              {selectedSource?.codec && <span>{selectedSource.codec.toUpperCase()}</span>}
              {selectedSource?.bitrate_kbps && <span>{selectedSource.bitrate_kbps} kbps</span>}
              {selectedSource?.sample_rate_hz && <span>{selectedSource.sample_rate_hz} Hz</span>}
              {selectedSource && (
                <span>Range: {selectedSource.range_support.toUpperCase()}</span>
              )}
            </div>
          </div>
        </div>

        {error && (
          <div className="p-2.5 rounded bg-[#EF4444]/10 border border-[#EF4444]/35 text-[#FCA5A5] flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* Full Controls */}
        <div className="studio-inset p-3">
          <PlayerControls
            compact={false}
            isPlaying={isPlaying}
            isLoading={isLoading}
            hasTrack={currentTrack !== null || activeSession !== null}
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

        {/* Quality Preference & Resolved Sources */}
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[#C5CDD9] font-semibold uppercase text-[11px]">
              <ShieldCheck className="w-4 h-4 text-[#4ADE80]" />
              Fontes Resolvidas pelo Backend ({resolution?.sources.length || 0})
            </div>
            <select
              aria-label="Preferência de qualidade"
              value={preference}
              onChange={(e) => setPreference(e.target.value as QualityPreference)}
              className="studio-input px-2 py-1 font-mono-tech text-[11px]"
            >
              {(Object.keys(PREF_LABELS) as QualityPreference[]).map((k) => (
                <option key={k} value={k}>
                  {PREF_LABELS[k]}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1.5 max-h-48 overflow-y-auto">
            {(resolution?.sources || []).map((src) => {
              const isSelected = selectedSource?.source_id === src.source_id;
              return (
                <div
                  key={src.source_id}
                  className={`p-2 rounded border flex items-center justify-between gap-2 ${
                    isSelected
                      ? 'bg-[#22A8D8]/10 border-[#22A8D8]/40'
                      : 'bg-[#0D0F13] border-[#242A36]'
                  }`}
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span className="font-semibold text-[#EEF1F6]">{src.provider_name}</span>
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-mono-tech bg-[#1C2028] border border-[#282E3A] text-[#C5CDD9]">
                        {src.playback_tier}
                      </span>
                      <span className="text-[10px] font-mono-tech text-[#9BA6B8]">
                        {src.origin_classification} ({src.quality_evidence_type})
                      </span>
                    </div>
                    <div className="text-[10px] text-[#6E798C] truncate">
                      {src.reason || src.license_info || src.source_type}
                    </div>
                  </div>

                  {src.playable ? (
                    <button
                      type="button"
                      disabled={isSelected}
                      onClick={() => void switchSource(src.source_id)}
                      className={`px-2.5 py-1 rounded text-[11px] font-semibold shrink-0 inline-flex items-center gap-1 border ${
                        isSelected
                          ? 'bg-[#22C55E]/15 text-[#4ADE80] border-[#22C55E]/35'
                          : 'bg-[#22A8D8]/15 text-[#58C4EA] border-[#22A8D8]/35 hover:bg-[#22A8D8]/25'
                      }`}
                    >
                      {isSelected ? (
                        <>
                          <CheckCircle2 className="w-3 h-3" /> Ativa
                        </>
                      ) : (
                        'Usar Fonte'
                      )}
                    </button>
                  ) : (
                    <span className="text-[10px] font-mono-tech text-[#6E798C] shrink-0">
                      Não reproduzível
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>

        {/* Compact Backend Session Diagnostics */}
        {diagnostics && (
          <div className="studio-inset p-2.5 space-y-1 text-[10px] font-mono-tech text-[#9BA6B8]">
            <div className="flex items-center gap-1.5 text-[#C5CDD9] font-semibold uppercase">
              <Activity className="w-3.5 h-3.5 text-[#22A8D8]" />
              Diagnóstico do Playback Engine ({diagnostics.architecture_mode})
            </div>
            <div>
              Sessão: {activeSession?.session_id || 'nenhuma'} • Tentativas de recuperação:{' '}
              {activeSession?.recovery_attempts ?? 0}
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
};
