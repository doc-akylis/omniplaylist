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
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { AppView, DeckState, SecurityStatusResponse } from '../types/music';

interface SidebarProps {
  activeView: AppView;
  onNavigate: (view: AppView) => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  wsConnected: boolean;
  deckA: DeckState;
  deckB: DeckState;
  securityStatus?: SecurityStatusResponse | null;
  onSecurityRefresh?: () => Promise<void> | void;
}

const NAV_ITEMS: Array<{ id: AppView; label: string; sub: string; icon: React.FC<{ className?: string }> }> = [
  { id: 'dj-mode', label: 'DJ Mode Pro', sub: 'Decks A/B & Transition', icon: Disc3 },
  { id: 'spectrum', label: 'Spectrum & DSP', sub: 'FFT 8192 & Qualidade', icon: Activity },
  { id: 'quality-dashboard', label: 'Quality Dashboard', sub: 'Acervo & Car Audio', icon: ShieldCheck },
  { id: 'playlists', label: 'Playlists & Flow', sub: 'Manager & Sequencer', icon: ListMusic },
  { id: 'downloads', label: 'Download Studio', sub: 'Fila, Upgrade & Perfis', icon: DownloadCloud },
  { id: 'search', label: 'Busca Omni', sub: '8 APIs Ao Vivo', icon: Globe },
  { id: 'library', label: 'Biblioteca Beets', sub: 'Tags, Lotes & A/B', icon: Database },
  { id: 'providers', label: 'Status & APIs', sub: 'Provedores & Chaves', icon: PlugZap },
];

export const Sidebar: React.FC<SidebarProps> = ({
  activeView,
  onNavigate,
  collapsed,
  onToggleCollapse,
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

  const isLan = securityStatus?.exposure_mode === 'LAN_EXPOSED';
  const isAuthed = Boolean(securityStatus?.admin_authenticated);

  return (
    <aside
      className={`h-screen sticky top-0 flex flex-col justify-between bg-[#0E1118] border-r border-[#1A202C] transition-all duration-200 shrink-0 ${
        collapsed ? 'w-[68px]' : 'w-[232px]'
      }`}
    >
      <div className="overflow-y-auto">
        <div className="h-14 px-3 flex items-center justify-between border-b border-[#1A202C]">
          {!collapsed && (
            <div className="flex items-center gap-2 min-w-0">
              <div className="w-7 h-7 rounded bg-cyan-500/15 border border-cyan-500/40 flex items-center justify-center shrink-0">
                <Radio className="w-4 h-4 text-cyan-400" />
              </div>
              <div className="truncate">
                <div className="text-xs font-bold tracking-wide text-white uppercase">OmniPlaylist</div>
                <div className="text-[10px] font-mono-tech text-cyan-400">STUDIO 2.2.0</div>
              </div>
            </div>
          )}
          <button
            onClick={onToggleCollapse}
            className="p-1.5 rounded hover:bg-[#1A202C] text-slate-400 hover:text-white transition-colors mx-auto"
            title={collapsed ? 'Expandir barra lateral' : 'Recolher barra lateral'}
          >
            {collapsed ? <ChevronRight className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
          </button>
        </div>

        <nav className="p-2 flex flex-col gap-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeView === item.id;
            return (
              <button
                key={item.id}
                onClick={() => onNavigate(item.id)}
                className={`w-full flex items-center gap-3 px-2.5 py-2 rounded-md text-left transition-all border ${
                  active
                    ? 'bg-cyan-500/12 border-cyan-500/40 text-white'
                    : 'bg-transparent border-transparent text-slate-400 hover:bg-[#151A24] hover:text-slate-200'
                }`}
                title={collapsed ? item.label : undefined}
              >
                <Icon className={`w-4 h-4 shrink-0 ${active ? 'text-cyan-400' : 'text-slate-400'}`} />
                {!collapsed && (
                  <div className="min-w-0">
                    <div className="text-xs font-semibold truncate">{item.label}</div>
                    <div className="text-[10px] text-slate-500 truncate">{item.sub}</div>
                  </div>
                )}
              </button>
            );
          })}
        </nav>
      </div>

      <div className="p-2.5 border-t border-[#1A202C] flex flex-col gap-2">
        {!collapsed && (
          <div className="bg-[#0B0D12] border border-[#1A202C] rounded p-2 text-[10px] font-mono-tech space-y-1">
            <div className="flex items-center justify-between">
              <span className="text-cyan-400 font-bold">DECK A</span>
              <span className={deckA.isPlaying ? 'text-emerald-400' : 'text-slate-500'}>
                {deckA.isPlaying ? '● LIVE' : 'IDLE'}
              </span>
            </div>
            <div className="text-slate-300 truncate">{deckA.track?.title || 'Sem faixa'}</div>
            <div className="flex items-center justify-between pt-1 border-t border-[#1A202C]">
              <span className="text-amber-400 font-bold">DECK B</span>
              <span className={deckB.isPlaying ? 'text-emerald-400' : 'text-slate-500'}>
                {deckB.isPlaying ? '● LIVE' : 'IDLE'}
              </span>
            </div>
            <div className="text-slate-300 truncate">{deckB.track?.title || 'Sem faixa'}</div>
          </div>
        )}

        {!collapsed && securityStatus && (
          <div className="bg-[#0B0D12] border border-[#1A202C] rounded p-2 text-[10px] font-mono-tech space-y-1.5">
            <div className="flex items-center justify-between gap-1">
              <span
                className={`inline-flex items-center gap-1 font-semibold ${
                  isLan ? 'text-amber-300' : 'text-emerald-300'
                }`}
                title={`Bind: ${securityStatus.bind_host}`}
              >
                {isLan ? <ShieldAlert className="w-3 h-3" /> : <ShieldCheck className="w-3 h-3" />}
                {isLan ? 'LAN EXPOSED' : 'LOCAL ONLY'}
              </span>
              {isAuthed ? (
                <button
                  onClick={handleLogout}
                  disabled={authBusy}
                  className="inline-flex items-center gap-1 text-emerald-400 hover:text-rose-300 transition-colors"
                  title="Sessão Admin ativa — clique para sair"
                >
                  <Unlock className="w-3 h-3" /> ADMIN <LogOut className="w-2.5 h-2.5" />
                </button>
              ) : (
                <button
                  onClick={() => {
                    setAuthError(null);
                    setShowAuthBox((v) => !v);
                  }}
                  className="inline-flex items-center gap-1 text-amber-300 hover:text-cyan-300 transition-colors"
                  title="Desbloquear sessão administrativa local"
                >
                  <Lock className="w-3 h-3" /> ENTRAR
                </button>
              )}
            </div>
            {authError && isAuthed && <div className="text-[9px] text-rose-400">{authError}</div>}
            {showAuthBox && !isAuthed && (
              <form onSubmit={handleLogin} className="space-y-1.5 pt-1 border-t border-[#1A202C]">
                <input
                  type="password"
                  value={tokenInput}
                  onChange={(e) => setTokenInput(e.target.value)}
                  placeholder="Cole o token administrativo"
                  className="w-full px-1.5 py-1 rounded bg-[#12161F] border border-[#242C3D] text-[10px] text-white"
                />
                {authError && <div className="text-[9px] text-rose-400">{authError}</div>}
                <button
                  type="submit"
                  disabled={authBusy}
                  className="w-full py-1 rounded bg-cyan-500/20 border border-cyan-500/40 text-cyan-300 hover:bg-cyan-500/30 inline-flex items-center justify-center gap-1"
                >
                  <KeyRound className="w-2.5 h-2.5" /> {authBusy ? '...' : 'Autenticar'}
                </button>
                <div className="rounded bg-[#080A0F] border border-[#1E2634] p-1.5 text-[9px] text-slate-400 space-y-1">
                  <div>
                    {securityStatus.admin_token_configured_via === 'env'
                      ? 'Origem: ADMIN_TOKEN (.env / ambiente)'
                      : `Origem: ${securityStatus.admin_token_file}`}
                  </div>
                  <div className="text-slate-300 break-all select-all">
                    {securityStatus.first_access_command ||
                      '.venv\\Scripts\\python.exe -m app.core.auth show-status --reveal'}
                  </div>
                </div>
              </form>
            )}
          </div>
        )}

        {collapsed && securityStatus && (
          <button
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
                ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-400 hover:text-rose-300'
                : 'border-amber-500/40 bg-amber-500/10 text-amber-300 hover:text-cyan-300'
            }`}
            title={isAuthed ? 'Sessão Admin ativa — clique para sair' : 'Entrar como Admin'}
          >
            {isAuthed ? <Unlock className="w-3.5 h-3.5" /> : <Lock className="w-3.5 h-3.5" />}
          </button>
        )}

        <div className="flex items-center justify-center gap-2 py-1 text-[10px] font-mono-tech">
          <span className={`w-2 h-2 rounded-full ${wsConnected ? 'bg-emerald-400 animate-pulse' : 'bg-amber-500'}`} />
          {!collapsed && (
            <span className="text-slate-400">{wsConnected ? 'WS TELEMETRIA OK' : 'WS RECONECTANDO'}</span>
          )}
        </div>
      </div>
    </aside>
  );
};
