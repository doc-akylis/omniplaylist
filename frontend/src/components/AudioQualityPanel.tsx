import React from 'react';
import {
  AlertTriangle,
  Car,
  CheckCircle2,
  History,
  Loader2,
  RefreshCw,
  ShieldAlert,
} from 'lucide-react';
import type { QualityReport } from '../types/music';
import { Badge, type Tone } from './ui/Badge';
import { Button } from './ui/Button';

interface AudioQualityPanelProps {
  report: QualityReport | null;
  loading?: boolean;
  onRunAnalyze?: () => void;
}

const STATUS_TONE: Record<string, Tone> = {
  EXCELLENT: 'success',
  GOOD: 'accent',
  ACCEPTABLE: 'info',
  REVIEW_REQUIRED: 'warning',
  POOR: 'danger',
};

export const AudioQualityPanel: React.FC<AudioQualityPanelProps> = ({
  report,
  loading = false,
  onRunAnalyze,
}) => {
  if (loading) {
    return (
      <div className="studio-inset p-3 flex items-center gap-2 text-xs text-[#22A8D8]">
        <Loader2 className="w-4 h-4 animate-spin" /> Executando Audio Quality Intelligence...
      </div>
    );
  }

  if (!report) {
    return (
      <div className="studio-inset p-3 text-xs text-[#9BA6B8] flex items-center justify-between gap-2">
        <span>Análise de qualidade ainda não executada para esta faixa.</span>
        {onRunAnalyze && (
          <Button variant="secondary" size="xs" onClick={onRunAnalyze}>
            Analisar Qualidade
          </Button>
        )}
      </div>
    );
  }

  const qi = report.quality_intelligence;
  const penalties = qi.details?.car_audio?.penalties || [];
  const positives = qi.details?.car_audio?.positives || [];
  const evidence = qi.details?.spectral?.evidence || [];
  const bass = qi.bass_profile;

  return (
    <div className="flex flex-col gap-2.5 text-xs">
      {/* Header Score + Car Audio */}
      <div className="studio-inset p-2.5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Car className="w-4 h-4 text-[#22A8D8] shrink-0" />
          <div>
            <div className="text-[10px] font-mono-tech text-[#6E798C] uppercase">
              Car Audio Intelligence
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-base font-mono-tech font-bold text-[#EEF1F6]">
                {qi.car_audio_score !== null && qi.car_audio_score !== undefined
                  ? `${qi.car_audio_score}/100`
                  : '—'}
              </span>
              {qi.car_audio_status && (
                <Badge tone={STATUS_TONE[qi.car_audio_status] || 'neutral'}>
                  {qi.car_audio_status}
                </Badge>
              )}
              <span
                className={`text-[10px] font-mono-tech ${
                  qi.car_audio_ready ? 'text-[#4ADE80]' : 'text-[#FBBF24]'
                }`}
              >
                {qi.car_audio_ready ? '● CAR READY' : '○ REVISAR'}
              </span>
            </div>
          </div>
        </div>
        {onRunAnalyze && (
          <Button
            variant="secondary"
            size="xs"
            leftIcon={<RefreshCw className="w-3 h-3" />}
            onClick={onRunAnalyze}
          >
            Reanalisar
          </Button>
        )}
      </div>

      {/* Provenance & Fake Upscale */}
      <div className="studio-inset p-2.5 space-y-1.5">
        <div className="flex justify-between gap-2">
          <span className="text-[#9BA6B8]">Origem Real</span>
          <span className="font-mono-tech font-semibold text-[#EEF1F6]">
            {qi.source_classification}
          </span>
        </div>
        <div className="flex justify-between gap-2">
          <span className="text-[#9BA6B8]">Detector Fake Upscale</span>
          <span
            className={`font-mono-tech font-semibold ${
              qi.is_fake_upscale
                ? 'text-[#F87171]'
                : qi.upscale_status === 'VERIFIED_LOSSLESS_SOURCE'
                  ? 'text-[#4ADE80]'
                  : 'text-[#C5CDD9]'
            }`}
          >
            {qi.upscale_status} (
            {qi.upscale_confidence != null ? `${Math.round(qi.upscale_confidence * 100)}%` : '—'})
          </span>
        </div>
        <div className="flex justify-between gap-2">
          <span className="text-[#9BA6B8]">Corte Espectral (STFT)</span>
          <span className="font-mono-tech text-[#58C4EA]">
            {qi.spectral_cutoff_hz ? `${Math.round(qi.spectral_cutoff_hz)} Hz` : 'Desconhecido'}
          </span>
        </div>
        {report.provenance && (
          <div className="flex justify-between gap-2">
            <span className="text-[#9BA6B8]">Aquisição / Container Original</span>
            <span className="font-mono-tech text-[#C5CDD9]">
              {report.provenance.acquisition_source} • {report.provenance.original_codec || '?'}
            </span>
          </div>
        )}
      </div>

      {/* 4-Band Bass Profile */}
      <div className="studio-inset p-2.5 space-y-1.5">
        <div className="text-[10px] font-mono-tech text-[#6E798C] uppercase">
          Perfil Espectral Descritivo (sem penalizar subgrave)
        </div>
        {[
          { lbl: 'Sub-bass (20–60 Hz)', val: bass.sub_bass_20_60, color: '#22C55E' },
          { lbl: 'Mid-bass (60–250 Hz)', val: bass.mid_bass_60_250, color: '#14B8A6' },
          { lbl: 'Midrange (250–4k Hz)', val: bass.midrange_250_4000, color: '#22A8D8' },
          { lbl: 'Highs (4–20 kHz)', val: bass.high_freq_4000_20000, color: '#8B9CF4' },
        ].map((b) => {
          const pct = b.val != null ? Math.min(100, Math.round(b.val * 100)) : 0;
          return (
            <div key={b.lbl} className="space-y-0.5">
              <div className="flex justify-between text-[10px] font-mono-tech">
                <span className="text-[#9BA6B8]">{b.lbl}</span>
                <span className="text-[#EEF1F6]">{b.val != null ? `${pct}%` : '—'}</span>
              </div>
              <div className="h-1.5 bg-[#1C2028] rounded overflow-hidden">
                <div
                  className="h-full rounded"
                  style={{ width: `${pct}%`, backgroundColor: b.color }}
                />
              </div>
            </div>
          );
        })}
      </div>

      {/* Penalties & Positives */}
      {(penalties.length > 0 || positives.length > 0 || evidence.length > 0) && (
        <div className="studio-inset p-2.5 space-y-1">
          {penalties.map((p, idx) => (
            <div key={idx} className="flex items-start gap-1.5 text-[11px] text-[#FBBF24]">
              <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
              <span>
                <strong>{p.points} pts:</strong> {p.reason}
              </span>
            </div>
          ))}
          {positives.map((pos, idx) => (
            <div key={idx} className="flex items-start gap-1.5 text-[11px] text-[#4ADE80]">
              <CheckCircle2 className="w-3.5 h-3.5 shrink-0 mt-0.5" />
              <span>{pos}</span>
            </div>
          ))}
          {evidence.slice(0, 2).map((ev, idx) => (
            <div key={idx} className="flex items-start gap-1.5 text-[10px] text-[#9BA6B8]">
              <ShieldAlert className="w-3 h-3 shrink-0 mt-0.5" />
              <span>{ev}</span>
            </div>
          ))}
        </div>
      )}

      {/* Processing History */}
      {report.processing_history.length > 0 && (
        <div className="studio-inset p-2.5 space-y-1">
          <div className="text-[10px] font-mono-tech text-[#6E798C] uppercase inline-flex items-center gap-1">
            <History className="w-3 h-3" /> Histórico de Processamento (
            {report.processing_history.length})
          </div>
          {report.processing_history.slice(0, 4).map((h) => (
            <div
              key={h.id}
              className="text-[10px] font-mono-tech text-[#C5CDD9] flex justify-between border-t border-[#1D222D] pt-1"
            >
              <span>
                {h.operation} ({h.from_codec || '?'} → {h.to_codec || '?'})
              </span>
              <span className="text-[#6E798C]">{new Date(h.created_at).toLocaleString()}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
