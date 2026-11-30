import React from 'react';
import { Menu, Music2 } from 'lucide-react';
import type { AppView } from '../types/music';
import { Badge } from './ui/Badge';

interface AppHeaderProps {
  activeView: AppView;
  trackCount: number;
  wsConnected: boolean;
  onOpenMobileNav: () => void;
}

const VIEW_META: Record<AppView, { title: string; subtitle: string; section: string }> = {
  library: {
    section: 'Biblioteca',
    title: 'Biblioteca & Metadados',
    subtitle: 'Acervo local, análise técnica em lote, duplicatas e curadoria Beets',
  },
  playlists: {
    section: 'Biblioteca',
    title: 'Playlists & Smart Sequencer',
    subtitle: 'Organização de sets, reordenação, exportação M3U e sequenciamento harmônico',
  },
  search: {
    section: 'Biblioteca',
    title: 'Busca Omni',
    subtitle: 'Descoberta multi-provedor com prévias centralizadas e importação direta',
  },
  spectrum: {
    section: 'Ferramentas de Áudio',
    title: 'Spectrum & Audio Inspector',
    subtitle: 'FFT real com janelamento DSP, medidores de fase e telemetria FFmpeg/Librosa',
  },
  'quality-dashboard': {
    section: 'Ferramentas de Áudio',
    title: 'Audio Quality Intelligence',
    subtitle: 'Proveniência de arquivos, detecção de fake upscale e prontidão Car Audio',
  },
  'dj-mode': {
    section: 'DJ',
    title: 'DJ Mode Pro',
    subtitle: 'Decks A/B paralelos, waveform RGB, análise de transição e EQ Assist',
  },
  downloads: {
    section: 'Studio',
    title: 'Download Studio',
    subtitle: 'Descoberta de fontes, perfis de qualidade, fila de downloads e upgrade de acervo',
  },
  providers: {
    section: 'Sistema',
    title: 'Sistema, Provedores & Backups',
    subtitle: 'APIs externas, engines locais de DSP, segurança administrativa e snapshots',
  },
};

export const AppHeader: React.FC<AppHeaderProps> = ({
  activeView,
  trackCount,
  wsConnected,
  onOpenMobileNav,
}) => {
  const meta = VIEW_META[activeView];

  return (
    <header className="shrink-0 h-13 px-4 bg-[#14171D] border-b border-[#282E3A] flex items-center justify-between gap-3">
      <div className="flex items-center gap-3 min-w-0">
        <button
          type="button"
          onClick={onOpenMobileNav}
          aria-label="Abrir navegação"
          className="lg:hidden p-1.5 rounded bg-[#1C2028] border border-[#282E3A] text-[#C5CDD9] hover:text-[#EEF1F6]"
        >
          <Menu className="w-4 h-4" />
        </button>

        <div className="min-w-0">
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-[10px] font-mono-tech uppercase tracking-wider text-[#6E798C] hidden sm:inline">
              {meta.section} /
            </span>
            <h1 className="text-sm font-semibold text-[#EEF1F6] truncate">{meta.title}</h1>
          </div>
          <p className="text-[11px] text-[#9BA6B8] truncate hidden sm:block">{meta.subtitle}</p>
        </div>
      </div>

      <div className="flex items-center gap-2 shrink-0">
        <Badge tone="neutral">
          <Music2 className="w-3 h-3 text-[#22A8D8]" />
          {trackCount} {trackCount === 1 ? 'faixa' : 'faixas'}
        </Badge>
        <Badge tone={wsConnected ? 'success' : 'warning'} className="hidden sm:inline-flex">
          <span
            className={`w-1.5 h-1.5 rounded-full ${wsConnected ? 'bg-[#22C55E]' : 'bg-[#F59E0B]'}`}
          />
          {wsConnected ? 'WS Online' : 'Reconectando'}
        </Badge>
      </div>
    </header>
  );
};
