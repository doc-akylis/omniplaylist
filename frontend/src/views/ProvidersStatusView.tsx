import React, { useEffect, useState } from 'react';
import {
  Archive,
  CheckCircle2,
  KeyRound,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldCheck,
  Tag,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { Dialog } from '../components/ui/Dialog';
import type {
  BackupRecordItem,
  ProvidersHealthResponse,
  SecurityStatusResponse,
  UnifiedTrack,
} from '../types/music';

interface ProvidersStatusViewProps {
  tracks: UnifiedTrack[];
  securityStatus?: SecurityStatusResponse | null;
}

export const ProvidersStatusView: React.FC<ProvidersStatusViewProps> = ({
  tracks,
  securityStatus,
}) => {
  const [health, setHealth] = useState<ProvidersHealthResponse | null>(null);
  const [keys, setKeys] = useState({
    LISTENBRAINZ_TOKEN: '',
    LASTFM_API_KEY: '',
    ACOUSTID_API_KEY: '',
  });
  const [saving, setSaving] = useState(false);
  const [saveMsg, setSaveMsg] = useState<string | null>(null);
  const [saveIsError, setSaveIsError] = useState(false);
  const [discovery, setDiscovery] = useState<{
    lastfm_similar: Array<{ title: string; artist: string; match: number }>;
    tags: string[];
  } | null>(null);

  // Admin Backups state
  const [backups, setBackups] = useState<BackupRecordItem[]>([]);
  const [backupLabel, setBackupLabel] = useState('manual');
  const [backupBusy, setBackupBusy] = useState(false);
  const [backupMsg, setBackupMsg] = useState<string | null>(null);
  const [backupIsError, setBackupIsError] = useState(false);
  const [restoreTarget, setRestoreTarget] = useState<BackupRecordItem | null>(null);

  const firstTrackId = tracks[0]?.id;

  const loadHealth = async () => {
    try {
      const res = await apiClient.getProvidersHealth();
      setHealth(res);
    } catch {
      // Ignore offline
    }
  };

  const loadBackups = async () => {
    try {
      const res = await apiClient.listAdminBackups();
      setBackups(res.backups || []);
      setBackupIsError(false);
    } catch (err) {
      const msg = (err as Error).message || '';
      if (msg.includes('401')) {
        setBackupMsg('Entre como Admin na barra lateral para listar e gerenciar backups locais.');
      }
    }
  };

  useEffect(() => {
    let cancelled = false;
    void apiClient
      .getProvidersHealth()
      .then((res) => {
        if (!cancelled) setHealth(res);
      })
      .catch(() => {});

    if (firstTrackId) {
      void apiClient
        .getDiscovery(firstTrackId)
        .then((d) => {
          if (!cancelled) setDiscovery({ lastfm_similar: d.lastfm_similar, tags: d.tags });
        })
        .catch(() => {
          if (!cancelled) setDiscovery(null);
        });
    }

    if (securityStatus?.admin_authenticated) {
      void apiClient
        .listAdminBackups()
        .then((res) => {
          if (!cancelled) setBackups(res.backups || []);
        })
        .catch(() => {});
    }

    return () => {
      cancelled = true;
    };
  }, [firstTrackId, securityStatus?.admin_authenticated]);

  const handleSaveKeys = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setSaveMsg(null);
    setSaveIsError(false);
    try {
      const res = await apiClient.saveProviderSettings(keys);
      setHealth(res.health);
      setSaveIsError(false);
      setSaveMsg('Chaves salvas em .env e provedores recarregados.');
    } catch (err) {
      const msg = (err as Error).message || '';
      setSaveIsError(true);
      if (msg.includes('HTTP 401')) {
        setSaveMsg(
          'Autenticação administrativa necessária (HTTP 401). Clique em "ENTRAR" na barra lateral e informe o token local.',
        );
      } else {
        setSaveMsg(`Erro ao salvar: ${msg}`);
      }
    } finally {
      setSaving(false);
    }
  };

  const handleCreateBackup = async (e: React.FormEvent) => {
    e.preventDefault();
    setBackupBusy(true);
    setBackupMsg(null);
    setBackupIsError(false);
    try {
      const res = await apiClient.createAdminBackup(backupLabel.trim() || 'manual');
      setBackupMsg(`Backup #${res.backup.id} criado (${res.backup.filename}).`);
      await loadBackups();
    } catch (err) {
      setBackupIsError(true);
      setBackupMsg(`Falha ao criar backup: ${(err as Error).message}`);
    } finally {
      setBackupBusy(false);
    }
  };

  const handleVerifyBackup = async (id: number) => {
    setBackupBusy(true);
    setBackupMsg(null);
    try {
      const res = await apiClient.verifyAdminBackup(id);
      setBackupIsError(!res.ok);
      setBackupMsg(`Verificação Backup #${id}: ${res.status} — ${res.message}`);
      await loadBackups();
    } catch (err) {
      setBackupIsError(true);
      setBackupMsg(`Falha na verificação: ${(err as Error).message}`);
    } finally {
      setBackupBusy(false);
    }
  };

  const handleConfirmRestore = async () => {
    if (!restoreTarget) return;
    setBackupBusy(true);
    setBackupMsg(null);
    try {
      const res = await apiClient.restoreAdminBackup(restoreTarget.id);
      setBackupIsError(!res.restored);
      setBackupMsg(res.message);
      setRestoreTarget(null);
      await loadBackups();
    } catch (err) {
      setBackupIsError(true);
      setBackupMsg(`Falha na restauração: ${(err as Error).message}`);
    } finally {
      setBackupBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      {/* Header Toolbar */}
      <div className="studio-panel p-3.5 flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-[#9BA6B8]">
          Provedores abertos funcionam sem chave por padrão; os opcionais degradam graciosamente até serem configurados no{' '}
          <code className="font-mono-tech text-[#58C4EA]">.env</code>.
        </p>
        <Button
          variant="secondary"
          size="sm"
          leftIcon={<RefreshCw className="w-3.5 h-3.5" />}
          onClick={() => void loadHealth()}
        >
          Verificar Saúde
        </Button>
      </div>

      {/* APIs Grid */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {(health?.providers || []).map((p) => {
          const isActive = p.status === 'active';
          return (
            <div key={p.id} className="studio-panel p-3 flex flex-col justify-between gap-2">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="text-xs font-semibold text-[#EEF1F6]">{p.name}</div>
                  <div className="text-[10px] font-mono-tech text-[#6E798C]">
                    {p.requires_key ? 'Chave Opcional' : 'Sem Chave (Público)'}
                  </div>
                </div>
                <Badge tone={isActive ? 'success' : 'warning'}>
                  {isActive ? 'ATIVO' : 'OPCIONAL'}
                </Badge>
              </div>
              <div className="text-[11px] text-[#9BA6B8]">{p.detail}</div>
            </div>
          );
        })}
      </div>

      {/* Optional Keys + Local DSP Engines */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-3">
        <form
          onSubmit={(e) => void handleSaveKeys(e)}
          className="lg:col-span-7 studio-panel p-4 flex flex-col gap-3"
        >
          <div className="flex items-center gap-2">
            <KeyRound className="w-4 h-4 text-[#F59E0B]" />
            <span className="text-xs font-semibold text-[#EEF1F6] uppercase">
              Configurar Chaves Opcionais (.env)
            </span>
          </div>

          <div className="grid grid-cols-1 gap-2.5 text-xs">
            {[
              {
                key: 'LISTENBRAINZ_TOKEN',
                label: 'LISTENBRAINZ_TOKEN',
                placeholder: 'Token de usuário ListenBrainz para gravações semelhantes',
              },
              {
                key: 'LASTFM_API_KEY',
                label: 'LASTFM_API_KEY',
                placeholder: 'Chave de API Last.fm para tags de gênero e faixas similares',
              },
              {
                key: 'ACOUSTID_API_KEY',
                label: 'ACOUSTID_API_KEY',
                placeholder: 'Chave AcoustID para identificação por impressão digital (fpcalc)',
              },
            ].map((item) => (
              <label key={item.key} className="flex flex-col gap-1">
                <span className="text-[10px] font-mono-tech text-[#9BA6B8]">{item.label}</span>
                <input
                  type="password"
                  value={keys[item.key as keyof typeof keys]}
                  onChange={(e) => setKeys({ ...keys, [item.key]: e.target.value })}
                  placeholder={item.placeholder}
                  className="studio-input px-3 py-2 font-mono-tech text-xs"
                />
              </label>
            ))}
          </div>

          {saveMsg && (
            <div
              className={`text-xs rounded px-3 py-1.5 border ${
                saveIsError
                  ? 'bg-[#EF4444]/12 border-[#EF4444]/35 text-[#FCA5A5]'
                  : 'bg-[#22C55E]/12 border-[#22C55E]/35 text-[#86EFAC]'
              }`}
            >
              {saveMsg}
            </div>
          )}

          <Button
            type="submit"
            variant="primary"
            size="sm"
            disabled={saving}
            leftIcon={<Save className="w-3.5 h-3.5" />}
            className="self-start"
          >
            {saving ? 'Salvando...' : 'Salvar Chaves no .env'}
          </Button>
        </form>

        <div className="lg:col-span-5 studio-panel p-4 flex flex-col gap-3">
          <div className="text-xs font-semibold text-[#EEF1F6] uppercase">
            Motores Locais de Análise DSP
          </div>
          <div className="space-y-2 text-xs font-mono-tech">
            <div className="flex justify-between p-2 studio-inset">
              <span className="text-[#C5CDD9]">FFmpeg + ffprobe</span>
              <span
                className={
                  health?.engines.ffmpeg
                    ? 'text-[#4ADE80] inline-flex items-center gap-1'
                    : 'text-[#F87171]'
                }
              >
                <CheckCircle2 className="w-3.5 h-3.5" />{' '}
                {health?.engines.ffmpeg ? 'PRONTO' : 'AUSENTE'}
              </span>
            </div>
            <div className="flex justify-between p-2 studio-inset">
              <span className="text-[#C5CDD9]">Librosa (Python DSP)</span>
              <span className={health?.engines.librosa ? 'text-[#4ADE80]' : 'text-[#F87171]'}>
                {health?.engines.librosa ? `v${health.engines.librosa}` : 'AUSENTE'}
              </span>
            </div>
            <div className="flex justify-between p-2 studio-inset">
              <span className="text-[#C5CDD9]">Web Audio API + Radix-2 DSP FFT</span>
              <span className="text-[#58C4EA]">BROWSER DSP</span>
            </div>
          </div>

          {discovery && (discovery.tags.length > 0 || discovery.lastfm_similar.length > 0) && (
            <div className="pt-2 border-t border-[#242A36]">
              <div className="text-[11px] font-semibold text-[#C5CDD9] mb-1.5 inline-flex items-center gap-1">
                <Tag className="w-3.5 h-3.5 text-[#8B9CF4]" /> Descoberta Ativa (Last.fm /
                ListenBrainz)
              </div>
              <div className="flex flex-wrap gap-1">
                {discovery.tags.slice(0, 6).map((t) => (
                  <Badge key={t} tone="neutral">
                    #{t}
                  </Badge>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Security & Admin Backups */}
      <div className="studio-panel p-4 flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Archive className="w-4 h-4 text-[#22A8D8]" />
            <span className="text-xs font-semibold text-[#EEF1F6] uppercase">
              Backups Administrativos do Banco SQLite
            </span>
            {securityStatus && (
              <Badge tone={securityStatus.admin_authenticated ? 'success' : 'warning'}>
                {securityStatus.admin_authenticated ? 'Sessão Admin Ativa' : 'Requer Login Admin'}
              </Badge>
            )}
          </div>

          <form onSubmit={(e) => void handleCreateBackup(e)} className="flex items-center gap-2">
            <input
              type="text"
              value={backupLabel}
              onChange={(e) => setBackupLabel(e.target.value)}
              placeholder="Rótulo do backup..."
              aria-label="Rótulo do backup"
              className="studio-input px-2.5 py-1 text-xs w-40"
            />
            <Button
              type="submit"
              variant="secondary"
              size="xs"
              disabled={backupBusy || !securityStatus?.admin_authenticated}
            >
              Criar Backup
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              disabled={backupBusy}
              onClick={() => void loadBackups()}
            >
              Atualizar
            </Button>
          </form>
        </div>

        {backupMsg && (
          <div
            className={`text-xs rounded px-3 py-1.5 border ${
              backupIsError
                ? 'bg-[#EF4444]/12 border-[#EF4444]/35 text-[#FCA5A5]'
                : 'bg-[#22A8D8]/12 border-[#22A8D8]/35 text-[#8BD9F4]'
            }`}
          >
            {backupMsg}
          </div>
        )}

        {backups.length === 0 ? (
          <div className="text-xs text-[#6E798C]">
            {securityStatus?.admin_authenticated
              ? 'Nenhum snapshot encontrado. Crie um backup antes de grandes alterações no acervo.'
              : 'Autentique-se como administrador na barra lateral para listar, verificar ou restaurar backups.'}
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-2">
            {backups.map((b) => (
              <div
                key={b.id}
                className="studio-inset p-2.5 flex flex-col justify-between gap-2 text-xs"
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#EEF1F6] truncate">
                      #{b.id} • {b.filename}
                    </span>
                    <Badge tone={b.status === 'VERIFIED' || b.status === 'CREATED' ? 'success' : 'neutral'}>
                      {b.status}
                    </Badge>
                  </div>
                  <div className="text-[10px] font-mono-tech text-[#9BA6B8] mt-1">
                    {Math.round((b.file_size_bytes || 0) / 1024)} KB • {b.track_count} faixas •{' '}
                    {new Date(b.created_at).toLocaleString()}
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button
                    variant="secondary"
                    size="xs"
                    disabled={backupBusy}
                    leftIcon={<ShieldCheck className="w-3 h-3 text-[#4ADE80]" />}
                    onClick={() => void handleVerifyBackup(b.id)}
                  >
                    Verificar
                  </Button>
                  <Button
                    variant="danger"
                    size="xs"
                    disabled={backupBusy}
                    leftIcon={<RotateCcw className="w-3 h-3" />}
                    onClick={() => setRestoreTarget(b)}
                  >
                    Restaurar
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Restore Confirmation Dialog */}
      <Dialog
        open={Boolean(restoreTarget)}
        onClose={() => setRestoreTarget(null)}
        title="Restaurar backup do SQLite"
        maxWidthClass="max-w-md"
        footer={
          <>
            <Button variant="secondary" size="sm" onClick={() => setRestoreTarget(null)}>
              Cancelar
            </Button>
            <Button
              variant="danger"
              size="sm"
              disabled={backupBusy}
              onClick={() => void handleConfirmRestore()}
            >
              Confirmar restauração
            </Button>
          </>
        }
      >
        <p className="text-xs text-[#C5CDD9]">
          Restaurar o backup{' '}
          <strong className="text-[#EEF1F6]">
            #{restoreTarget?.id} ({restoreTarget?.filename})
          </strong>{' '}
          substituirá o estado atual do banco de dados local. Deseja continuar?
        </p>
      </Dialog>
    </div>
  );
};
