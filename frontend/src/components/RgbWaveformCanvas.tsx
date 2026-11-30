import React, { useEffect, useRef, useState } from 'react';
import type { BeatgridData, HotCue, RgbWaveformPeaks, SectionSegment } from '../types/music';
import { formatPlaybackTime } from './player/playerFormatters';

export type WaveformStatus = 'idle' | 'loading' | 'ready' | 'error';

interface RgbWaveformCanvasProps {
  waveform: RgbWaveformPeaks | null;
  status?: WaveformStatus;
  errorMessage?: string | null;
  currentTime: number;
  duration: number;
  sections: SectionSegment[];
  beatgrid: BeatgridData | null;
  hotCues: HotCue[];
  zoom: number;
  accentColor: string;
  height?: number;
  onSeek: (timeSec: number) => void;
}

const SECTION_COLORS: Record<string, string> = {
  intro: '#22A8D8',
  verse: '#22C55E',
  chorus: '#F59E0B',
  breakdown: '#8B9CF4',
  outro: '#EF4444',
};

function computeViewport(effectiveDur: number, currentTime: number, zoom: number) {
  const windowSec = effectiveDur / Math.max(1, zoom);
  const halfWin = windowSec / 2;
  let startSec = zoom <= 1 ? 0 : currentTime - halfWin;
  startSec = Math.max(0, Math.min(Math.max(0, effectiveDur - windowSec), startSec));
  const endSec = Math.min(effectiveDur, startSec + windowSec);
  return { startSec, endSec };
}

export const RgbWaveformCanvas: React.FC<RgbWaveformCanvasProps> = ({
  waveform,
  status,
  errorMessage,
  currentTime,
  duration,
  sections,
  beatgrid,
  hotCues,
  zoom,
  accentColor,
  height = 96,
  onSeek,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const activePointerIdRef = useRef<number | null>(null);
  const [canvasWidth, setCanvasWidth] = useState(720);
  const [hoverInfo, setHoverInfo] = useState<{ x: number; timeSec: number } | null>(null);

  const effectiveDur = duration || waveform?.duration || 0;
  const derivedStatus: WaveformStatus =
    status ??
    (waveform ? 'ready' : effectiveDur > 0 ? 'error' : 'idle');

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const updateSize = () => {
      const nextWidth = Math.max(240, Math.floor(el.clientWidth || 720));
      setCanvasWidth((prev) => (prev === nextWidth ? prev : nextWidth));
    };

    updateSize();

    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(() => updateSize());
      observer.observe(el);
      return () => observer.disconnect();
    }
    return undefined;
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
    const targetW = Math.round(canvasWidth * dpr);
    const targetH = Math.round(height * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }

    ctx.save();
    ctx.scale(dpr, dpr);

    const width = canvasWidth;
    const midY = height / 2;

    // Background
    ctx.fillStyle = '#0D0F13';
    ctx.fillRect(0, 0, width, height);

    // Subtle horizontal guides
    ctx.strokeStyle = '#1D222D';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, midY);
    ctx.lineTo(width, midY);
    ctx.stroke();

    if (effectiveDur <= 0) {
      ctx.fillStyle = '#6E798C';
      ctx.font = '11px "JetBrains Mono", monospace';
      ctx.textAlign = 'center';
      ctx.fillText(
        'Carregue uma faixa no Deck para visualizar Waveform RGB & Beatgrid',
        width / 2,
        midY + 4,
      );
      ctx.restore();
      return;
    }

    const { startSec, endSec } = computeViewport(effectiveDur, currentTime, zoom);
    const span = Math.max(0.001, endSec - startSec);
    const timeToX = (t: number) => ((t - startSec) / span) * width;

    // 1. Section background bands
    for (const sec of sections) {
      if (sec.end_sec < startSec || sec.start_sec > endSec) continue;
      const x1 = Math.max(0, timeToX(sec.start_sec));
      const x2 = Math.min(width, timeToX(sec.end_sec));
      const color = SECTION_COLORS[sec.label?.toLowerCase()] || '#64748B';
      ctx.fillStyle = `${color}1C`;
      ctx.fillRect(x1, 0, Math.max(2, x2 - x1), height);

      ctx.fillStyle = color;
      ctx.font = '600 9px "JetBrains Mono", monospace';
      ctx.textAlign = 'left';
      if (x2 - x1 > 32) {
        ctx.fillText(sec.label.toUpperCase(), x1 + 4, 11);
      }
    }

    // 2. Real RGB Waveform bars (NEVER synthesize fake sine/cosine peaks)
    if (waveform && waveform.low.length > 0) {
      const buckets = waveform.low.length;
      const maxAmp = height * 0.4;
      const stepPx = width > 560 ? 2 : 1.5;

      for (let px = 0; px < width; px += stepPx) {
        const t = startSec + (px / width) * span;
        const normIdx = Math.min(
          buckets - 1,
          Math.max(0, Math.floor((t / effectiveDur) * buckets)),
        );

        const lVal = Math.max(0, Math.min(1, waveform.low[normIdx] ?? 0));
        const mVal = Math.max(0, Math.min(1, waveform.mid[normIdx] ?? 0));
        const hVal = Math.max(0, Math.min(1, waveform.high[normIdx] ?? 0));

        const played = t <= currentTime;
        const alpha = played ? 0.94 : 0.54;

        // Low band (coral-red energy)
        const hLow = lVal * maxAmp;
        ctx.fillStyle = `rgba(239, 68, 68, ${alpha * 0.85})`;
        ctx.fillRect(px, midY - hLow, 1.5, hLow * 2);

        // Mid band (emerald energy)
        const hMid = mVal * maxAmp * 0.85;
        ctx.fillStyle = `rgba(34, 197, 94, ${alpha * 0.8})`;
        ctx.fillRect(px, midY - hMid, 1.5, hMid * 2);

        // High band (steel-sky transient)
        const hHigh = hVal * maxAmp * 0.68;
        ctx.fillStyle = `rgba(34, 168, 216, ${alpha})`;
        ctx.fillRect(px, midY - hHigh, 1.5, hHigh * 2);
      }
    } else {
      // Honest timeline track bar (no fake peaks)
      ctx.fillStyle = '#141821';
      ctx.fillRect(0, midY - 3, width, 6);
      const playedX = Math.max(0, Math.min(width, timeToX(currentTime)));
      ctx.fillStyle = `${accentColor}55`;
      ctx.fillRect(0, midY - 3, playedX, 6);
    }

    // 3. Beatgrid & Downbeat bar markers
    if (beatgrid) {
      const downbeatSet = new Set((beatgrid.downbeats_sec || []).map((d) => d.toFixed(2)));
      for (const b of beatgrid.beats_sec || []) {
        if (b < startSec || b > endSec) continue;
        const x = timeToX(b);
        const isDownbeat = downbeatSet.has(b.toFixed(2));
        ctx.strokeStyle = isDownbeat ? 'rgba(238,241,246,0.42)' : 'rgba(155,166,184,0.14)';
        ctx.lineWidth = isDownbeat ? 1.5 : 1;
        ctx.beginPath();
        ctx.moveTo(x, isDownbeat ? 14 : 20);
        ctx.lineTo(x, height);
        ctx.stroke();
      }
    }

    // 4. Hot Cue Flags (A-H)
    for (const cue of hotCues) {
      if (cue.timeSec === null || cue.timeSec < startSec || cue.timeSec > endSec) continue;
      const cx = timeToX(cue.timeSec);
      ctx.strokeStyle = cue.color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(cx, 12);
      ctx.lineTo(cx, height);
      ctx.stroke();

      ctx.fillStyle = cue.color;
      ctx.fillRect(cx - 6, height - 14, 13, 12);
      ctx.fillStyle = '#0D0F13';
      ctx.font = 'bold 9px "JetBrains Mono", monospace';
      ctx.textAlign = 'center';
      ctx.fillText(cue.slot, cx + 0.5, height - 5);
    }

    // 5. Hover cursor
    if (hoverInfo) {
      ctx.strokeStyle = 'rgba(238,241,246,0.35)';
      ctx.setLineDash([3, 3]);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hoverInfo.x, 0);
      ctx.lineTo(hoverInfo.x, height);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // 6. Playhead needle
    const playX = timeToX(currentTime);
    ctx.strokeStyle = accentColor;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(playX, 0);
    ctx.lineTo(playX, height);
    ctx.stroke();

    ctx.fillStyle = accentColor;
    ctx.beginPath();
    ctx.moveTo(playX - 5, 0);
    ctx.lineTo(playX + 5, 0);
    ctx.lineTo(playX, 7);
    ctx.closePath();
    ctx.fill();

    ctx.restore();
  }, [waveform, currentTime, effectiveDur, sections, beatgrid, hotCues, zoom, accentColor, canvasWidth, height, hoverInfo]);

  const clientXToTime = (clientX: number): { x: number; timeSec: number } | null => {
    const canvas = canvasRef.current;
    if (!canvas || effectiveDur <= 0) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0) return null;
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const { startSec, endSec } = computeViewport(effectiveDur, currentTime, zoom);
    return {
      x: ratio * canvasWidth,
      timeSec: startSec + ratio * (endSec - startSec),
    };
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (effectiveDur <= 0) return;
    activePointerIdRef.current = e.pointerId;
    if (typeof e.currentTarget.setPointerCapture === 'function') {
      try {
        e.currentTarget.setPointerCapture(e.pointerId);
      } catch {
        // Ignore in synthetic environments without active pointer tracking
      }
    }
    const point = clientXToTime(e.clientX);
    if (point) {
      setHoverInfo(point);
      onSeek(point.timeSec);
    }
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const point = clientXToTime(e.clientX);
    setHoverInfo(point);
    if (activePointerIdRef.current === e.pointerId && point) {
      onSeek(point.timeSec);
    }
  };

  const handlePointerEnd = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (activePointerIdRef.current === e.pointerId) {
      activePointerIdRef.current = null;
      if (typeof e.currentTarget.releasePointerCapture === 'function') {
        try {
          e.currentTarget.releasePointerCapture(e.pointerId);
        } catch {
          // Ignore if capture was already released
        }
      }
    }
  };

  const unavailableLabel =
    derivedStatus === 'loading'
      ? 'Decodificando waveform RGB...'
      : errorMessage || 'Waveform indisponível para esta origem (seek e beatgrid ativos)';

  return (
    <div ref={containerRef} className="relative w-full select-none">
      <canvas
        ref={canvasRef}
        aria-label="Waveform RGB e timeline de seek"
        data-waveform-status={derivedStatus}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerEnd}
        onPointerCancel={handlePointerEnd}
        onPointerLeave={() => {
          if (activePointerIdRef.current === null) setHoverInfo(null);
        }}
        style={{ height: `${height}px` }}
        className="w-full rounded border border-[#282E3A] cursor-crosshair block bg-[#0D0F13] touch-none"
      />

      {effectiveDur > 0 && !waveform && (
        <div
          role="status"
          className="pointer-events-none absolute inset-x-2 top-1/2 -translate-y-1/2 flex justify-center"
        >
          <span className="px-2.5 py-0.5 rounded bg-[#16191F]/90 border border-[#282E3A] text-[10px] font-mono-tech text-[#9BA6B8]">
            {unavailableLabel}
          </span>
        </div>
      )}

      {hoverInfo && effectiveDur > 0 && (
        <div
          style={{ left: `${Math.min(Math.max(hoverInfo.x + 8, 8), Math.max(8, canvasWidth - 62))}px` }}
          className="pointer-events-none absolute top-1.5 px-1.5 py-0.5 rounded bg-[#111317]/95 border border-[#343C4C] text-[10px] font-mono-tech text-[#EEF1F6]"
        >
          {formatPlaybackTime(hoverInfo.timeSec)}
        </div>
      )}
    </div>
  );
};
