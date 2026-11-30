import React from 'react';
import { Activity, KeyRound } from 'lucide-react';
import type { MusicSourceInfo } from '../../types/music';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';
import { CATEGORY_LABEL } from './downloadConstants';

interface DownloadProvidersTabProps {
  sources: MusicSourceInfo[];
  credentialKeys: string[];
  credInputs: Record<string, string>;
  healthResults: Record<string, string>;
  busy: boolean;
  onToggleSource: (providerId: string, enabled: boolean) => void;
  onTestConnection: (providerId: string) => void;
  onCredInputChange: (key: string, value: string) => void;
  onSaveCredentials: (e: React.FormEvent) => void;
}

export const DownloadProvidersTab: React.FC<DownloadProvidersTabProps> = ({
  sources,
  credentialKeys,
  credInputs,
  healthResults,
  busy,
  onToggleSource,
  onTestConnection,
  onCredInputChange,
  onSaveCredentials,
}) => (
  <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
    <div className="xl:col-span-8 studio-panel p-4 space-y-3">
      <div className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
        Fontes Musicais Registradas ({sources.length})
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
        {sources.map((src) => (
          <div key={src.provider_id} className="studio-inset p-3 space-y-2 text-xs">
            <div className="flex items-start justify-between gap-2">
              <div>
                <div className="font-semibold text-[#EEF1F6]">{src.name}</div>
                <div className="text-[10px] font-mono-tech text-[#58C4EA]">
                  {CATEGORY_LABEL[src.category] || src.category}
                </div>
              </div>
              <label className="inline-flex items-center gap-1.5 text-[11px] text-[#C5CDD9] cursor-pointer">
                <input
                  type="checkbox"
                  checked={src.enabled}
                  onChange={(e) => onToggleSource(src.provider_id, e.target.checked)}
                />
                Ativo
              </label>
            </div>

            <div className="text-[11px] text-[#9BA6B8]">{src.restrictions}</div>
            <div className="flex flex-wrap gap-1.5">
              <Badge tone="neutral">{src.cost_info}</Badge>
              <Badge tone={src.auth_configured ? 'success' : 'warning'}>
                {src.requires_auth
                  ? src.auth_configured
                    ? 'Credenciais OK'
                    : `Falta: ${src.missing_credentials.join(', ')}`
                  : 'Sem Chave'}
              </Badge>
            </div>

            <div className="flex items-center justify-between pt-1">
              <span className="text-[10px] font-mono-tech text-[#6E798C]">
                {src.last_health_status
                  ? `Último check: ${src.last_health_status}`
                  : src.rate_limit_info}
              </span>
              <Button
                variant="secondary"
                size="xs"
                leftIcon={<Activity className="w-3 h-3 text-[#22A8D8]" />}
                onClick={() => onTestConnection(src.provider_id)}
              >
                Testar
              </Button>
            </div>
            {healthResults[src.provider_id] && (
              <div className="text-[10px] font-mono-tech text-[#8BD9F4] bg-[#16191F] border border-[#242A36] rounded px-2 py-1">
                {healthResults[src.provider_id]}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>

    <form
      onSubmit={onSaveCredentials}
      className="xl:col-span-4 studio-panel p-4 space-y-2.5 text-xs"
    >
      <div className="flex items-center gap-2 text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
        <KeyRound className="w-4 h-4 text-[#F59E0B]" /> Credenciais Opcionais (.env)
      </div>
      <p className="text-[11px] text-[#9BA6B8]">
        Tokens são gravados exclusivamente no arquivo{' '}
        <code className="text-[#58C4EA]">.env</code> local e nunca no banco SQLite ou retornados em
        texto claro.
      </p>
      <div className="space-y-2 max-h-[420px] overflow-y-auto pr-1">
        {credentialKeys.map((k) => (
          <label key={k} className="flex flex-col gap-1">
            <span className="text-[10px] font-mono-tech text-[#9BA6B8]">{k}</span>
            <input
              type="password"
              autoComplete="off"
              value={credInputs[k] || ''}
              onChange={(e) => onCredInputChange(k, e.target.value)}
              placeholder="Inserir ou atualizar token (oculto)"
              className="studio-input px-2.5 py-1.5 font-mono-tech text-xs"
            />
          </label>
        ))}
      </div>
      <Button type="submit" variant="primary" size="md" disabled={busy} className="w-full">
        Salvar Credenciais no .env
      </Button>
    </form>
  </div>
);
