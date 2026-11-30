import React, { useEffect } from 'react';
import { Activity, AlertTriangle, CheckCircle2, Disc3, ShieldCheck, X } from 'lucide-react';
import { usePlayer } from '../../context/playerContextValue';
import type { QualityPreference } from '../../types/playback';
import { getCamelotColor } from '../../utils/camelot';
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

  if (!expandedOpen) return null;

  const badge = formatSourceTierBadge(selectedSource);
  const cover =
    currentTrack?.hd_cover_url ||
    currentTrack?.cover_url ||
    resolution?.cover_url ||
    'https://placehold.co/160x160/12161F/38BDF8?text=%E2%99%AB';

  return (
    <div
      role="dialog"
      aria-label="Player Híbrido Expandido"
      className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4"
    >
      <div className="w-full max-w-3xl max-h-[90vh] studio-panel-elevated flex flex-col overflow-hidden shadow-2xl">
        <div className="px-4 py-3 border-b border-[#242C3D] bg-[#0E1118] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Disc3 className="w-4 h-4 text-cyan-400" />
            <span className="text-xs font-bold uppercase tracking-wider text-white">
              Player Híbrido Global — Detalhes & Fontes
            </span>
          </div>
          <button
            type="button"
            onClick={() => setExpandedOpen(false)}
            aria-label="Fechar player expandido"
            className="p-1.5 rounded hover:bg-[#1A202C] text-slate-400 hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 overflow-y-auto space-y-4 text-xs">
          {/* Header Track + Artwork */}
          <div className="flex flex-col sm:flex-row gap-4 items-start sm:items-center">
            <img
              src={cover}
              alt={currentTrack?.title || 'Capa da faixa'}
              className="w-28 h-28 rounded-lg object-cover border border-[#242C3D] bg-[#0B0D12] shrink-0"
            />
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`px-2 py-0.5 rounded text-[10px] font-mono-tech border ${badge.toneClass}`}>
                  {badge.label}
                </span>
                <span className="px-2 py-0.5 rounded text-[10px] font-mono-tech bg-[#0B0D12] border border-[#242C3D] text-slate-300 uppercase">
                  ESTADO: {playbackState}
                </span>
                {restoredFromBackend && (
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono-tech bg-amber-500/15 border border-amber-500/35 text-amber-300">
                    Sessão restaurada (clique Play para continuar)
                  </span>
                )}
              </div>

              <h2 className="text-lg font-bold text-white truncate">
                {currentTrack?.title || 'Nenhuma faixa selecionada'}
              </h2>
              <p className="text-sm text-slate-300 truncate">
                {currentTrack?.artist || 'Selecione uma faixa na biblioteca, playlist ou fila'}
                {currentTrack?.album ? ` • ${currentTrack.album}` : ''}
              </p>

              <div className="flex flex-wrap items-center gap-2 pt-1 text-[11px] font-mono-tech text-slate-400">
                {currentTrack?.bpm && <span>{currentTrack.bpm.toFixed(1)} BPM</span>}
                {currentTrack?.camelot_code && (
                  <span
                    className="px-1.5 py-0.5 rounded text-[10px] font-bold text-[#0B0D12]"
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
            <div className="p-2.5 rounded bg-rose-500/10 border border-rose-500/35 text-rose-300 flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* Full Controls */}
          <div className="p-3 rounded bg-[#0E1118] border border-[#1E2634]">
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
              <div className="flex items-center gap-1.5 text-slate-300 font-semibold uppercase text-[11px]">
                <ShieldCheck className="w-4 h-4 text-emerald-400" />
                Fontes Resolvidas pelo Backend ({resolution?.sources.length || 0})
              </div>
              <select
                aria-label="Preferência de qualidade"
                value={preference}
                onChange={(e) => setPreference(e.target.value as QualityPreference)}
                className="px-2 py-1 rounded bg-[#0B0D12] border border-[#242C3D] text-slate-200 font-mono-tech text-[11px]"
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
                        ? 'bg-cyan-500/10 border-cyan-500/40'
                        : 'bg-[#0B0D12] border-[#1A202C]'
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="font-semibold text-white">{src.provider_name}</span>
                        <span className="px-1.5 py-0.5 rounded text-[9px] font-mono-tech bg-[#151A25] border border-[#242C3D] text-slate-300">
                          {src.playback_tier}
                        </span>
                        <span className="text-[10px] font-mono-tech text-slate-400">
                          {src.origin_classification} ({src.quality_evidence_type})
                        </span>
                      </div>
                      <div className="text-[10px] text-slate-400 truncate">
                        {src.reason || src.license_info || src.source_type}
                      </div>
                    </div>

                    {src.playable ? (
                      <button
                        type="button"
                        disabled={isSelected}
                        onClick={() => void switchSource(src.source_id)}
                        className={`px-2.5 py-1 rounded text-[11px] font-semibold shrink-0 inline-flex items-center gap-1 ${
                          isSelected
                            ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/35'
                            : 'bg-cyan-500/20 text-cyan-300 border border-cyan-500/35 hover:bg-cyan-500/30'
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
                      <span className="text-[10px] font-mono-tech text-slate-500 shrink-0">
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
            <div className="p-2.5 rounded bg-[#0B0D12] border border-[#1A202C] space-y-1 text-[10px] font-mono-tech text-slate-400">
              <div className="flex items-center gap-1.5 text-slate-300 font-semibold uppercase">
                <Activity className="w-3.5 h-3.5 text-cyan-400" />
                Diagnóstico do Playback Engine ({diagnostics.architecture_mode})
              </div>
              <div>
                Sessão: {activeSession?.session_id || 'nenhuma'} • Tentativas de recuperação:{' '}
                {activeSession?.recovery_attempts ?? 0}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

