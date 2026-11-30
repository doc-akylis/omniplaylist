import type { PlaybackTier, ResolvedPlaybackSource } from '../../types/playback';

export function formatPlaybackTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  const totalSec = Math.floor(seconds);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
}

export function formatSourceTierBadge(source: ResolvedPlaybackSource | null): {
  label: string;
  toneClass: string;
} {
  if (!source) {
    return {
      label: 'SEM FONTE',
      toneClass: 'bg-slate-800 text-slate-400 border-slate-700',
    };
  }
  const tier = String(source.playback_tier || '') as PlaybackTier;
  if (source.source_type === 'local_file' || tier === 'local_file') {
    return {
      label: 'LOCAL HI-FI',
      toneClass: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35',
    };
  }
  if (source.is_preview || source.source_type === 'authorized_preview' || tier === 'preview') {
    return {
      label: `PREVIEW ${source.provider_id.toUpperCase()}`,
      toneClass: 'bg-amber-500/15 text-amber-300 border-amber-500/35',
    };
  }
  if (source.source_type === 'authorized_stream' || tier === 'stream' || tier === 'authenticated_stream') {
    return {
      label: `STREAM ${source.provider_id.toUpperCase()}`,
      toneClass: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/35',
    };
  }
  return {
    label: source.provider_id.toUpperCase(),
    toneClass: 'bg-slate-700/30 text-slate-300 border-slate-600',
  };
}

