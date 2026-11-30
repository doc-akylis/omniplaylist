import React from 'react';
import { AlertTriangle, CheckCircle2, DownloadCloud, ShieldCheck } from 'lucide-react';
import type { AudioProfile, UnifiedTrack, UpgradeCheckResult } from '../../types/music';
import { Button } from '../ui/Button';

interface DownloadManualTabProps {
  tracks: UnifiedTrack[];
  profiles: AudioProfile[];
  selectedTrackId: string;
  onSelectTrack: (id: string) => void;
  title: string;
  onTitleChange: (val: string) => void;
  artist: string;
  onArtistChange: (val: string) => void;
  sourceUrl: string;
  onSourceUrlChange: (val: string) => void;
  localSourcePath: string;
  onLocalSourcePathChange: (val: string) => void;
  profile: string;
  onProfileChange: (val: string) => void;
  targetSr: string;
  onTargetSrChange: (val: string) => void;
  codec: string;
  onCodecChange: (val: string) => void;
  bitrateKbps: string;
  onBitrateKbpsChange: (val: string) => void;
  originCls: string;
  onOriginClsChange: (val: string) => void;
  isPreview: boolean;
  onIsPreviewChange: (val: boolean) => void;
  allowOverride: boolean;
  onAllowOverrideChange: (val: boolean) => void;
  upgradeCheck: UpgradeCheckResult | null;
  busy: boolean;
  onRunUpgradeCheck: () => void;
  onManualEnqueue: (e: React.FormEvent) => void;
}

export const DownloadManualTab: React.FC<DownloadManualTabProps> = ({
  tracks,
  profiles,
  selectedTrackId,
  onSelectTrack,
  title,
  onTitleChange,
  artist,
  onArtistChange,
  sourceUrl,
  onSourceUrlChange,
  localSourcePath,
  onLocalSourcePathChange,
  profile,
  onProfileChange,
  targetSr,
  onTargetSrChange,
  codec,
  onCodecChange,
  bitrateKbps,
  onBitrateKbpsChange,
  originCls,
  onOriginClsChange,
  isPreview,
  onIsPreviewChange,
  allowOverride,
  onAllowOverrideChange,
  upgradeCheck,
  busy,
  onRunUpgradeCheck,
  onManualEnqueue,
}) => (
  <form onSubmit={onManualEnqueue} className="studio-panel p-4 flex flex-col gap-3 text-xs">
    <div className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
      Conversão Local / URL Autorizada Manual / Upgrade Engine
    </div>

    <label className="flex flex-col gap-1">
      <span className="text-[10px] font-mono-tech text-[#9BA6B8]">
        FAIXA ALVO NA BIBLIOTECA (OPCIONAL)
      </span>
      <select
        value={selectedTrackId}
        onChange={(e) => onSelectTrack(e.target.value)}
        className="studio-input px-2.5 py-1.5 text-xs"
      >
        <option value="">Nova faixa independente</option>
        {tracks.map((t) => (
          <option key={t.id} value={t.id}>
            #{t.id} • {t.title} — {t.artist} ({t.codec || 'sem arquivo'})
          </option>
        ))}
      </select>
    </label>

    <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">TÍTULO</span>
        <input
          value={title}
          onChange={(e) => onTitleChange(e.target.value)}
          required
          className="studio-input px-2.5 py-1.5 text-xs"
        />
      </label>
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">ARTISTA</span>
        <input
          value={artist}
          onChange={(e) => onArtistChange(e.target.value)}
          required
          className="studio-input px-2.5 py-1.5 text-xs"
        />
      </label>
    </div>

    <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">
          URL AUTORIZADA (HTTP/HTTPS)
        </span>
        <input
          value={sourceUrl}
          onChange={(e) => onSourceUrlChange(e.target.value)}
          placeholder="https://... (deixe vazio se usar arquivo local)"
          className="studio-input px-2.5 py-1.5 font-mono-tech text-xs"
        />
      </label>
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">CAMINHO LOCAL DE ORIGEM</span>
        <input
          value={localSourcePath}
          onChange={(e) => onLocalSourcePathChange(e.target.value)}
          placeholder="C:\...\arquivo.flac"
          className="studio-input px-2.5 py-1.5 font-mono-tech text-xs"
        />
      </label>
    </div>

    <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">PERFIL DE SAÍDA</span>
        <select
          value={profile}
          onChange={(e) => onProfileChange(e.target.value)}
          className="studio-input px-2.5 py-1.5 text-xs"
        >
          {profiles.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">SAMPLE RATE</span>
        <select
          value={targetSr}
          onChange={(e) => onTargetSrChange(e.target.value)}
          className="studio-input px-2.5 py-1.5 text-xs"
        >
          <option value="">Preservar origem</option>
          <option value="44100">44100 Hz</option>
          <option value="48000">48000 Hz</option>
          <option value="96000">96000 Hz</option>
        </select>
      </label>
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">CODEC ORIGEM</span>
        <input
          value={codec}
          onChange={(e) => onCodecChange(e.target.value)}
          className="studio-input px-2 py-1.5 font-mono-tech text-xs"
        />
      </label>
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">BITRATE KBPS</span>
        <input
          value={bitrateKbps}
          onChange={(e) => onBitrateKbpsChange(e.target.value)}
          placeholder="ex: 320"
          className="studio-input px-2 py-1.5 font-mono-tech text-xs"
        />
      </label>
      <label className="flex flex-col gap-1">
        <span className="text-[10px] font-mono-tech text-[#9BA6B8]">CLASSIFICAÇÃO</span>
        <select
          value={originCls}
          onChange={(e) => onOriginClsChange(e.target.value)}
          className="studio-input px-2.5 py-1.5 text-xs"
        >
          <option value="LOSSLESS_SOURCE">LOSSLESS_SOURCE</option>
          <option value="LOSSY_SOURCE">LOSSY_SOURCE</option>
          <option value="UNKNOWN_SOURCE">UNKNOWN_SOURCE</option>
        </select>
      </label>
    </div>

    <div className="flex flex-wrap gap-4 text-[11px] text-[#C5CDD9]">
      <label className="inline-flex items-center gap-1.5 cursor-pointer">
        <input
          type="checkbox"
          checked={isPreview}
          onChange={(e) => onIsPreviewChange(e.target.checked)}
        />
        Fonte é Preview
      </label>
      <label className="inline-flex items-center gap-1.5 cursor-pointer">
        <input
          type="checkbox"
          checked={allowOverride}
          onChange={(e) => onAllowOverrideChange(e.target.checked)}
        />
        Permitir conversão mesmo sem ganho de qualidade
      </label>
    </div>

    {upgradeCheck && (
      <div
        className={`rounded p-2.5 border text-xs space-y-1 ${
          upgradeCheck.is_justified
            ? 'bg-[#22C55E]/10 border-[#22C55E]/35 text-[#86EFAC]'
            : 'bg-[#F59E0B]/10 border-[#F59E0B]/35 text-[#FCD34D]'
        }`}
      >
        <div className="font-mono-tech font-semibold inline-flex items-center gap-1.5">
          {upgradeCheck.is_justified ? (
            <CheckCircle2 className="w-4 h-4" />
          ) : (
            <AlertTriangle className="w-4 h-4" />
          )}
          {upgradeCheck.decision}
        </div>
        <div>{upgradeCheck.reason}</div>
      </div>
    )}

    <div className="flex gap-2">
      <Button
        type="button"
        variant="secondary"
        size="md"
        disabled={busy}
        onClick={onRunUpgradeCheck}
        leftIcon={<ShieldCheck className="w-4 h-4 text-[#22A8D8]" />}
        className="flex-1"
      >
        Verificar Upgrade
      </Button>
      <Button
        type="submit"
        variant="primary"
        size="md"
        disabled={busy}
        leftIcon={<DownloadCloud className="w-4 h-4" />}
        className="flex-1"
      >
        Enfileirar Job Manual
      </Button>
    </div>
  </form>
);
