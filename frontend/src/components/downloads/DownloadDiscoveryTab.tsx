import React from 'react';
import {
  AlertTriangle,
  DownloadCloud,
  Pause,
  RefreshCw,
  Search,
  Square,
  Volume2,
} from 'lucide-react';
import type {
  AudioProfile,
  CandidateScoreBreakdown,
  DiscoverySearchResponse,
  GroupedRecording,
} from '../../types/music';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';
import { EmptyState } from '../ui/States';
import { TrackArtwork } from '../ui/TrackArtwork';
import { CATEGORY_LABEL, PERMISSION_TONE } from './downloadConstants';

interface DownloadDiscoveryTabProps {
  searchQuery: string;
  onSearchQueryChange: (val: string) => void;
  searchType: string;
  onSearchTypeChange: (val: string) => void;
  onlyDownloadable: boolean;
  onOnlyDownloadableChange: (val: boolean) => void;
  acqMode: string;
  onAcqModeChange: (val: string) => void;
  acqProfile: string;
  onAcqProfileChange: (val: string) => void;
  profiles: AudioProfile[];
  searching: boolean;
  busy: boolean;
  discoveryRes: DiscoverySearchResponse | null;
  activePreviewUrl: string | null;
  activePreviewLabel: string | null;
  onSearchSubmit: (e: React.FormEvent) => void;
  onTogglePreview: (url: string, label: string) => void;
  onStopPreview: () => void;
  onAcquireGroup: (
    group: GroupedRecording,
    preferredProviderId?: string,
    preferredSourceItemId?: string,
  ) => void;
}

export const DownloadDiscoveryTab: React.FC<DownloadDiscoveryTabProps> = ({
  searchQuery,
  onSearchQueryChange,
  searchType,
  onSearchTypeChange,
  onlyDownloadable,
  onOnlyDownloadableChange,
  acqMode,
  onAcqModeChange,
  acqProfile,
  onAcqProfileChange,
  profiles,
  searching,
  busy,
  discoveryRes,
  activePreviewUrl,
  activePreviewLabel,
  onSearchSubmit,
  onTogglePreview,
  onStopPreview,
  onAcquireGroup,
}) => (
  <div className="space-y-3">
    <form onSubmit={onSearchSubmit} className="studio-panel p-4 space-y-3 text-xs">
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-2">
        <div className="lg:col-span-5 relative">
          <Search className="w-4 h-4 text-[#6E798C] absolute left-2.5 top-2" />
          <input
            value={searchQuery}
            onChange={(e) => onSearchQueryChange(e.target.value)}
            placeholder="Pesquise faixa, artista, álbum, ISRC, remix ou ao vivo..."
            aria-label="Pesquisa multi-fonte de aquisição"
            className="studio-input w-full pl-8 pr-3 py-1.5 text-xs"
          />
        </div>
        <select
          aria-label="Tipo de pesquisa"
          value={searchType}
          onChange={(e) => onSearchTypeChange(e.target.value)}
          className="studio-input lg:col-span-2 px-2.5 py-1.5 text-xs"
        >
          <option value="track">Faixa</option>
          <option value="artist">Artista</option>
          <option value="album">Álbum</option>
          <option value="isrc">ISRC</option>
          <option value="live">Ao Vivo / Live</option>
          <option value="remix">Remix / Rework</option>
        </select>
        <select
          aria-label="Política de aquisição"
          value={acqMode}
          onChange={(e) => onAcqModeChange(e.target.value)}
          className="studio-input lg:col-span-2 px-2.5 py-1.5 text-xs"
          title="Política de seleção automática"
        >
          <option value="ASK_BEFORE_PAID">Perguntar antes de pago</option>
          <option value="AUTO_BEST_SOURCE">Melhor fonte autorizada</option>
          <option value="FREE_AUTHORIZED_ONLY">Apenas gratuito autorizado</option>
        </select>
        <select
          aria-label="Perfil de áudio de destino"
          value={acqProfile}
          onChange={(e) => onAcqProfileChange(e.target.value)}
          className="studio-input lg:col-span-2 px-2.5 py-1.5 text-xs"
        >
          <option value="ORIGINAL">Preservar Original</option>
          {profiles.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
        <Button
          type="submit"
          variant="primary"
          size="sm"
          disabled={searching}
          leftIcon={
            searching ? (
              <RefreshCw className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Search className="w-3.5 h-3.5" />
            )
          }
          className="lg:col-span-1"
        >
          Buscar
        </Button>
      </div>
      <label className="inline-flex items-center gap-2 text-[11px] text-[#C5CDD9] cursor-pointer">
        <input
          type="checkbox"
          checked={onlyDownloadable}
          onChange={(e) => onOnlyDownloadableChange(e.target.checked)}
        />
        Mostrar apenas gravações com download autorizado direto (ocultar fontes apenas catálogo/prévia)
      </label>
    </form>

    {activePreviewUrl && (
      <div className="studio-panel p-2.5 flex items-center justify-between gap-3 border-[#22A8D8]/40">
        <div className="flex items-center gap-2 text-xs text-[#58C4EA] font-mono-tech min-w-0">
          <Volume2 className="w-4 h-4 shrink-0" />
          <span className="truncate">
            Prévia oficial (canal gerenciado): {activePreviewLabel || activePreviewUrl}
          </span>
        </div>
        <Button
          variant="secondary"
          size="xs"
          leftIcon={<Square className="w-3 h-3" />}
          onClick={onStopPreview}
        >
          Parar prévia
        </Button>
      </div>
    )}

    {discoveryRes && (
      <div className="space-y-3">
        <div className="studio-panel p-3 flex flex-wrap items-center gap-2 text-[11px] font-mono-tech">
          <span className="text-[#9BA6B8]">
            {discoveryRes.total_groups} gravações agrupadas ({discoveryRes.downloadable_groups} com
            download autorizado) • {discoveryRes.total_raw_results} resultados brutos:
          </span>
          {discoveryRes.provider_statuses.map((ps) => (
            <Badge
              key={ps.provider_id}
              tone={
                ps.status === 'ok'
                  ? 'success'
                  : ps.status === 'requires_credentials'
                    ? 'info'
                    : 'danger'
              }
              title={ps.error || `${ps.latency_ms}ms`}
            >
              {ps.provider_name}: {ps.status === 'ok' ? `${ps.count}` : ps.status}
            </Badge>
          ))}
        </div>

        {discoveryRes.groups.length === 0 ? (
          <EmptyState
            title="Nenhuma gravação encontrada com os filtros atuais"
            description='Desmarque "apenas download autorizado" para explorar todo o catálogo global.'
          />
        ) : (
          <div className="space-y-3">
            {discoveryRes.groups.map((grp) => {
              const comp = grp.comparison;
              const best = comp?.best_authorized;
              return (
                <div key={grp.group_key} className="studio-panel p-4 space-y-3">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="flex items-start gap-3">
                      <TrackArtwork src={grp.cover_url} alt={grp.title} size="md" />
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="text-sm font-semibold text-[#EEF1F6]">{grp.title}</h3>
                          <Badge tone="accent">{grp.version_type}</Badge>
                          {grp.has_free_download && (
                            <Badge tone="success">DOWNLOAD GRATUITO AUTORIZADO</Badge>
                          )}
                          {!grp.has_free_download && grp.has_commercial_download && (
                            <Badge tone="warning">ENTREGA COMERCIAL (REQUER APROVAÇÃO)</Badge>
                          )}
                          {!grp.has_downloadable_source && (
                            <Badge tone="neutral">APENAS CATÁLOGO / PRÉVIA</Badge>
                          )}
                        </div>
                        <div className="text-xs text-[#C5CDD9]">
                          {grp.artist} {grp.album ? `• ${grp.album}` : ''}
                          {grp.duration_ms ? ` • ${Math.round(grp.duration_ms / 1000)}s` : ''}
                          {grp.isrc ? ` • ISRC ${grp.isrc}` : ''}
                        </div>
                        {comp && (
                          <div className="text-[11px] font-mono-tech text-[#9BA6B8] mt-1">
                            {comp.selection_reason}
                          </div>
                        )}
                      </div>
                    </div>

                    {grp.has_downloadable_source && (
                      <Button
                        variant="primary"
                        size="sm"
                        disabled={busy}
                        onClick={() => onAcquireGroup(grp)}
                        leftIcon={<DownloadCloud className="w-3.5 h-3.5" />}
                      >
                        {best?.requires_payment
                          ? 'Solicitar Aprovação Comercial'
                          : 'Adquirir Melhor Fonte'}
                      </Button>
                    )}
                  </div>

                  {comp && comp.ranked_candidates.length > 0 && (
                    <div className="overflow-x-auto border border-[#242A36] rounded">
                      <table className="w-full text-left text-[11px]">
                        <thead className="bg-[#14171D] text-[#9BA6B8] font-mono-tech uppercase text-[10px]">
                          <tr>
                            <th className="px-2.5 py-1.5">Fonte / Categoria</th>
                            <th className="px-2.5 py-1.5">Permissão</th>
                            <th className="px-2.5 py-1.5">Técnico / Transcode</th>
                            <th className="px-2.5 py-1.5">Score</th>
                            <th className="px-2.5 py-1.5">Ação</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[#1D222D]">
                          {comp.ranked_candidates.map(
                            (cand: CandidateScoreBreakdown, idx: number) => {
                              const isPreviewing =
                                Boolean(cand.preview_url) && activePreviewUrl === cand.preview_url;
                              return (
                                <tr
                                  key={`${cand.provider_id}-${cand.source_item_id}-${idx}`}
                                  className="bg-[#0D0F13]/80"
                                >
                                  <td className="px-2.5 py-2">
                                    <div className="font-semibold text-[#EEF1F6]">
                                      {cand.provider_name}
                                    </div>
                                    <div className="text-[10px] text-[#9BA6B8]">
                                      {CATEGORY_LABEL[cand.category] || cand.category}
                                    </div>
                                  </td>
                                  <td className="px-2.5 py-2">
                                    <Badge tone={PERMISSION_TONE[cand.permission_status] || 'neutral'}>
                                      {cand.permission_status}
                                    </Badge>
                                    {cand.license_info && (
                                      <div
                                        className="text-[10px] text-[#9BA6B8] mt-0.5 truncate max-w-[180px]"
                                        title={cand.license_info}
                                      >
                                        {cand.license_info}
                                      </div>
                                    )}
                                  </td>
                                  <td className="px-2.5 py-2 font-mono-tech">
                                    <div className="text-[#C5CDD9]">
                                      {cand.declared_codec
                                        ? cand.declared_codec.toUpperCase()
                                        : 'N/A'}
                                      {cand.declared_bitrate_kbps
                                        ? ` • ${cand.declared_bitrate_kbps} kbps`
                                        : ''}
                                    </div>
                                    {cand.suspected_transcode && (
                                      <div className="text-[#FBBF24] text-[10px] inline-flex items-center gap-1">
                                        <AlertTriangle className="w-3 h-3" /> Suspeita de transcode
                                      </div>
                                    )}
                                  </td>
                                  <td className="px-2.5 py-2 font-mono-tech">
                                    <span className="font-semibold text-[#58C4EA]">
                                      {cand.total_score}
                                    </span>
                                    <span className="text-[10px] text-[#9BA6B8] block">
                                      T:{cand.technical_score} • C:{cand.reliability_score}
                                    </span>
                                  </td>
                                  <td className="px-2.5 py-2">
                                    <div className="flex items-center gap-1.5">
                                      {cand.preview_url && (
                                        <Button
                                          variant={isPreviewing ? 'primary' : 'secondary'}
                                          size="xs"
                                          onClick={() =>
                                            onTogglePreview(
                                              cand.preview_url!,
                                              `${grp.title} (${cand.provider_name})`,
                                            )
                                          }
                                          leftIcon={
                                            isPreviewing ? (
                                              <Pause className="w-3 h-3" />
                                            ) : (
                                              <Volume2 className="w-3 h-3" />
                                            )
                                          }
                                        >
                                          {isPreviewing ? 'Pausar' : 'Prévia'}
                                        </Button>
                                      )}
                                      {cand.downloadable && (
                                        <Button
                                          variant="secondary"
                                          size="xs"
                                          disabled={busy}
                                          onClick={() =>
                                            onAcquireGroup(
                                              grp,
                                              cand.provider_id,
                                              cand.source_item_id,
                                            )
                                          }
                                        >
                                          {cand.requires_payment ? 'Aprovar/Comprar' : 'Baixar Esta'}
                                        </Button>
                                      )}
                                    </div>
                                  </td>
                                </tr>
                              );
                            },
                          )}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    )}
  </div>
);
