import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  ArrowDownUp,
  Compass,
  Disc3,
  GitCompare,
  Pause,
  Play,
  RefreshCw,
  Search,
  SlidersHorizontal,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { AbComparisonModal } from '../components/AbComparisonModal';
import { RgbWaveformCanvas } from '../components/RgbWaveformCanvas';
import { RotaryControl } from '../components/RotaryControl';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { TrackArtwork } from '../components/ui/TrackArtwork';
import { useDeckTelemetry } from '../stores/deckTelemetryStore';
import type {
  AbComparisonResponse,
  BeatgridData,
  DeckId,
  DeckState,
  DJRecommendation,
  SectionSegment,
  TransitionAnalysisResponse,
  UnifiedTrack,
} from '../types/music';
import {
  areCamelotCompatible,
  formatTimecode,
  getCamelotColor,
  parseJsonSafe,
} from '../utils/camelot';

interface DjModeProViewProps {
  tracks: UnifiedTrack[];
  playlistFilterTracks?: UnifiedTrack[] | null;
  onClearPlaylistFilter?: () => void;
  deckA: DeckState;
  deckB: DeckState;
  crossfader: number;
  onLoadTrack: (deck: DeckId, track: UnifiedTrack, autoPlay?: boolean) => void;
  onTogglePlay: (deck: DeckId) => void;
  onCue: (deck: DeckId) => void;
  onSync: (targetDeck: DeckId) => void;
  onSeek: (deck: DeckId, sec: number) => void;
  onPitchChange: (deck: DeckId, rate: number) => void;
  onTogglePitchRange: (deck: DeckId) => void;
  onToggleKeyLock: (deck: DeckId) => void;
  onEqChange: (deck: DeckId, band: 'low' | 'mid' | 'high', val: number) => void;
  onFilterChange: (deck: DeckId, val: number) => void;
  onHotCueClick: (deck: DeckId, idx: number, shiftKey: boolean) => void;
  onCrossfaderChange: (pos: number) => void;
  onRefreshTracks: () => void;
}

const DeckLedMeter: React.FC<{ deck: DeckId }> = ({ deck }) => {
  const telemetry = useDeckTelemetry(deck);
  const segments = 14;

  const renderBar = (lvl: number, label: string) => {
    const db = lvl > 0.0001 ? 20 * Math.log10(lvl) : -60;
    const activeCount = Math.max(0, Math.min(segments, Math.round(((db + 48) / 48) * segments)));
    return (
      <div className="flex flex-col items-center gap-0.5">
        <div className="flex flex-col-reverse gap-[2px] bg-[#0D0F13] p-1 rounded border border-[#242A36]">
          {Array.from({ length: segments }).map((_, i) => {
            const lit = i < activeCount;
            const colorClass =
              i >= 12
                ? lit
                  ? 'bg-[#EF4444]'
                  : 'bg-[#25181C]'
                : i >= 9
                  ? lit
                    ? 'bg-[#F59E0B]'
                    : 'bg-[#262116]'
                  : lit
                    ? 'bg-[#22C55E]'
                    : 'bg-[#15241D]';
            return <div key={i} className={`w-2.5 h-1.5 rounded-[1px] ${colorClass}`} />;
          })}
        </div>
        <span className="text-[9px] font-mono-tech text-[#6E798C]">{label}</span>
      </div>
    );
  };

  return (
    <div className="flex items-center gap-1">
      {renderBar(telemetry.rmsL, 'L')}
      {renderBar(telemetry.rmsR, 'R')}
    </div>
  );
};

const DeckLiveTimeAndWaveform: React.FC<{
  state: DeckState;
  sections: SectionSegment[];
  beatgrid: BeatgridData | null;
  zoom: number;
  accent: string;
  onZoomChange: (z: number) => void;
  onSeek: (sec: number) => void;
}> = ({ state, sections, beatgrid, zoom, accent, onZoomChange, onSeek }) => {
  const telemetry = useDeckTelemetry(state.deck);
  const trk = state.track;
  const duration =
    telemetry.duration || state.duration || (trk?.duration_ms ? trk.duration_ms / 1000 : 0);
  const currentTime = state.audioUrl ? telemetry.currentTime : 0;
  const remaining = Math.max(0, duration - currentTime);

  return (
    <>
      <div className="flex items-center justify-between text-[11px] font-mono-tech studio-inset px-2.5 py-1">
        <div className="flex items-center gap-2.5 flex-wrap">
          <span className="text-[#EEF1F6]">{formatTimecode(currentTime)}</span>
          <span className="text-[#6E798C]">REM -{formatTimecode(remaining)}</span>
          {trk?.integrated_lufs != null && (
            <span className="text-[10px] text-[#58C4EA]">{trk.integrated_lufs.toFixed(1)} LUFS</span>
          )}
          {trk?.car_audio_score != null && (
            <span className="text-[10px] text-[#4ADE80]">Car {trk.car_audio_score}</span>
          )}
          {trk?.is_preview && <Badge tone="warning">PREVIEW</Badge>}
          {trk?.quality_warning && (
            <Badge tone="danger" title={trk.quality_warning}>
              ALERTA
            </Badge>
          )}
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => onZoomChange(Math.max(1, zoom / 2))}
            className="p-1 rounded hover:bg-[#232833] text-[#9BA6B8] hover:text-[#EEF1F6]"
            title="Zoom Out"
            aria-label={`Diminuir zoom do Deck ${state.deck}`}
          >
            <ZoomOut className="w-3.5 h-3.5" />
          </button>
          <span className="text-[10px] text-[#C5CDD9] w-7 text-center">{zoom}x</span>
          <button
            type="button"
            onClick={() => onZoomChange(Math.min(8, zoom * 2))}
            className="p-1 rounded hover:bg-[#232833] text-[#9BA6B8] hover:text-[#EEF1F6]"
            title="Zoom In"
            aria-label={`Aumentar zoom do Deck ${state.deck}`}
          >
            <ZoomIn className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <RgbWaveformCanvas
        waveform={state.waveform}
        status={state.waveformStatus}
        errorMessage={state.waveformError}
        currentTime={currentTime}
        duration={duration}
        sections={sections}
        beatgrid={beatgrid}
        hotCues={state.hotCues}
        zoom={zoom}
        accentColor={accent}
        onSeek={onSeek}
      />
    </>
  );
};

const DeckPlayButton: React.FC<{
  deck: DeckId;
  disabled: boolean;
  onTogglePlay: (deck: DeckId) => void;
}> = ({ deck, disabled, onTogglePlay }) => {
  const telemetry = useDeckTelemetry(deck);
  const isA = deck === 'A';

  return (
    <button
      type="button"
      onClick={() => onTogglePlay(deck)}
      disabled={disabled}
      className={`flex-1 py-2 rounded font-semibold text-xs flex items-center justify-center gap-1.5 border transition-colors disabled:opacity-40 ${
        telemetry.isPlaying
          ? 'bg-[#22C55E]/16 border-[#22C55E]/60 text-[#4ADE80]'
          : isA
            ? 'bg-[#22A8D8]/16 border-[#22A8D8]/50 text-[#58C4EA] hover:bg-[#22A8D8]/24'
            : 'bg-[#F59E0B]/16 border-[#F59E0B]/50 text-[#FBBF24] hover:bg-[#F59E0B]/24'
      }`}
    >
      {telemetry.isPlaying ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
      {telemetry.isPlaying ? 'PAUSE' : 'PLAY'}
    </button>
  );
};

export const DjModeProView: React.FC<DjModeProViewProps> = ({
  tracks,
  playlistFilterTracks,
  onClearPlaylistFilter,
  deckA,
  deckB,
  crossfader,
  onLoadTrack,
  onTogglePlay,
  onCue,
  onSync,
  onSeek,
  onPitchChange,
  onTogglePitchRange,
  onToggleKeyLock,
  onEqChange,
  onFilterChange,
  onHotCueClick,
  onCrossfaderChange,
  onRefreshTracks,
}) => {
  const [zoomA, setZoomA] = useState(1);
  const [zoomB, setZoomB] = useState(1);
  const [browserSearch, setBrowserSearch] = useState('');
  const [sortBy, setSortBy] = useState<'title' | 'bpm' | 'camelot' | 'energy'>('bpm');
  const [sortAsc, setSortAsc] = useState(true);
  const [activeRecDeck, setActiveRecDeck] = useState<DeckId>('A');
  const [rawTransitionAnalysis, setTransitionAnalysis] =
    useState<TransitionAnalysisResponse | null>(null);
  const [rawRecommendations, setRecommendations] = useState<DJRecommendation[]>([]);
  const [dismissedEqIds, setDismissedEqIds] = useState<Set<string>>(new Set());
  const [abCompare, setAbCompare] = useState<AbComparisonResponse | null>(null);

  const activeTrackForRecs =
    activeRecDeck === 'A' ? deckA.track || deckB.track : deckB.track || deckA.track;
  const sourceTracks =
    playlistFilterTracks && playlistFilterTracks.length > 0 ? playlistFilterTracks : tracks;
  const transitionAnalysis = deckA.track?.id && deckB.track?.id ? rawTransitionAnalysis : null;
  const recommendations = activeTrackForRecs?.id ? rawRecommendations : [];

  useEffect(() => {
    let cancelled = false;
    if (!deckA.track?.id || !deckB.track?.id) return;
    apiClient
      .analyzeDjTransition(deckA.track.id, deckB.track.id, deckA.pitchRate, deckB.pitchRate)
      .then((res) => {
        if (!cancelled) {
          setTransitionAnalysis(res);
          setDismissedEqIds(new Set());
        }
      })
      .catch(() => {
        if (!cancelled) setTransitionAnalysis(null);
      });
    return () => {
      cancelled = true;
    };
  }, [deckA.track?.id, deckB.track?.id, deckA.pitchRate, deckB.pitchRate]);

  useEffect(() => {
    let cancelled = false;
    if (!activeTrackForRecs?.id) return;
    apiClient
      .getNextRecommendations(activeTrackForRecs.id, 6)
      .then((res) => {
        if (!cancelled) setRecommendations(res.recommendations || []);
      })
      .catch(() => {
        if (!cancelled) setRecommendations([]);
      });
    return () => {
      cancelled = true;
    };
  }, [activeTrackForRecs?.id]);

  const filteredTracks = useMemo(() => {
    const q = browserSearch.trim().toLowerCase();
    const list = sourceTracks.filter((t) => {
      if (!q) return true;
      return `${t.title} ${t.artist} ${t.album || ''} ${t.camelot_code || ''} ${t.genres_raw}`
        .toLowerCase()
        .includes(q);
    });

    return [...list].sort((a, b) => {
      let cmp = 0;
      if (sortBy === 'title') cmp = a.title.localeCompare(b.title);
      else if (sortBy === 'bpm') cmp = (a.bpm || 0) - (b.bpm || 0);
      else if (sortBy === 'camelot')
        cmp = (a.camelot_code || '').localeCompare(b.camelot_code || '');
      else if (sortBy === 'energy') cmp = (a.energy || 0) - (b.energy || 0);
      return sortAsc ? cmp : -cmp;
    });
  }, [sourceTracks, browserSearch, sortBy, sortAsc]);

  const toggleSort = (col: 'title' | 'bpm' | 'camelot' | 'energy') => {
    if (sortBy === col) setSortAsc(!sortAsc);
    else {
      setSortBy(col);
      setSortAsc(true);
    }
  };

  const renderDeck = (state: DeckState, zoom: number, setZoom: (z: number) => void) => {
    const isA = state.deck === 'A';
    const accent = isA ? '#22A8D8' : '#F59E0B';
    const trk = state.track;
    const sections = parseJsonSafe<SectionSegment[]>(trk?.sections_json, []);
    const beatgrid = parseJsonSafe<BeatgridData | null>(trk?.beatgrid_json, null);
    const effectiveBpm = trk?.bpm ? (trk.bpm * state.pitchRate).toFixed(1) : '---.-';
    const pitchPct = ((state.pitchRate - 1) * 100).toFixed(2);

    return (
      <div className="studio-panel p-3 flex flex-col gap-2.5 flex-1 min-w-0">
        {/* Deck Header */}
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 min-w-0">
            <div
              className={`w-8 h-8 rounded flex items-center justify-center font-mono-tech font-bold text-sm border shrink-0 ${
                isA
                  ? 'bg-[#22A8D8]/14 border-[#22A8D8]/40 text-[#58C4EA]'
                  : 'bg-[#F59E0B]/14 border-[#F59E0B]/40 text-[#FBBF24]'
              }`}
            >
              {state.deck}
            </div>
            {trk && (
              <TrackArtwork src={trk.hd_cover_url || trk.cover_url} alt={trk.title} size="sm" />
            )}
            <div className="min-w-0">
              <div className="text-sm font-semibold text-[#EEF1F6] truncate">
                {trk ? trk.title : `Deck ${state.deck} — Vazio`}
              </div>
              <div className="text-[11px] text-[#9BA6B8] truncate">
                {trk
                  ? `${trk.artist}${trk.album ? ` • ${trk.album}` : ''}`
                  : 'Selecione uma faixa no Browser abaixo'}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {trk?.camelot_code && (
              <span
                className="px-2 py-0.5 rounded text-[11px] font-mono-tech font-bold text-[#0D0F13]"
                style={{ backgroundColor: getCamelotColor(trk.camelot_code) }}
              >
                {trk.camelot_code}
              </span>
            )}
            <div className="studio-inset px-2 py-1 text-right">
              <div className="text-sm font-mono-tech font-bold text-[#EEF1F6] leading-none">
                {effectiveBpm}
              </div>
              <div className="text-[9px] font-mono-tech text-[#6E798C]">BPM</div>
            </div>
          </div>
        </div>

        {/* Isolated Live Timecode + RGB Waveform */}
        <DeckLiveTimeAndWaveform
          state={state}
          sections={sections}
          beatgrid={beatgrid}
          zoom={zoom}
          accent={accent}
          onZoomChange={setZoom}
          onSeek={(t) => onSeek(state.deck, t)}
        />

        {/* 8 Colored Hot Cues A-H */}
        <div className="grid grid-cols-8 gap-1">
          {state.hotCues.map((cue, idx) => (
            <button
              key={cue.slot}
              type="button"
              onClick={(e) => onHotCueClick(state.deck, idx, e.shiftKey)}
              onContextMenu={(e) => {
                e.preventDefault();
                onHotCueClick(state.deck, idx, true);
              }}
              title={
                cue.timeSec !== null
                  ? `${cue.label} (${formatTimecode(cue.timeSec)}) • Shift+Click/Botão Direito para redefinir`
                  : `Cue ${cue.slot} vazio • Clique para marcar posição atual`
              }
              className="py-1 px-1 rounded border text-[10px] font-mono-tech font-semibold truncate transition-colors"
              style={{
                borderColor: cue.timeSec !== null ? cue.color : '#282E3A',
                backgroundColor: cue.timeSec !== null ? `${cue.color}20` : '#0D0F13',
                color: cue.timeSec !== null ? '#EEF1F6' : '#6E798C',
              }}
            >
              {cue.slot}
              {cue.timeSec !== null ? `:${cue.label.slice(0, 3)}` : ''}
            </button>
          ))}
        </div>

        {/* Tactile Controls Row */}
        <div className="grid grid-cols-12 gap-2 items-center studio-inset p-2.5">
          {/* Transport + Sync */}
          <div className="col-span-12 sm:col-span-4 flex flex-col gap-1.5">
            <div className="flex items-center gap-1.5">
              <DeckPlayButton
                deck={state.deck}
                disabled={!state.audioUrl}
                onTogglePlay={onTogglePlay}
              />
              <button
                type="button"
                onClick={() => onCue(state.deck)}
                disabled={!state.audioUrl}
                className="px-3 py-2 rounded font-mono-tech font-semibold text-xs bg-[#1C2028] border border-[#2D3443] text-[#FBBF24] hover:border-[#F59E0B] disabled:opacity-40"
              >
                CUE
              </button>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => onSync(state.deck)}
                className="flex-1 py-1 rounded font-mono-tech font-semibold text-[11px] bg-[#1C2028] border border-[#2D3443] text-[#58C4EA] hover:border-[#22A8D8]"
                title="Sincronizar BPM com o outro Deck"
              >
                SYNC BPM
              </button>
              <button
                type="button"
                onClick={() => onToggleKeyLock(state.deck)}
                className={`px-2.5 py-1 rounded font-mono-tech font-semibold text-[11px] border ${
                  state.keyLock
                    ? 'bg-[#8B9CF4]/16 border-[#8B9CF4]/45 text-[#B4BFF8]'
                    : 'bg-[#1C2028] border-[#2D3443] text-[#9BA6B8]'
                }`}
                title="Master Tempo / Key Lock"
              >
                MT
              </button>
            </div>
          </div>

          {/* 3-Band EQ + DJ Filter */}
          <div className="col-span-8 sm:col-span-5 flex items-center justify-around">
            <RotaryControl
              label="HIGH"
              value={state.eqHigh}
              min={-24}
              max={6}
              unit="dB"
              accent={accent}
              onChange={(v) => onEqChange(state.deck, 'high', v)}
            />
            <RotaryControl
              label="MID"
              value={state.eqMid}
              min={-24}
              max={6}
              unit="dB"
              accent={accent}
              onChange={(v) => onEqChange(state.deck, 'mid', v)}
            />
            <RotaryControl
              label="LOW"
              value={state.eqLow}
              min={-24}
              max={6}
              unit="dB"
              accent={accent}
              onChange={(v) => onEqChange(state.deck, 'low', v)}
            />
            <RotaryControl
              label="FLTR"
              value={state.filter}
              min={-1}
              max={1}
              step={0.05}
              accent="#8B9CF4"
              onChange={(v) => onFilterChange(state.deck, v)}
            />
          </div>

          {/* Pitch Slider + Isolated VU Meter */}
          <div className="col-span-4 sm:col-span-3 flex items-center justify-end gap-2">
            <div className="flex flex-col items-center gap-1 flex-1">
              <div className="flex items-center justify-between w-full text-[10px] font-mono-tech">
                <button
                  type="button"
                  onClick={() => onTogglePitchRange(state.deck)}
                  className="text-[#9BA6B8] hover:text-[#EEF1F6] underline"
                >
                  ±{Math.round(state.pitchRange * 100)}%
                </button>
                <span className="text-[#C5CDD9]">
                  {Number(pitchPct) > 0 ? `+${pitchPct}%` : `${pitchPct}%`}
                </span>
              </div>
              <input
                type="range"
                aria-label={`Pitch Deck ${state.deck}`}
                min={1 - state.pitchRange}
                max={1 + state.pitchRange}
                step={0.001}
                value={state.pitchRate}
                onChange={(e) => onPitchChange(state.deck, Number(e.target.value))}
                onDoubleClick={() => onPitchChange(state.deck, 1.0)}
                className={`w-full h-1.5 studio-fader ${!isA ? 'studio-fader-amber' : ''}`}
                title="Tempo / Pitch Fader (duplo clique reseta para 0%)"
              />
            </div>
            <DeckLedMeter deck={state.deck} />
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="flex flex-col gap-3">
      {/* Dual Decks A & B */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-3">
        {renderDeck(deckA, zoomA, setZoomA)}
        {renderDeck(deckB, zoomB, setZoomB)}
      </div>

      {/* Crossfader + Next-Track Intelligence */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-3">
        <div className="lg:col-span-4 studio-panel p-3 flex flex-col justify-center gap-2">
          <div className="flex items-center justify-between text-[11px] font-mono-tech">
            <button
              type="button"
              onClick={() => onCrossfaderChange(-1)}
              className="px-2 py-0.5 rounded bg-[#22A8D8]/14 text-[#58C4EA] border border-[#22A8D8]/35 hover:bg-[#22A8D8]/22"
            >
              DECK A
            </button>
            <button
              type="button"
              onClick={() => onCrossfaderChange(0)}
              className="text-[#9BA6B8] hover:text-[#EEF1F6]"
            >
              CROSSFADER ({crossfader === 0 ? 'CENTER' : crossfader.toFixed(2)})
            </button>
            <button
              type="button"
              onClick={() => onCrossfaderChange(1)}
              className="px-2 py-0.5 rounded bg-[#F59E0B]/14 text-[#FBBF24] border border-[#F59E0B]/35 hover:bg-[#F59E0B]/22"
            >
              DECK B
            </button>
          </div>
          <input
            type="range"
            aria-label="Crossfader Deck A para Deck B"
            min={-1}
            max={1}
            step={0.01}
            value={crossfader}
            onChange={(e) => onCrossfaderChange(Number(e.target.value))}
            onDoubleClick={() => onCrossfaderChange(0)}
            className="w-full h-2 studio-fader"
          />
        </div>

        <div className="lg:col-span-8 studio-panel p-3 flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Compass className="w-4 h-4 text-[#4ADE80]" />
              <span className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
                Sugestões Harmônicas & Pontos de Transição
              </span>
            </div>
            <div className="flex items-center gap-1 text-[10px] font-mono-tech">
              <span className="text-[#9BA6B8] mr-1">Base:</span>
              <button
                type="button"
                onClick={() => setActiveRecDeck('A')}
                className={`px-2 py-0.5 rounded border ${
                  activeRecDeck === 'A'
                    ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#58C4EA]'
                    : 'border-[#282E3A] text-[#9BA6B8]'
                }`}
              >
                Deck A
              </button>
              <button
                type="button"
                onClick={() => setActiveRecDeck('B')}
                className={`px-2 py-0.5 rounded border ${
                  activeRecDeck === 'B'
                    ? 'bg-[#F59E0B]/16 border-[#F59E0B]/45 text-[#FBBF24]'
                    : 'border-[#282E3A] text-[#9BA6B8]'
                }`}
              >
                Deck B
              </button>
            </div>
          </div>

          {recommendations.length === 0 ? (
            <div className="text-xs text-[#6E798C] py-1">
              Carregue uma faixa em um Deck para receber recomendações Camelot, delta de BPM e pontos de Mix-Out / Mix-In.
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
              {recommendations.slice(0, 3).map((rec) => {
                const targetTrack = tracks.find((t) => t.id === rec.track_id);
                const sign = rec.bpm_delta_pct > 0 ? '+' : '';
                return (
                  <div
                    key={rec.track_id}
                    className="studio-inset p-2 flex flex-col justify-between gap-1.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="text-xs font-semibold text-[#EEF1F6] truncate">
                          {rec.title}
                        </div>
                        <div className="text-[10px] text-[#9BA6B8] truncate">{rec.artist}</div>
                      </div>
                      <Badge tone={rec.is_harmonic_compatible ? 'success' : 'warning'}>
                        {Math.round(rec.score * 100)}%
                      </Badge>
                    </div>
                    <div className="text-[10px] font-mono-tech text-[#9BA6B8] flex flex-wrap gap-x-2">
                      <span className="text-[#58C4EA]">{rec.camelot_code || '—'}</span>
                      <span>
                        {sign}
                        {rec.bpm_delta_pct.toFixed(1)}% BPM
                      </span>
                      <span className="text-[#6E798C]">
                        Out {rec.transition_points.mix_out_sec.toFixed(0)}s → In{' '}
                        {rec.transition_points.mix_in_sec.toFixed(0)}s
                      </span>
                    </div>
                    {targetTrack && (
                      <div className="flex gap-1 pt-0.5">
                        <button
                          type="button"
                          onClick={() => onLoadTrack('A', targetTrack, false)}
                          className="flex-1 py-0.5 rounded text-[10px] font-mono-tech font-semibold bg-[#22A8D8]/14 text-[#58C4EA] border border-[#22A8D8]/35 hover:bg-[#22A8D8]/22"
                        >
                          Load A
                        </button>
                        <button
                          type="button"
                          onClick={() => onLoadTrack('B', targetTrack, false)}
                          className="flex-1 py-0.5 rounded text-[10px] font-mono-tech font-semibold bg-[#F59E0B]/14 text-[#FBBF24] border border-[#F59E0B]/35 hover:bg-[#F59E0B]/22"
                        >
                          Load B
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* Transition Analysis + Non-Destructive EQ Assist */}
      {transitionAnalysis && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-3">
          <div className="lg:col-span-7 studio-panel p-3 space-y-2 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Activity className="w-4 h-4 text-[#22A8D8]" />
                <span className="font-semibold text-[#EEF1F6] uppercase tracking-wide">
                  Transition Analysis (Deck A ↔ Deck B)
                </span>
                <Badge
                  tone={
                    transitionAnalysis.risk_level === 'LOW'
                      ? 'success'
                      : transitionAnalysis.risk_level === 'MEDIUM'
                        ? 'warning'
                        : 'danger'
                  }
                >
                  RISCO {transitionAnalysis.risk_level}
                </Badge>
              </div>
              {deckA.track?.id && deckB.track?.id && (
                <Button
                  variant="secondary"
                  size="xs"
                  leftIcon={<GitCompare className="w-3.5 h-3.5 text-[#22A8D8]" />}
                  onClick={async () => {
                    const res = await apiClient.compareTracks(deckA.track!.id, deckB.track!.id);
                    setAbCompare(res);
                  }}
                >
                  Comparar Qualidade A/B
                </Button>
              )}
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 font-mono-tech text-[11px]">
              <div className="studio-inset p-2">
                <div className="text-[9px] text-[#6E798C]">DELTA BPM</div>
                <div className="text-[#EEF1F6] font-semibold">
                  {transitionAnalysis.delta_bpm_pct != null
                    ? `${transitionAnalysis.delta_bpm_pct > 0 ? '+' : ''}${transitionAnalysis.delta_bpm_pct}%`
                    : '—'}
                </div>
              </div>
              <div className="studio-inset p-2">
                <div className="text-[9px] text-[#6E798C]">CAMELOT</div>
                <div
                  className={
                    transitionAnalysis.is_harmonic_compatible
                      ? 'text-[#4ADE80] font-semibold'
                      : 'text-[#FBBF24] font-semibold'
                  }
                >
                  {transitionAnalysis.camelot_a || '—'} → {transitionAnalysis.camelot_b || '—'}
                </div>
              </div>
              <div className="studio-inset p-2">
                <div className="text-[9px] text-[#6E798C]">DELTA LUFS</div>
                <div className="text-[#EEF1F6] font-semibold">
                  {transitionAnalysis.delta_lufs != null
                    ? `${transitionAnalysis.delta_lufs > 0 ? '+' : ''}${transitionAnalysis.delta_lufs}`
                    : '—'}
                </div>
              </div>
              <div className="studio-inset p-2">
                <div className="text-[9px] text-[#6E798C]">BASS OVERLAP</div>
                <div className="text-[#EEF1F6] font-semibold">
                  {transitionAnalysis.bass_overlap_score != null
                    ? `${Math.round(transitionAnalysis.bass_overlap_score * 100)}%`
                    : '—'}
                </div>
              </div>
              <div className="studio-inset p-2">
                <div className="text-[9px] text-[#6E798C]">PICO EST. SOMA</div>
                <div className="text-[#EEF1F6] font-semibold">
                  {transitionAnalysis.estimated_combined_peak_dbfs != null
                    ? `${transitionAnalysis.estimated_combined_peak_dbfs} dBFS`
                    : '—'}
                </div>
              </div>
            </div>

            <div className="text-[10px] text-[#9BA6B8]">{transitionAnalysis.clipping_risk_note}</div>
            {transitionAnalysis.alerts.length > 0 && (
              <div className="text-[11px] text-[#FBBF24] space-y-0.5">
                {transitionAnalysis.alerts.map((a, i) => (
                  <div key={i}>• {a}</div>
                ))}
              </div>
            )}
          </div>

          <div className="lg:col-span-5 studio-panel p-3 space-y-2 text-xs">
            <div className="flex items-center gap-2">
              <SlidersHorizontal className="w-4 h-4 text-[#8B9CF4]" />
              <span className="font-semibold text-[#EEF1F6] uppercase tracking-wide">
                EQ Assist (Não-Destrutivo)
              </span>
            </div>
            {transitionAnalysis.eq_suggestions.filter((s) => !dismissedEqIds.has(s.id)).length ===
            0 ? (
              <div className="text-xs text-[#9BA6B8]">
                Nenhuma correção urgente de EQ sugerida para esta transição.
              </div>
            ) : (
              <div className="space-y-1.5">
                {transitionAnalysis.eq_suggestions
                  .filter((s) => !dismissedEqIds.has(s.id))
                  .map((s) => (
                    <div key={s.id} className="studio-inset p-2 space-y-1.5">
                      <div className="text-[11px] text-[#C5CDD9]">{s.reason}</div>
                      <div className="flex gap-1.5">
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => {
                            onEqChange(s.target_deck, s.band, s.suggested_db);
                            setDismissedEqIds((prev) => new Set(prev).add(s.id));
                          }}
                        >
                          Aplicar Deck {s.target_deck} {s.band.toUpperCase()} ({s.suggested_db} dB)
                        </Button>
                        <Button
                          variant="ghost"
                          size="xs"
                          onClick={() => setDismissedEqIds((prev) => new Set(prev).add(s.id))}
                        >
                          Ignorar
                        </Button>
                      </div>
                    </div>
                  ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Collection Browser */}
      <div className="studio-panel p-3 flex flex-col gap-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Disc3 className="w-4 h-4 text-[#22A8D8]" />
            <span className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
              Browser da Coleção ({filteredTracks.length} faixas)
            </span>
          </div>

          <div className="flex items-center gap-2">
            {playlistFilterTracks && playlistFilterTracks.length > 0 && onClearPlaylistFilter && (
              <Button variant="secondary" size="xs" onClick={onClearPlaylistFilter}>
                Filtro Playlist ({playlistFilterTracks.length}) ×
              </Button>
            )}
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-[#6E798C] absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={browserSearch}
                onChange={(e) => setBrowserSearch(e.target.value)}
                placeholder="Filtrar título, artista, Camelot..."
                className="studio-input pl-8 pr-3 py-1.5 text-xs w-64"
              />
            </div>
            <Button
              variant="secondary"
              size="xs"
              onClick={onRefreshTracks}
              title="Atualizar coleção"
              aria-label="Atualizar coleção"
              leftIcon={<RefreshCw className="w-3.5 h-3.5" />}
            >
              Atualizar
            </Button>
          </div>
        </div>

        <div className="overflow-x-auto max-h-[300px] overflow-y-auto border border-[#242A36] rounded">
          <table className="w-full text-left border-collapse">
            <thead className="bg-[#14171D] sticky top-0 z-10 text-[10px] font-mono-tech text-[#9BA6B8] uppercase border-b border-[#282E3A]">
              <tr>
                <th className="py-2 px-2.5">Decks</th>
                <th
                  className="py-2 px-2.5 cursor-pointer hover:text-[#EEF1F6]"
                  onClick={() => toggleSort('title')}
                >
                  <span className="inline-flex items-center gap-1">
                    Faixa <ArrowDownUp className="w-3 h-3" />
                  </span>
                </th>
                <th
                  className="py-2 px-2.5 cursor-pointer hover:text-[#EEF1F6]"
                  onClick={() => toggleSort('bpm')}
                >
                  <span className="inline-flex items-center gap-1">
                    BPM <ArrowDownUp className="w-3 h-3" />
                  </span>
                </th>
                <th
                  className="py-2 px-2.5 cursor-pointer hover:text-[#EEF1F6]"
                  onClick={() => toggleSort('camelot')}
                >
                  <span className="inline-flex items-center gap-1">
                    Camelot <ArrowDownUp className="w-3 h-3" />
                  </span>
                </th>
                <th
                  className="py-2 px-2.5 cursor-pointer hover:text-[#EEF1F6]"
                  onClick={() => toggleSort('energy')}
                >
                  Energia
                </th>
                <th className="py-2 px-2.5">LUFS</th>
                <th className="py-2 px-2.5">Fonte</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1D222D] text-xs">
              {filteredTracks.map((t) => {
                const refKey = activeTrackForRecs?.camelot_code || activeTrackForRecs?.key;
                const compat = refKey
                  ? areCamelotCompatible(refKey, t.camelot_code || t.key)
                  : false;
                const playable = Boolean(t.local_path || t.preview_url);
                const energyPct = t.energy != null ? Math.round(t.energy * 100) : null;
                return (
                  <tr key={t.id} className="hover:bg-[#1C2028] transition-colors">
                    <td className="py-1.5 px-2.5 whitespace-nowrap">
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => onLoadTrack('A', t, true)}
                          disabled={!playable}
                          className="px-2 py-0.5 rounded text-[10px] font-mono-tech font-semibold bg-[#22A8D8]/14 text-[#58C4EA] border border-[#22A8D8]/35 hover:bg-[#22A8D8]/25 disabled:opacity-35"
                        >
                          Load A
                        </button>
                        <button
                          type="button"
                          onClick={() => onLoadTrack('B', t, true)}
                          disabled={!playable}
                          className="px-2 py-0.5 rounded text-[10px] font-mono-tech font-semibold bg-[#F59E0B]/14 text-[#FBBF24] border border-[#F59E0B]/35 hover:bg-[#F59E0B]/25 disabled:opacity-35"
                        >
                          Load B
                        </button>
                      </div>
                    </td>
                    <td className="py-1.5 px-2.5 max-w-[260px]">
                      <div className="flex items-center gap-2">
                        <TrackArtwork
                          src={t.hd_cover_url || t.cover_url}
                          alt={t.title}
                          size="xs"
                        />
                        <div className="min-w-0">
                          <div className="font-medium text-[#EEF1F6] truncate">{t.title}</div>
                          <div className="text-[10px] text-[#9BA6B8] truncate">{t.artist}</div>
                        </div>
                      </div>
                    </td>
                    <td className="py-1.5 px-2.5 font-mono-tech text-[#C5CDD9]">
                      {t.bpm ? t.bpm.toFixed(1) : '—'}
                    </td>
                    <td className="py-1.5 px-2.5">
                      <div className="flex items-center gap-1.5">
                        <span
                          className="px-1.5 py-0.5 rounded text-[10px] font-mono-tech font-bold text-[#0D0F13]"
                          style={{ backgroundColor: getCamelotColor(t.camelot_code) }}
                        >
                          {t.camelot_code || t.key || '—'}
                        </span>
                        {compat && (
                          <span
                            className="text-[9px] font-mono-tech text-[#4ADE80]"
                            title="Compatível com o Deck ativo"
                          >
                            ● HARMONIA
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="py-1.5 px-2.5 font-mono-tech text-[#C5CDD9]">
                      {energyPct != null ? (
                        <div className="flex items-center gap-2">
                          <div className="w-12 h-1.5 bg-[#0D0F13] rounded overflow-hidden border border-[#242A36]">
                            <div
                              className="h-full bg-[#22A8D8]"
                              style={{ width: `${Math.min(100, energyPct)}%` }}
                            />
                          </div>
                          <span>{energyPct}%</span>
                        </div>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="py-1.5 px-2.5 font-mono-tech text-[#9BA6B8]">
                      {t.integrated_lufs != null ? `${t.integrated_lufs.toFixed(1)}` : '—'}
                    </td>
                    <td className="py-1.5 px-2.5 text-[10px] font-mono-tech">
                      {t.local_path ? (
                        <Badge tone="success">LOCAL</Badge>
                      ) : t.preview_url ? (
                        <Badge tone="accent">PREVIEW</Badge>
                      ) : (
                        <Badge tone="neutral">META</Badge>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <AbComparisonModal data={abCompare} onClose={() => setAbCompare(null)} />
    </div>
  );
};
