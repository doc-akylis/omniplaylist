import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Cpu,
  Gauge,
  Loader2,
  Pause,
  Play,
  Radio,
  RotateCcw,
  ShieldCheck,
  Square,
  Trash2,
  Volume2,
  VolumeX,
  Waves,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  djAudioEngine,
  type ActiveAudioSourceInfo,
} from '../audio/djAudioEngine';
import {
  computeSixBandEnergies,
  computeWindowedSpectrumDb,
  SIX_BAND_SPECS,
  type DspWindowType,
} from '../audio/fft';
import { AudioQualityPanel } from '../components/AudioQualityPanel';
import { formatPlaybackTime } from '../components/player/playerFormatters';
import { Badge } from '../components/ui/Badge';
import { Button, IconButton } from '../components/ui/Button';
import { TrackArtwork } from '../components/ui/TrackArtwork';
import { usePlayer } from '../context/playerContextValue';
import type { DeckState, QualityReport, UnifiedTrack } from '../types/music';

interface SpectrumInspectorViewProps {
  tracks: UnifiedTrack[];
  deckA: DeckState;
  deckB: DeckState;
  initialTrackId?: number | null;
  onRefreshTracks: () => void;
}

type SpectrumMode = 'fft' | '6band' | 'waterfall';
type AnalysisWindowMode = DspWindowType | 'native';

const FREQ_GRID = [30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];
const DB_GRID = [0, -12, -24, -36, -48, -60, -72, -84, -96];
const CANVAS_HEIGHT = 360;
const SILENCE_RMS_THRESHOLD = 0.0005;

export const SpectrumInspectorView: React.FC<SpectrumInspectorViewProps> = ({
  tracks,
  deckA,
  deckB,
  initialTrackId = null,
  onRefreshTracks,
}) => {
  const player = usePlayer();

  const [mode, setMode] = useState<SpectrumMode>('fft');
  const [windowMode, setWindowMode] = useState<AnalysisWindowMode>('blackman');
  const [manualSelection, setManualSelection] = useState<{
    baseInitialId: number | null;
    trackId: number;
  } | null>(null);
  const [crosshair, setCrosshair] = useState<{
    x: number;
    y: number;
    hz: number;
    db: number;
  } | null>(null);
  const [meters, setMeters] = useState({
    rmsL: 0,
    rmsR: 0,
    correlation: 1.0,
    stereoWidth: 0.0,
  });
  const [engineSource, setEngineSource] = useState<ActiveAudioSourceInfo>(() =>
    djAudioEngine.getActiveAudioSourceInfo(),
  );
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [qualityReport, setQualityReport] = useState<QualityReport | null>(null);
  const [loadingQuality, setLoadingQuality] = useState(false);
  const [canvasWidth, setCanvasWidth] = useState(860);

  const canvasWrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const peakHoldRef = useRef<Float32Array | null>(null);
  const waterfallCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const crosshairRef = useRef(crosshair);

  useEffect(() => {
    crosshairRef.current = crosshair;
  }, [crosshair]);

  const effectiveSelectedTrackId =
    manualSelection && manualSelection.baseInitialId === initialTrackId
      ? manualSelection.trackId
      : initialTrackId ??
        player.currentTrack?.id ??
        deckA.track?.id ??
        deckB.track?.id ??
        tracks[0]?.id ??
        null;

  const selectedTrack = useMemo(
    () =>
      tracks.find((t) => t.id === effectiveSelectedTrackId) ||
      (player.currentTrack?.id === effectiveSelectedTrackId ? player.currentTrack : null) ||
      deckA.track ||
      deckB.track ||
      tracks[0] ||
      null,
    [tracks, effectiveSelectedTrackId, player.currentTrack, deckA.track, deckB.track],
  );

  const selectTrack = (trackId: number) => {
    setManualSelection({ baseInitialId: initialTrackId, trackId });
  };

  useEffect(() => {
    if (!selectedTrack?.id) return;
    let cancelled = false;
    void apiClient
      .getTrackQuality(selectedTrack.id)
      .then((rep) => {
        if (!cancelled) setQualityReport(rep);
      })
      .catch(() => {
        if (!cancelled) setQualityReport(null);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedTrack?.id, selectedTrack?.quality_analyzed_at]);

  useEffect(() => {
    const wrap = canvasWrapRef.current;
    if (!wrap) return;
    const syncSize = () => {
      const next = Math.max(320, Math.floor(wrap.clientWidth || 860));
      setCanvasWidth((prev) => (prev === next ? prev : next));
    };
    syncSize();
    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(() => syncSize());
      observer.observe(wrap);
      return () => observer.disconnect();
    }
    return undefined;
  }, []);

  const resetPeakHold = () => {
    peakHoldRef.current = null;
  };

  const resetWaterfall = () => {
    const wf = waterfallCanvasRef.current;
    if (wf) {
      const wctx = wf.getContext('2d');
      if (wctx) {
        wctx.fillStyle = '#0D0F13';
        wctx.fillRect(0, 0, wf.width, wf.height);
      }
    }
  };

  useEffect(() => {
    let rafId = 0;
    let lastMeterUpdateMs = 0;

    const renderFrame = (ts: number) => {
      const canvas = canvasRef.current;
      const spec = djAudioEngine.getMasterSpectrumData();
      const sourceNow = djAudioEngine.getActiveAudioSourceInfo();

      if (ts - lastMeterUpdateMs >= 75) {
        lastMeterUpdateMs = ts;
        setEngineSource((prev) =>
          prev.kind === sourceNow.kind && prev.label === sourceNow.label ? prev : sourceNow,
        );
        if (spec) {
          setMeters({
            rmsL: spec.rmsL,
            rmsR: spec.rmsR,
            correlation: spec.correlation,
            stereoWidth: spec.stereoWidth,
          });
        }
      }

      // Compute active spectrum using real mathematical windowing when 'hann' or 'blackman' is chosen
      let activeDb: Float32Array | null = null;
      let activeSampleRate = spec?.sampleRate || 44100;
      let activeFftSize = spec?.fftSize || 8192;

      if (windowMode === 'hann' || windowMode === 'blackman') {
        const td = djAudioEngine.getMasterTimeDomainData();
        if (td) {
          const windowed = computeWindowedSpectrumDb(td.samples, windowMode);
          activeDb = windowed;
          activeSampleRate = td.sampleRate;
          activeFftSize = windowed.length * 2;
        } else if (spec) {
          activeDb = spec.freqDb;
        }
      } else if (spec) {
        activeDb = spec.freqDb;
      }

      if (canvas) {
        const ctx = canvas.getContext('2d');
        if (ctx) {
          const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
          const targetW = Math.round(canvasWidth * dpr);
          const targetH = Math.round(CANVAS_HEIGHT * dpr);
          if (canvas.width !== targetW || canvas.height !== targetH) {
            canvas.width = targetW;
            canvas.height = targetH;
          }

          ctx.save();
          ctx.scale(dpr, dpr);

          const w = canvasWidth;
          const h = CANVAS_HEIGHT;
          const minHz = 25;
          const maxHz = 20000;
          const minDb = -96;
          const maxDb = 0;

          const hzToX = (hz: number) =>
            ((Math.log10(Math.max(minHz, hz)) - Math.log10(minHz)) /
              (Math.log10(maxHz) - Math.log10(minHz))) *
            w;
          const dbToY = (db: number) =>
            ((maxDb - Math.max(minDb, Math.min(maxDb, db))) / (maxDb - minDb)) * h;

          if (mode === 'waterfall') {
            if (
              !waterfallCanvasRef.current ||
              waterfallCanvasRef.current.width !== w ||
              waterfallCanvasRef.current.height !== h
            ) {
              const off = document.createElement('canvas');
              off.width = w;
              off.height = h;
              const octx = off.getContext('2d');
              if (octx) {
                octx.fillStyle = '#0D0F13';
                octx.fillRect(0, 0, w, h);
              }
              waterfallCanvasRef.current = off;
            }

            const wfCanvas = waterfallCanvasRef.current;
            const octx = wfCanvas.getContext('2d');
            const hasLiveSignal =
              spec !== null &&
              (spec.rmsL >= SILENCE_RMS_THRESHOLD || spec.rmsR >= SILENCE_RMS_THRESHOLD);

            if (octx && activeDb && hasLiveSignal) {
              octx.drawImage(wfCanvas, 0, 0, w, h - 2, 0, 2, w, h - 2);
              const binHz = activeSampleRate / activeFftSize;

              for (let x = 0; x < w; x += 2) {
                const hz = minHz * Math.pow(maxHz / minHz, x / w);
                const bin = Math.min(activeDb.length - 1, Math.max(1, Math.round(hz / binHz)));
                const db = activeDb[bin];
                const norm = Math.max(0, Math.min(1, (db - minDb) / (maxDb - minDb)));
                const r = Math.round(Math.min(255, norm * 340));
                const g = Math.round(Math.max(0, Math.min(255, (norm - 0.28) * 300)));
                const b = Math.round(Math.max(24, (1 - Math.abs(norm - 0.32)) * 215));
                octx.fillStyle = `rgb(${r},${g},${b})`;
                octx.fillRect(x, 0, 2, 2);
              }
            }

            ctx.fillStyle = '#0D0F13';
            ctx.fillRect(0, 0, w, h);
            ctx.drawImage(wfCanvas, 0, 0, w, h);

            if (!hasLiveSignal) {
              ctx.fillStyle = 'rgba(13,15,19,0.72)';
              ctx.fillRect(w / 2 - 132, h / 2 - 14, 264, 28);
              ctx.strokeStyle = '#282E3A';
              ctx.strokeRect(w / 2 - 132, h / 2 - 14, 264, 28);
              ctx.fillStyle = '#9BA6B8';
              ctx.font = '11px "JetBrains Mono", monospace';
              ctx.textAlign = 'center';
              ctx.fillText('Waterfall em pausa (sem sinal de áudio)', w / 2, h / 2 + 4);
            }
          } else {
            ctx.fillStyle = '#0D0F13';
            ctx.fillRect(0, 0, w, h);

            // Grid lines (Hz)
            ctx.lineWidth = 1;
            ctx.font = '10px "JetBrains Mono", monospace';
            for (const hz of FREQ_GRID) {
              const x = hzToX(hz);
              ctx.strokeStyle = '#1A1F29';
              ctx.beginPath();
              ctx.moveTo(x, 0);
              ctx.lineTo(x, h);
              ctx.stroke();
              ctx.fillStyle = '#6E798C';
              ctx.textAlign = 'center';
              ctx.fillText(hz >= 1000 ? `${hz / 1000}k` : `${hz}`, x, h - 6);
            }

            // Grid lines (dB)
            for (const db of DB_GRID) {
              const y = dbToY(db);
              ctx.strokeStyle = db === 0 ? '#343C4C' : '#1A1F29';
              ctx.beginPath();
              ctx.moveTo(0, y);
              ctx.lineTo(w, y);
              ctx.stroke();
              if (db < 0 && db > -96) {
                ctx.fillStyle = '#6E798C';
                ctx.textAlign = 'left';
                ctx.fillText(`${db} dB`, 6, y - 3);
              }
            }

            if (activeDb && mode === 'fft') {
              if (!peakHoldRef.current || peakHoldRef.current.length !== activeDb.length) {
                peakHoldRef.current = new Float32Array(activeDb.length).fill(-100);
              }
              const peakHold = peakHoldRef.current;
              const binHz = activeSampleRate / activeFftSize;

              for (let i = 0; i < activeDb.length; i++) {
                peakHold[i] = Math.max(activeDb[i], peakHold[i] - 0.12);
              }

              // Peak Hold curve
              ctx.strokeStyle = 'rgba(239, 68, 68, 0.85)';
              ctx.lineWidth = 1.25;
              ctx.beginPath();
              for (let x = 0; x < w; x += 2) {
                const hz = minHz * Math.pow(maxHz / minHz, x / w);
                const bin = Math.min(peakHold.length - 1, Math.max(1, Math.round(hz / binHz)));
                const y = dbToY(peakHold[bin]);
                if (x === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
              }
              ctx.stroke();

              // Instant spectrum curve
              ctx.strokeStyle = '#22A8D8';
              ctx.lineWidth = 1.75;
              ctx.beginPath();
              for (let x = 0; x < w; x += 2) {
                const hz = minHz * Math.pow(maxHz / minHz, x / w);
                const bin = Math.min(activeDb.length - 1, Math.max(1, Math.round(hz / binHz)));
                const y = dbToY(activeDb[bin]);
                if (x === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
              }
              ctx.stroke();
              ctx.lineTo(w, h);
              ctx.lineTo(0, h);
              ctx.closePath();
              const grad = ctx.createLinearGradient(0, 0, 0, h);
              grad.addColorStop(0, 'rgba(34, 168, 216, 0.24)');
              grad.addColorStop(1, 'rgba(34, 168, 216, 0.02)');
              ctx.fillStyle = grad;
              ctx.fill();
            } else if (activeDb && mode === '6band') {
              const bands = computeSixBandEnergies(activeDb, activeSampleRate, activeFftSize);
              const colW = (w - 72) / SIX_BAND_SPECS.length;

              bands.forEach((b, idx) => {
                const barMaxH = h - 60;
                const barH = b.normalized * barMaxH;
                const x = 36 + idx * colW + 8;
                const bw = Math.max(16, colW - 16);

                ctx.fillStyle = '#141821';
                ctx.fillRect(x, 22, bw, barMaxH);
                ctx.strokeStyle = '#242A36';
                ctx.strokeRect(x, 22, bw, barMaxH);

                ctx.fillStyle = b.color;
                ctx.fillRect(x, 22 + barMaxH - barH, bw, barH);

                ctx.fillStyle = '#EEF1F6';
                ctx.font = '600 10px "JetBrains Mono", monospace';
                ctx.textAlign = 'center';
                ctx.fillText(b.label, x + bw / 2, h - 22);

                ctx.fillStyle = '#9BA6B8';
                ctx.font = '9px "JetBrains Mono", monospace';
                ctx.fillText(`${b.db.toFixed(1)} dB`, x + bw / 2, h - 8);
              });
            }
          }

          // Crosshair Overlay
          const ch = crosshairRef.current;
          if (ch) {
            ctx.strokeStyle = 'rgba(238, 241, 246, 0.3)';
            ctx.setLineDash([4, 4]);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(ch.x, 0);
            ctx.lineTo(ch.x, h);
            ctx.moveTo(0, ch.y);
            ctx.lineTo(w, ch.y);
            ctx.stroke();
            ctx.setLineDash([]);

            const label = `${
              ch.hz >= 1000 ? `${(ch.hz / 1000).toFixed(2)} kHz` : `${Math.round(ch.hz)} Hz`
            } | ${ch.db.toFixed(1)} dB`;
            const boxX = Math.min(w - 154, ch.x + 8);
            const boxY = Math.max(8, ch.y - 24);
            ctx.fillStyle = '#16191F';
            ctx.fillRect(boxX, boxY, 146, 18);
            ctx.strokeStyle = '#343C4C';
            ctx.strokeRect(boxX, boxY, 146, 18);
            ctx.fillStyle = '#58C4EA';
            ctx.font = '10px "JetBrains Mono", monospace';
            ctx.textAlign = 'left';
            ctx.fillText(label, boxX + 5, boxY + 12);
          }

          ctx.restore();
        }
      }

      rafId = requestAnimationFrame(renderFrame);
    };

    rafId = requestAnimationFrame(renderFrame);
    return () => cancelAnimationFrame(rafId);
  }, [mode, windowMode, canvasWidth]);

  const handleMouseMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const x = ((e.clientX - rect.left) / rect.width) * canvasWidth;
    const y = ((e.clientY - rect.top) / rect.height) * CANVAS_HEIGHT;
    const hz = 25 * Math.pow(20000 / 25, x / canvasWidth);
    const db = 0 - (y / CANVAS_HEIGHT) * 96;
    setCrosshair({ x, y, hz, db });
  };

  const runAnalysis = async (kind: 'tech' | 'musical' | 'quality') => {
    if (!selectedTrack?.id) return;
    setBusyAction(kind);
    setStatusMsg(null);
    try {
      if (kind === 'tech') {
        await apiClient.analyzeTechnical(selectedTrack.id, true);
        setStatusMsg('Análise técnica FFmpeg/ffprobe concluída e salva no SQLite.');
      } else if (kind === 'musical') {
        await apiClient.analyzeMusical(selectedTrack.id, true);
        setStatusMsg('Análise musical Librosa concluída e salva no SQLite.');
      } else {
        setLoadingQuality(true);
        const rep = await apiClient.analyzeTrackQuality(selectedTrack.id, true);
        setQualityReport(rep);
        setStatusMsg('Audio Quality Intelligence concluída (Proveniência + Fake Upscale + Car Score).');
      }
      onRefreshTracks();
    } catch (err) {
      setStatusMsg(`Erro: ${(err as Error).message}`);
    } finally {
      setBusyAction(null);
      setLoadingQuality(false);
    }
  };

  // Resolve active live audio source attribution
  const resolvedSource = useMemo(() => {
    if (engineSource.kind === 'global' || (engineSource.kind === 'none' && player.isPlaying)) {
      return {
        kind: 'global' as const,
        badge: 'Global Player',
        track: player.currentTrack,
        detail: player.currentTrack
          ? `${player.currentTrack.title} — ${player.currentTrack.artist}`
          : 'Reprodução global ativa',
      };
    }
    if (engineSource.kind === 'deck_a') {
      return {
        kind: 'deck_a' as const,
        badge: 'Deck A',
        track: deckA.track,
        detail: deckA.track ? `${deckA.track.title} — ${deckA.track.artist}` : 'Deck A ativo',
      };
    }
    if (engineSource.kind === 'deck_b') {
      return {
        kind: 'deck_b' as const,
        badge: 'Deck B',
        track: deckB.track,
        detail: deckB.track ? `${deckB.track.title} — ${deckB.track.artist}` : 'Deck B ativo',
      };
    }
    if (engineSource.kind === 'master_mix') {
      return {
        kind: 'master_mix' as const,
        badge: 'Master Mix (A + B)',
        track: null,
        detail: `${deckA.track?.title || 'Deck A'} + ${deckB.track?.title || 'Deck B'}`,
      };
    }
    if (engineSource.kind === 'preview') {
      return {
        kind: 'preview' as const,
        badge: 'Prévia',
        track: null,
        detail: engineSource.label || 'Prévia externa ativa',
      };
    }
    return {
      kind: 'none' as const,
      badge: 'Sem sinal',
      track: null,
      detail: 'Nenhuma fonte de áudio reproduzindo no barramento master.',
    };
  }, [engineSource, player.isPlaying, player.currentTrack, deckA.track, deckB.track]);

  const isSelectedActiveInGlobal =
    selectedTrack !== null && player.currentTrack?.id === selectedTrack.id;
  const isSelectedPlaying = isSelectedActiveInGlobal && player.isPlaying;
  const hasMismatch =
    resolvedSource.kind !== 'none' &&
    selectedTrack !== null &&
    resolvedSource.track !== null &&
    resolvedSource.track.id !== selectedTrack.id;

  const handleContextualPlayToggle = () => {
    if (!selectedTrack) return;
    if (isSelectedActiveInGlobal) {
      void player.togglePlayPause();
    } else {
      void player.playTrack(selectedTrack.id, { trackHint: selectedTrack });
    }
  };

  const dbL = meters.rmsL > 0.0001 ? Math.max(-60, 20 * Math.log10(meters.rmsL)) : -60;
  const dbR = meters.rmsR > 0.0001 ? Math.max(-60, 20 * Math.log10(meters.rmsR)) : -60;
  const seekMax = isSelectedActiveInGlobal && player.duration > 0 ? player.duration : 1;
  const seekVal = isSelectedActiveInGlobal
    ? Math.max(0, Math.min(seekMax, player.currentTime))
    : 0;

  return (
    <div className="flex flex-col gap-3">
      {/* Contextual Playback + Signal Source Strip */}
      <div className="studio-panel p-3 flex flex-col gap-2.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Selected Track & Contextual Play Controls */}
          <div className="flex items-center gap-2.5 min-w-0 flex-1">
            <TrackArtwork
              src={selectedTrack?.hd_cover_url || selectedTrack?.cover_url}
              alt={selectedTrack?.title || 'Faixa selecionada'}
              size="md"
            />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-xs font-semibold text-[#EEF1F6] truncate">
                  {selectedTrack ? selectedTrack.title : 'Nenhuma faixa disponível'}
                </span>
                {selectedTrack && (
                  <span className="text-[11px] text-[#9BA6B8] truncate">
                    {selectedTrack.artist}
                  </span>
                )}
              </div>

              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                <Button
                  variant="primary"
                  size="xs"
                  disabled={!selectedTrack || (player.isLoading && isSelectedActiveInGlobal)}
                  onClick={handleContextualPlayToggle}
                  aria-label={
                    isSelectedPlaying
                      ? 'Pausar faixa selecionada'
                      : 'Reproduzir faixa selecionada'
                  }
                  leftIcon={
                    player.isLoading && isSelectedActiveInGlobal ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : isSelectedPlaying ? (
                      <Pause className="w-3.5 h-3.5 fill-current" />
                    ) : (
                      <Play className="w-3.5 h-3.5 fill-current" />
                    )
                  }
                >
                  {isSelectedPlaying
                    ? 'Pausar'
                    : isSelectedActiveInGlobal
                      ? 'Continuar'
                      : 'Reproduzir faixa'}
                </Button>

                <IconButton
                  variant="secondary"
                  size="sm"
                  label="Parar reprodução no inspetor"
                  disabled={!player.currentTrack && !player.activeSession}
                  onClick={() => void player.stop()}
                >
                  <Square className="w-3.5 h-3.5" />
                </IconButton>

                <div className="flex items-center gap-2 flex-1 min-w-[180px] max-w-md">
                  <span className="text-[10px] font-mono-tech text-[#9BA6B8] w-9 text-right">
                    {formatPlaybackTime(seekVal)}
                  </span>
                  <input
                    type="range"
                    min={0}
                    max={seekMax}
                    step={0.25}
                    value={seekVal}
                    disabled={!isSelectedActiveInGlobal || !player.canSeek}
                    aria-label="Posição da faixa no inspetor"
                    onChange={(e) => player.seek(Number(e.target.value))}
                    className="studio-fader flex-1 h-1.5 disabled:opacity-40"
                  />
                  <span className="text-[10px] font-mono-tech text-[#9BA6B8] w-9">
                    {formatPlaybackTime(
                      isSelectedActiveInGlobal
                        ? player.duration
                        : selectedTrack?.duration_ms
                          ? selectedTrack.duration_ms / 1000
                          : 0,
                    )}
                  </span>
                </div>

                <div className="hidden md:flex items-center gap-1.5">
                  <IconButton
                    variant="ghost"
                    size="sm"
                    label={player.muted ? 'Ativar som no inspetor' : 'Silenciar no inspetor'}
                    onClick={player.toggleMute}
                  >
                    {player.muted || player.volume === 0 ? (
                      <VolumeX className="w-3.5 h-3.5 text-[#F87171]" />
                    ) : (
                      <Volume2 className="w-3.5 h-3.5" />
                    )}
                  </IconButton>
                  <input
                    type="range"
                    min={0}
                    max={1}
                    step={0.01}
                    value={player.muted ? 0 : player.volume}
                    aria-label="Volume no inspetor"
                    onChange={(e) => player.setVolume(Number(e.target.value))}
                    className="studio-fader w-20 h-1.5"
                  />
                </div>
              </div>
            </div>
          </div>

          {/* Active Audio Signal Source Badge */}
          <div className="studio-inset px-3 py-2 flex items-center gap-2.5 max-w-sm">
            <Radio
              className={`w-4 h-4 shrink-0 ${
                resolvedSource.kind === 'none' ? 'text-[#6E798C]' : 'text-[#4ADE80]'
              }`}
            />
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <span className="text-[10px] font-mono-tech uppercase text-[#6E798C]">
                  Fonte do sinal ao vivo
                </span>
                <Badge tone={resolvedSource.kind === 'none' ? 'neutral' : 'success'}>
                  {resolvedSource.badge}
                </Badge>
              </div>
              <div className="text-[11px] text-[#C5CDD9] truncate">{resolvedSource.detail}</div>
            </div>
          </div>
        </div>

        {/* Mismatch Warning */}
        {hasMismatch && resolvedSource.track && selectedTrack && (
          <div
            role="alert"
            className="bg-[#F59E0B]/10 border border-[#F59E0B]/30 rounded px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#FCD34D]"
          >
            <div className="flex items-center gap-2 min-w-0">
              <AlertTriangle className="w-4 h-4 shrink-0 text-[#F59E0B]" />
              <span>
                O espectro ao vivo está medindo{' '}
                <strong className="text-[#EEF1F6]">{resolvedSource.track.title}</strong> (
                {resolvedSource.badge}), enquanto a telemetria estática à direita pertence a{' '}
                <strong className="text-[#EEF1F6]">{selectedTrack.title}</strong>.
              </span>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <Button
                variant="secondary"
                size="xs"
                onClick={() => void player.playTrack(selectedTrack.id, { trackHint: selectedTrack })}
              >
                Tocar selecionada
              </Button>
              <Button
                variant="ghost"
                size="xs"
                onClick={() => selectTrack(resolvedSource.track!.id)}
              >
                Inspecionar ativa
              </Button>
            </div>
          </div>
        )}

        {/* Contextual Playback Error */}
        {player.error && (
          <div
            role="alert"
            className="bg-[#EF4444]/10 border border-[#EF4444]/30 rounded px-3 py-1.5 flex items-center justify-between gap-2 text-[11px] text-[#FCA5A5]"
          >
            <span className="truncate">{player.error}</span>
            <button
              type="button"
              onClick={player.clearError}
              aria-label="Fechar erro de reprodução"
              className="text-[#FCA5A5] hover:text-white shrink-0"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Analyzer Mode & DSP Controls */}
      <div className="studio-panel p-2.5 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-[#22A8D8]" />
          <span className="text-xs font-semibold text-[#EEF1F6]">
            Analisador Espectral Master
          </span>
          <Badge tone="neutral">
            {windowMode === 'native' ? 'AnalyserNode 8192' : `DSP FFT 4096 • ${windowMode}`}
          </Badge>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {(['fft', '6band', 'waterfall'] as SpectrumMode[]).map((m) => (
            <Button
              key={m}
              size="xs"
              variant={mode === m ? 'primary' : 'secondary'}
              onClick={() => setMode(m)}
            >
              {m === 'fft' ? 'FFT Analyzer' : m === '6band' ? '6-Band Studio' : 'Waterfall'}
            </Button>
          ))}

          <select
            aria-label="Janela espectral FFT"
            value={windowMode}
            onChange={(e) => {
              setWindowMode(e.target.value as AnalysisWindowMode);
              peakHoldRef.current = null;
            }}
            className="studio-input px-2 py-1 text-xs font-mono-tech"
          >
            <option value="blackman">Janela Blackman (DSP FFT)</option>
            <option value="hann">Janela Hann (DSP FFT)</option>
            <option value="native">Web Audio AnalyserNode</option>
          </select>

          {mode === 'waterfall' ? (
            <Button
              variant="secondary"
              size="xs"
              leftIcon={<Trash2 className="w-3 h-3" />}
              onClick={resetWaterfall}
            >
              Limpar Waterfall
            </Button>
          ) : (
            <Button
              variant="secondary"
              size="xs"
              leftIcon={<RotateCcw className="w-3 h-3" />}
              onClick={resetPeakHold}
            >
              Reset Peak
            </Button>
          )}
        </div>
      </div>

      {/* Main Analyzer + Side Technical Panel */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
        {/* FFT Canvas + Vertical L/R + Correlation */}
        <div className="xl:col-span-8 studio-panel p-3 flex flex-col gap-3">
          <div className="flex gap-3 items-stretch">
            <div ref={canvasWrapRef} className="flex-1 min-w-0">
              <canvas
                ref={canvasRef}
                aria-label="Canvas do analisador espectral"
                onMouseMove={handleMouseMove}
                onMouseLeave={() => setCrosshair(null)}
                style={{ height: `${CANVAS_HEIGHT}px` }}
                className="w-full rounded border border-[#282E3A] cursor-crosshair bg-[#0D0F13] block"
              />
            </div>

            {/* Vertical L/R dB Meters */}
            <div className="w-16 studio-inset p-2 flex flex-col justify-between items-center">
              <span className="text-[10px] font-mono-tech text-[#9BA6B8]">MASTER</span>
              <div className="flex gap-2 h-[268px] items-end w-full justify-center">
                {[
                  { lbl: 'L', db: dbL },
                  { lbl: 'R', db: dbR },
                ].map((ch) => {
                  const pct = Math.max(0, Math.min(100, ((ch.db + 60) / 60) * 100));
                  return (
                    <div
                      key={ch.lbl}
                      className="flex flex-col items-center h-full justify-end gap-1"
                    >
                      <div className="w-3.5 flex-1 bg-[#16191F] rounded overflow-hidden flex items-end border border-[#282E3A]">
                        <div
                          className="w-full bg-gradient-to-t from-[#22C55E] via-[#F59E0B] to-[#EF4444] transition-all duration-75"
                          style={{ height: `${pct}%` }}
                        />
                      </div>
                      <span className="text-[10px] font-mono-tech text-[#9BA6B8]">{ch.lbl}</span>
                    </div>
                  );
                })}
              </div>
              <span className="text-[9px] font-mono-tech text-[#58C4EA]">
                {Math.max(dbL, dbR).toFixed(0)} dB
              </span>
            </div>
          </div>

          {/* Phase Correlation & Stereo Width Bar */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            <div className="studio-inset px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-[11px] font-mono-tech text-[#9BA6B8] shrink-0">
                FASE (-1 ↔ +1)
              </span>
              <div className="flex-1 h-2 bg-[#1C2028] rounded relative overflow-hidden">
                <div className="absolute left-1/2 top-0 bottom-0 w-[1px] bg-[#49556B]" />
                <div
                  className={`absolute top-0 bottom-0 w-2 rounded ${
                    meters.correlation >= 0.15 ? 'bg-[#22C55E]' : 'bg-[#EF4444]'
                  }`}
                  style={{ left: `calc(${((meters.correlation + 1) / 2) * 100}% - 4px)` }}
                />
              </div>
              <span
                className={`text-xs font-mono-tech w-12 text-right ${
                  meters.correlation < 0.15 ? 'text-[#F87171]' : 'text-[#EEF1F6]'
                }`}
              >
                {meters.correlation.toFixed(2)}
              </span>
            </div>

            <div className="studio-inset px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-[11px] font-mono-tech text-[#9BA6B8] shrink-0">
                STEREO WIDTH
              </span>
              <div className="flex-1 h-2 bg-[#1C2028] rounded overflow-hidden">
                <div
                  className="h-full bg-[#22A8D8] transition-all duration-75"
                  style={{ width: `${Math.round(meters.stereoWidth * 100)}%` }}
                />
              </div>
              <span className="text-xs font-mono-tech text-[#58C4EA] w-12 text-right">
                {Math.round(meters.stereoWidth * 100)}%
              </span>
            </div>
          </div>

          {meters.correlation < 0.15 && (
            <div className="text-[11px] text-[#FCA5A5] bg-[#EF4444]/10 border border-[#EF4444]/30 rounded px-2.5 py-1.5">
              Alerta de Compatibilidade Mono: correlação de fase baixa (
              {meters.correlation.toFixed(2)}); risco de cancelamento em sistemas mono.
            </div>
          )}
        </div>

        {/* Right Side: FFmpeg & Librosa Technical Telemetry */}
        <div className="xl:col-span-4 studio-panel p-3 flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide inline-flex items-center gap-1.5">
              <Cpu className="w-4 h-4 text-[#4ADE80]" />
              Telemetria Estática da Faixa
            </span>
          </div>

          <select
            aria-label="Selecionar faixa para inspeção"
            value={selectedTrack?.id || ''}
            onChange={(e) => selectTrack(Number(e.target.value))}
            className="studio-input w-full px-2.5 py-1.5 text-xs"
          >
            {tracks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.title} — {t.artist}
              </option>
            ))}
          </select>

          {selectedTrack && (
            <>
              <div className="grid grid-cols-3 gap-1.5">
                <Button
                  variant="secondary"
                  size="xs"
                  onClick={() => void runAnalysis('tech')}
                  disabled={busyAction !== null || !selectedTrack.local_path}
                  leftIcon={<Gauge className="w-3.5 h-3.5 text-[#22A8D8]" />}
                >
                  {busyAction === 'tech' ? 'Analisando...' : 'FFmpeg'}
                </Button>
                <Button
                  variant="secondary"
                  size="xs"
                  onClick={() => void runAnalysis('musical')}
                  disabled={busyAction !== null || !selectedTrack.local_path}
                  leftIcon={<Waves className="w-3.5 h-3.5 text-[#8B9CF4]" />}
                >
                  {busyAction === 'musical' ? 'Analisando...' : 'Librosa'}
                </Button>
                <Button
                  variant="secondary"
                  size="xs"
                  onClick={() => void runAnalysis('quality')}
                  disabled={busyAction !== null}
                  leftIcon={<ShieldCheck className="w-3.5 h-3.5 text-[#4ADE80]" />}
                >
                  {busyAction === 'quality' ? 'Analisando...' : 'Qualidade'}
                </Button>
              </div>

              {statusMsg && (
                <div className="text-[11px] bg-[#22A8D8]/10 border border-[#22A8D8]/30 text-[#8BD9F4] rounded px-2.5 py-1.5">
                  {statusMsg}
                </div>
              )}

              <div className="studio-inset p-2.5 space-y-1.5 text-xs">
                <div className="text-[10px] font-mono-tech text-[#58C4EA] uppercase mb-1">
                  Medição Real • FFmpeg EBU R128 / ffprobe
                </div>
                {[
                  [
                    'Codec / Taxa',
                    `${selectedTrack.codec?.toUpperCase() || '—'} • ${
                      selectedTrack.bitrate_kbps || '—'
                    } kbps`,
                  ],
                  [
                    'Sample / Depth',
                    `${selectedTrack.sample_rate_hz || '—'} Hz • ${
                      selectedTrack.bit_depth || '—'
                    } bit`,
                  ],
                  [
                    'LUFS Integrado',
                    selectedTrack.integrated_lufs != null
                      ? `${selectedTrack.integrated_lufs.toFixed(2)} LUFS`
                      : 'Pendente',
                  ],
                  [
                    'Momentâneo / Short',
                    `${selectedTrack.momentary_lufs?.toFixed(1) ?? '—'} / ${
                      selectedTrack.short_term_lufs?.toFixed(1) ?? '—'
                    } LUFS`,
                  ],
                  [
                    'Loudness Range (LRA)',
                    selectedTrack.loudness_range_lu != null
                      ? `${selectedTrack.loudness_range_lu.toFixed(2)} LU`
                      : '—',
                  ],
                  [
                    'True Peak',
                    selectedTrack.true_peak_dbfs != null
                      ? `${selectedTrack.true_peak_dbfs.toFixed(2)} dBFS`
                      : '—',
                  ],
                  [
                    'Dynamic Range / Crest',
                    `${selectedTrack.dynamic_range_db?.toFixed(1) ?? '—'} dB / ${
                      selectedTrack.crest_factor_db?.toFixed(1) ?? '—'
                    } dB`,
                  ],
                  [
                    'ReplayGain',
                    selectedTrack.replay_gain != null
                      ? `${selectedTrack.replay_gain > 0 ? '+' : ''}${selectedTrack.replay_gain.toFixed(
                          2,
                        )} dB`
                      : '—',
                  ],
                  [
                    'Clipping Count',
                    selectedTrack.clipping_count != null
                      ? `${selectedTrack.clipping_count} amostras`
                      : '—',
                  ],
                ].map(([k, v]) => (
                  <div key={k} className="flex justify-between border-b border-[#1A1F29] py-0.5">
                    <span className="text-[#9BA6B8]">{k}</span>
                    <span className="font-mono-tech text-[#EEF1F6]">{v}</span>
                  </div>
                ))}
              </div>

              <div className="studio-inset p-2.5 space-y-1.5 text-xs">
                <div className="text-[10px] font-mono-tech text-[#8B9CF4] uppercase mb-1">
                  Estimativa Algorítmica • Librosa
                </div>
                {[
                  [
                    'BPM / Estabilidade',
                    `${selectedTrack.bpm?.toFixed(1) ?? '—'} BPM (${
                      selectedTrack.bpm_stability != null
                        ? `${Math.round(selectedTrack.bpm_stability * 100)}%`
                        : '—'
                    })`,
                  ],
                  [
                    'Tonalidade / Camelot',
                    `${selectedTrack.key || '—'} / ${selectedTrack.camelot_code || '—'}`,
                  ],
                  [
                    'Energia / Danceability',
                    `${
                      selectedTrack.energy != null ? `${Math.round(selectedTrack.energy * 100)}%` : '—'
                    } / ${
                      selectedTrack.danceability != null
                        ? `${Math.round(selectedTrack.danceability * 100)}%`
                        : '—'
                    }`,
                  ],
                  [
                    'Confiança',
                    selectedTrack.musical_analysis_confidence != null
                      ? `${Math.round(selectedTrack.musical_analysis_confidence * 100)}%`
                      : '—',
                  ],
                ].map(([k, v]) => (
                  <div key={k} className="flex justify-between border-b border-[#1A1F29] py-0.5">
                    <span className="text-[#9BA6B8]">{k}</span>
                    <span className="font-mono-tech text-[#EEF1F6]">{v}</span>
                  </div>
                ))}
              </div>

              <AudioQualityPanel
                report={qualityReport}
                loading={loadingQuality}
                onRunAnalyze={() => void runAnalysis('quality')}
              />
            </>
          )}
        </div>
      </div>
    </div>
  );
};
