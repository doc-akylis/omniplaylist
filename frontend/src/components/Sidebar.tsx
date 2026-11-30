import React, { useState } from 'react';
import {
  Activity,
  ChevronLeft,
  ChevronRight,
  Database,
  Disc3,
  DownloadCloud,
  Globe,
  KeyRound,
  ListMusic,
  Lock,
  LogOut,
  PlugZap,
  Radio,
  ShieldAlert,
  ShieldCheck,
  Unlock,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { useDeckTelemetry } from '../stores/deckTelemetryStore';
import type { AppView, DeckState, SecurityStatusResponse } from '../types/music';

interface SidebarProps {
  activeView: AppView;
  onNavigate: (view: AppView) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  mobileOpen?: boolean;
  onCloseMobile?: () => void;
  wsConnected: boolean;
  deckA: DeckState;
  deckB: DeckState;
  securityStatus?: SecurityStatusResponse | null;
  onSecurityRefresh?: () => Promise<void> | void;
}

interface NavGroup {
  label: string;
  items: Array<{
    id: AppView;
    label: string;
    icon: React.FC<{ className?: string }>;
  }>;
}

const NAV_GROUPS: NavGroup[] = [
  {
    label: 'Biblioteca',
    items: [
      { id: 'library', label: 'Biblioteca', icon: Database },
      { id: 'playlists', label: 'Playlists', icon: ListMusic },
      { id: 'search', label: 'Busca Omni', icon: Globe },
    ],
  },
  {
    label: 'Ferramentas de Áudio',
    items: [
      { id: 'spectrum', label: 'Spectrum Inspector', icon: Activity },
      { id: 'quality-dashboard', label: 'Audio Quality', icon: ShieldCheck },
    ],
  },
  {
    label: 'DJ',
    items: [{ id: 'dj-mode', label: 'DJ Mode Pro', icon: Disc3 }],
  },
  {
    label: 'Studio',
    items: [{ id: 'downloads', label: 'Download Studio', icon: DownloadCloud }],
  },
  {
    label: 'Sistema',
    items: [{ id: 'providers', label: 'Provedores & Sistema', icon: PlugZap }],
  },
];

const SidebarDeckMonitor: React.FC<{ deckA: DeckState; deckB: DeckState }> = ({ deckA, deckB }) => {
  const telA = useDeckTelemetry('A');
  const telB = useDeckTelemetry('B');

  return (
    <div className="studio-inset p-2 text-[10px] font-mono-tech space-y-1">
      <div className="flex items-center justify-between">
        <span className="text-[#58C4EA] font-semibold">DECK A</span>
        <span className={telA.isPlaying ? 'text-[#4ADE80]' : 'text-[#6E798C]'}>
          {telA.isPlaying ? '● LIVE' : 'IDLE'}
        </span>
      </div>
      <div className="text-[#C5CDD9] truncate">{deckA.track?.title || 'Sem faixa'}</div>
      <div className="flex items-center justify-between pt-1 border-t border-[#1D222D]">
        <span className="text-[#FBBF24] font-semibold">DECK B</span>
        <span className={telB.isPlaying ? 'text-[#4ADE80]' : 'text-[#6E798C]'}>
          {telB.isPlaying ? '● LIVE' : 'IDLE'}
        </span>
      </div>
      <div className="text-[#C5CDD9] truncate">{deckB.track?.title || 'Sem faixa'}</div>
    </div>
  );
};

export const Sidebar: React.FC<SidebarProps> = ({
  activeView,
  onNavigate,
  collapsed,
  onToggleCollapse,
  mobileOpen = false,
  onCloseMobile,
  wsConnected,
  deckA,
  deckB,
  securityStatus,
  onSecurityRefresh,
}) => {
  const [showAuthBox, setShowAuthBox] = useState(false);
  const [tokenInput, setTokenInput] = useState('');
  const [authError, setAuthError] = useState<string | null>(null);
  const [authBusy, setAuthBusy] = useState(false);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = tokenInput.trim();
    if (!trimmed) {
      setAuthError('Informe o token administrativo.');
      return;
    }
    setAuthBusy(true);
    setAuthError(null);
    try {
      await apiClient.createAdminSession(trimmed);
      setTokenInput('');
      setShowAuthBox(false);
      await onSecurityRefresh?.();
    } catch (err) {
      const msg = (err as Error).message || '';
      if (msg.includes('401')) {
        setAuthError('Token inválido');
      } else if (msg.includes('403')) {
        setAuthError('Origem bloqueada (acesse pelo endereço local do servidor)');
      } else {
        setAuthError('Falha na autenticação');
      }
    } finally {
      setAuthBusy(false);
    }
  };

  const handleLogout = async () => {
    setAuthBusy(true);
    setAuthError(null);
    try {
      await apiClient.logoutAdminSession();
      await onSecurityRefresh?.();
    } catch {
      setAuthError('Falha ao encerrar sessão');
    } finally {
      setAuthBusy(false);
    }
  };

  const handleNavClick = (view: AppView) => {
    onNavigate(view);
    onCloseMobile?.();
  };

  const isLan = securityStatus?.exposure_mode === 'LAN_EXPOSED';
  const isAuthed = Boolean(securityStatus?.admin_authenticated);

  const renderContent = (isCompact: boolean) => (
    <div className="h-full flex flex-col justify-between bg-[#14171D] border-r border-[#282E3A]">
      <div className="overflow-y-auto flex-1">
        {/* Brand Header */}
        <div className="h-13 px-3 flex items-center justify-between border-b border-[#282E3A]">
          {!isCompact && (
            <div className="flex items-center gap-2 min-w-0">
              <div className="w-7 h-7 rounded bg-[#22A8D8]/14 border border-[#22A8D8]/35 flex items-center justify-center shrink-0">
                <Radio className="w-4 h-4 text-[#22A8D8]" />
              </div>
              <div className="truncate">
                <div className="text-xs font-semibold tracking-wide text-[#EEF1F6] uppercase">
                  OmniPlaylist
                </div>
                <div className="text-[10px] font-mono-tech text-[#58C4EA]">WORKSTATION 2.3</div>
              </div>
            </div>
          )}

          {mobileOpen && onCloseMobile ? (
            <button
              type="button"
              onClick={onCloseMobile}
              aria-label="Fechar navegação"
              className="lg:hidden p-1.5 rounded hover:bg-[#232833] text-[#9BA6B8] hover:text-[#EEF1F6]"
            >
              <X className="w-4 h-4" />
            </button>
          ) : (
            <button
              type="button"
              onClick={onToggleCollapse}
              aria-label={isCompact ? 'Expandir barra lateral' : 'Recolher barra lateral'}
              title={isCompact ? 'Expandir barra lateral' : 'Recolher barra lateral'}
              className="p-1.5 rounded hover:bg-[#232833] text-[#9BA6B8] hover:text-[#EEF1F6] transition-colors mx-auto"
            >
              {isCompact ? <ChevronRight className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
            </button>
          )}
        </div>

        {/* Grouped Navigation */}
        <nav aria-label="Navegação principal" className="p-2 flex flex-col gap-3">
          {NAV_GROUPS.map((group) => (
            <div key={group.label} className="space-y-0.5">
              {!isCompact && (
                <div className="px-2.5 py-1 text-[10px] font-mono-tech uppercase tracking-wider text-[#6E798C]">
                  {group.label}
                </div>
              )}
              {group.items.map((item) => {
                const Icon = item.icon;
                const active = activeView === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => handleNavClick(item.id)}
                    aria-current={active ? 'page' : undefined}
                    title={isCompact ? item.label : undefined}
                    className={`w-full flex items-center gap-2.5 px-2.5 py-1.5 rounded-md text-left transition-colors border ${
                      active
                        ? 'bg-[#22A8D8]/12 border-[#22A8D8]/35 text-[#EEF1F6]'
                        : 'bg-transparent border-transparent text-[#9BA6B8] hover:bg-[#1C2028] hover:text-[#EEF1F6]'
                    } ${isCompact ? 'justify-center px-0' : ''}`}
                  >
                    <Icon
                      className={`w-4 h-4 shrink-0 ${active ? 'text-[#22A8D8]' : 'text-[#7C879B]'}`}
                    />
                    {!isCompact && <span className="text-xs font-medium truncate">{item.label}</span>}
                  </button>
                );
              })}
            </div>
          ))}
        </nav>
      </div>

      {/* Bottom Status: Decks + Admin Auth + WS */}
      <div className="p-2.5 border-t border-[#282E3A] flex flex-col gap-2">
        {!isCompact && <SidebarDeckMonitor deckA={deckA} deckB={deckB} />}

        {!isCompact && securityStatus && (
          <div className="studio-inset p-2 text-[10px] font-mono-tech space-y-1.5">
            <div className="flex items-center justify-between gap-1">
              <span
                className={`inline-flex items-center gap-1 font-semibold ${
                  isLan ? 'text-[#FBBF24]' : 'text-[#4ADE80]'
                }`}
                title={`Bind: ${securityStatus.bind_host}`}
              >
                {isLan ? <ShieldAlert className="w-3 h-3" /> : <ShieldCheck className="w-3 h-3" />}
                {isLan ? 'LAN EXPOSED' : 'LOCAL ONLY'}
              </span>
              {isAuthed ? (
                <button
                  type="button"
                  onClick={() => void handleLogout()}
                  disabled={authBusy}
                  className="inline-flex items-center gap-1 text-[#4ADE80] hover:text-[#FCA5A5] transition-colors"
                  title="Sessão Admin ativa — clique para sair"
                >
                  <Unlock className="w-3 h-3" /> ADMIN <LogOut className="w-2.5 h-2.5" />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => {
                    setAuthError(null);
                    setShowAuthBox((v) => !v);
                  }}
                  className="inline-flex items-center gap-1 text-[#FBBF24] hover:text-[#58C4EA] transition-colors"
                  title="Desbloquear sessão administrativa local"
                >
                  <Lock className="w-3 h-3" /> ENTRAR
                </button>
              )}
            </div>
            {authError && isAuthed && <div className="text-[9px] text-[#F87171]">{authError}</div>}
            {showAuthBox && !isAuthed && (
              <form
                onSubmit={(e) => void handleLogin(e)}
                className="space-y-1.5 pt-1 border-t border-[#1D222D]"
              >
                <input
                  type="password"
                  value={tokenInput}
                  onChange={(e) => setTokenInput(e.target.value)}
                  placeholder="Cole o token administrativo"
                  className="studio-input w-full px-1.5 py-1 text-[10px]"
                />
                {authError && <div className="text-[9px] text-[#F87171]">{authError}</div>}
                <button
                  type="submit"
                  disabled={authBusy}
                  className="w-full py-1 rounded bg-[#22A8D8]/16 border border-[#22A8D8]/40 text-[#58C4EA] hover:bg-[#22A8D8]/25 inline-flex items-center justify-center gap-1"
                >
                  <KeyRound className="w-2.5 h-2.5" /> {authBusy ? '...' : 'Autenticar'}
                </button>
                <div className="rounded bg-[#0A0C10] border border-[#242A36] p-1.5 text-[9px] text-[#9BA6B8] space-y-1">
                  <div>
                    {securityStatus.admin_token_configured_via === 'env'
                      ? 'Origem: ADMIN_TOKEN (.env / ambiente)'
                      : `Origem: ${securityStatus.admin_token_file}`}
                  </div>
                  <div className="text-[#C5CDD9] break-all select-all">
                    {securityStatus.first_access_command ||
                      '.venv\\Scripts\\python.exe -m app.core.auth show-status --reveal'}
                  </div>
                </div>
              </form>
            )}
          </div>
        )}

        {isCompact && securityStatus && (
          <button
            type="button"
            onClick={() => {
              if (isAuthed) {
                void handleLogout();
              } else {
                onToggleCollapse();
                setAuthError(null);
                setShowAuthBox(true);
              }
            }}
            disabled={authBusy}
            className={`mx-auto p-1.5 rounded border transition-colors ${
              isAuthed
                ? 'border-[#22C55E]/40 bg-[#22C55E]/10 text-[#4ADE80] hover:text-[#FCA5A5]'
                : 'border-[#F59E0B]/40 bg-[#F59E0B]/10 text-[#FBBF24] hover:text-[#58C4EA]'
            }`}
            title={isAuthed ? 'Sessão Admin ativa — clique para sair' : 'Entrar como Admin'}
          >
            {isAuthed ? <Unlock className="w-3.5 h-3.5" /> : <Lock className="w-3.5 h-3.5" />}
          </button>
        )}

        <div className="flex items-center justify-center gap-2 py-0.5 text-[10px] font-mono-tech">
          <span
            className={`w-2 h-2 rounded-full ${wsConnected ? 'bg-[#22C55E]' : 'bg-[#F59E0B]'}`}
          />
          {!isCompact && (
            <span className="text-[#9BA6B8]">
              {wsConnected ? 'WS TELEMETRIA OK' : 'WS RECONECTANDO'}
            </span>
          )}
        </div>
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop Rail */}
      <aside
        className={`hidden lg:block h-full shrink-0 transition-all duration-200 ${
          collapsed ? 'w-[64px]' : 'w-[228px]'
        }`}
      >
        {renderContent(collapsed)}
      </aside>

      {/* Mobile Slide-Over Drawer */}
      {mobileOpen && (
        <div className="lg:hidden fixed inset-0 z-50 flex">
          <div
            className="fixed inset-0 bg-black/65"
            onClick={onCloseMobile}
            aria-hidden="true"
          />
          <aside className="relative z-10 w-[248px] max-w-[82vw] h-full shadow-2xl">
            {renderContent(false)}
          </aside>
        </div>
      )}
    </>
  );
};
