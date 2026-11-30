import React, { useMemo, useState } from 'react';
import {
  Activity,
  ArrowDownUp,
  CopyCheck,
  Fingerprint,
  Gauge,
  GitCompare,
  Layers,
  ListPlus,
  Loader2,
  Play,
  RefreshCw,
  Save,
  Search,
  ShieldCheck,
  Waves,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { AbComparisonModal } from '../components/AbComparisonModal';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { EmptyState } from '../components/ui/States';
import { TrackArtwork } from '../components/ui/TrackArtwork';
import { useOptionalPlayer } from '../context/playerContextValue';
import type { AbComparisonResponse, DuplicateGroup, UnifiedTrack } from '../types/music';
import { getCamelotColor } from '../utils/camelot';

interface LibraryManagerViewProps {
  tracks: UnifiedTrack[];
  wsLastEvent: Record<string, unknown> | null;
  qualityFilter?: string;
  onClearQualityFilter?: () => void;
  onInspectInSpectrum?: (trackId: number) => void;
  onRefreshTracks: () => void;
}

type SortCol = 'title' | 'bpm' | 'camelot' | 'codec' | 'score';

const QUICK_FILTERS: Array<{ id: string; label: string }> = [
  { id: 'ALL', label: 'Todas' },
  { id: 'COMPLETE', label: 'Completas' },
  { id: 'PREVIEW', label: 'Previews' },
  { id: 'LOSSLESS_SOURCE', label: 'Lossless' },
  { id: 'FAKE_UPSCALE', label: 'Fake Upscale' },
  { id: 'UNANALYZED', label: 'Sem Análise' },
];

export const LibraryManagerView: React.FC<LibraryManagerViewProps> = ({
  tracks,
  wsLastEvent,
  qualityFilter = 'ALL',
  onClearQualityFilter,
  onInspectInSpectrum,
  onRefreshTracks,
}) => {
  const [selectedId, setSelectedId] = useState<number | null>(tracks[0]?.id ?? null);
  const [searchQuery, setSearchQuery] = useState('');
  const [localFilter, setLocalFilter] = useState<string>('ALL');
  const [sortCol, setSortCol] = useState<SortCol>('title');
  const [sortAsc, setSortAsc] = useState(true);
  const [checkedIds, setCheckedIds] = useState<Set<number>>(new Set());
  const [compareTrackId, setCompareTrackId] = useState<string>('');
  const [abCompare, setAbCompare] = useState<AbComparisonResponse | null>(null);
  const [formState, setFormState] = useState<{
    trackId: number | null;
    values: {
      title: string;
      artist: string;
      album: string;
      genres_raw: string;
      release_year: string;
      isrc: string;
      bpm: string;
      key: string;
    };
  }>({
    trackId: null,
    values: {
      title: '',
      artist: '',
      album: '',
      genres_raw: '',
      release_year: '',
      isrc: '',
      bpm: '',
      key: '',
    },
  });
  const [duplicates, setDuplicates] = useState<DuplicateGroup[]>([]);
  const [showDuplicates, setShowDuplicates] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const player = useOptionalPlayer();

  const activeFilter = qualityFilter !== 'ALL' ? qualityFilter : localFilter;

  const selected = useMemo(
    () => tracks.find((t) => t.id === selectedId) || tracks[0] || null,
    [tracks, selectedId],
  );

  const form = useMemo(() => {
    if (!selected) return formState.values;
    if (formState.trackId === selected.id) return formState.values;
    return {
      title: selected.title || '',
      artist: selected.artist || '',
      album: selected.album || '',
      genres_raw: selected.genres_raw || '',
      release_year: selected.release_year ? String(selected.release_year) : '',
      isrc: selected.isrc || '',
      bpm: selected.bpm ? String(selected.bpm) : '',
      key: selected.key || selected.camelot_code || '',
    };
  }, [selected, formState]);

  const setForm = (
    updater:
      | typeof formState.values
      | ((prev: typeof formState.values) => typeof formState.values),
  ) => {
    const tid = selected?.id ?? null;
    setFormState((prev) => {
      const base = prev.trackId === tid ? prev.values : form;
      const next = typeof updater === 'function' ? updater(base) : updater;
      return { trackId: tid, values: next };
    });
  };

  const handleSelectTrack = (t: UnifiedTrack) => {
    setSelectedId(t.id);
    setFormState({
      trackId: t.id,
      values: {
        title: t.title || '',
        artist: t.artist || '',
        album: t.album || '',
        genres_raw: t.genres_raw || '',
        release_year: t.release_year ? String(t.release_year) : '',
        isrc: t.isrc || '',
        bpm: t.bpm ? String(t.bpm) : '',
        key: t.key || t.camelot_code || '',
      },
    });
  };

  const displayedTracks = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const filtered = tracks.filter((t) => {
      if (activeFilter !== 'ALL') {
        if (activeFilter === 'COMPLETE' && !(t.local_path && !t.is_preview)) return false;
        if (activeFilter === 'PREVIEW' && !(t.is_preview || (!t.local_path && t.preview_url)))
          return false;
        if (activeFilter === 'LOSSLESS_SOURCE' && t.source_classification !== 'LOSSLESS_SOURCE')
          return false;
        if (activeFilter === 'LOSSY_SOURCE' && t.source_classification !== 'LOSSY_SOURCE')
          return false;
        if (
          activeFilter === 'UNKNOWN_SOURCE' &&
          (t.source_classification || 'UNKNOWN_SOURCE') !== 'UNKNOWN_SOURCE'
        )
          return false;
        if (
          activeFilter === 'FAKE_UPSCALE' &&
          !(
            t.is_fake_upscale ||
            t.upscale_status === 'LIKELY_UPSCALE' ||
            t.upscale_status === 'SUSPECTED_UPSCALE'
          )
        )
          return false;
        if (activeFilter === 'CORRUPTED' && !t.is_corrupted) return false;
        if (activeFilter === 'CLIPPING' && (t.clipping_count || 0) <= 0) return false;
        if (
          activeFilter === 'CRITICAL_PEAK' &&
          !(t.true_peak_dbfs != null && t.true_peak_dbfs > -0.1)
        )
          return false;
        if (activeFilter === 'UNANALYZED' && Boolean(t.quality_analyzed_at)) return false;
        if (
          activeFilter === 'UPGRADE_AVAILABLE' &&
          !(
            t.is_preview ||
            t.is_fake_upscale ||
            (t.bitrate_kbps != null && t.bitrate_kbps > 0 && t.bitrate_kbps < 256)
          )
        )
          return false;
      }

      if (!q) return true;
      return `${t.title} ${t.artist} ${t.album || ''} ${t.isrc || ''} ${t.camelot_code || ''} ${
        t.codec || ''
      } ${t.genres_raw}`
        .toLowerCase()
        .includes(q);
    });

    return [...filtered].sort((a, b) => {
      let cmp = 0;
      if (sortCol === 'title') cmp = a.title.localeCompare(b.title);
      else if (sortCol === 'bpm') cmp = (a.bpm || 0) - (b.bpm || 0);
      else if (sortCol === 'camelot')
        cmp = (a.camelot_code || '').localeCompare(b.camelot_code || '');
      else if (sortCol === 'codec') cmp = (a.codec || '').localeCompare(b.codec || '');
      else if (sortCol === 'score') cmp = (a.car_audio_score || 0) - (b.car_audio_score || 0);
      return sortAsc ? cmp : -cmp;
    });
  }, [tracks, activeFilter, searchQuery, sortCol, sortAsc]);

  const toggleSort = (col: SortCol) => {
    if (sortCol === col) setSortAsc(!sortAsc);
    else {
      setSortCol(col);
      setSortAsc(true);
    }
  };

  const toggleCheck = (id: number) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const allVisibleChecked =
    displayedTracks.length > 0 && displayedTracks.every((t) => checkedIds.has(t.id));

  const toggleAllVisible = () => {
    if (allVisibleChecked) {
      setCheckedIds(new Set());
    } else {
      setCheckedIds(new Set(displayedTracks.map((t) => t.id)));
    }
  };

  const handleQueueChecked = async () => {
    if (!player || checkedIds.size === 0) return;
    const ids = displayedTracks.filter((t) => checkedIds.has(t.id)).map((t) => t.id);
    if (ids.length === 0) return;
    await player.addToQueue(ids);
    setFeedback(`${ids.length} faixa(s) adicionada(s) à fila global.`);
    setCheckedIds(new Set());
  };

  const handleSaveMetadata = async () => {
    if (!selected) return;
    setBusy('save');
    setFeedback(null);
    try {
      await apiClient.updateTrack(selected.id, {
        title: form.title,
        artist: form.artist,
        album: form.album || null,
        genres_raw: form.genres_raw,
        release_year: form.release_year ? Number(form.release_year) : null,
        isrc: form.isrc || null,
        bpm: form.bpm ? Number(form.bpm) : null,
        key: form.key || null,
      });
      setFeedback('Metadados atualizados no SQLite.');
      onRefreshTracks();
    } catch (err) {
      setFeedback(`Erro ao salvar: ${(err as Error).message}`);
    } finally {
      setBusy(null);
    }
  };

  const handleSingleAction = async (
    kind: 'enrich' | 'acoustid' | 'tech' | 'musical' | 'quality',
  ) => {
    if (!selected) return;
    setBusy(kind);
    setFeedback(null);
    try {
      if (kind === 'enrich') {
        const res = await apiClient.enrichTrack(selected.id, true);
        const sources = Array.isArray(res.sources_used) ? res.sources_used.join(', ') : '';
        setFeedback(`Enriquecido via: ${sources || 'cache/sem novas fontes'}`);
      } else if (kind === 'acoustid') {
        const res = await apiClient.identifyAcoustId(selected.id);
        setFeedback(
          res.identified
            ? `AcoustID identificado (${Math.round((res.score || 0) * 100)}%): ${res.artist} - ${res.title}`
            : res.reason || 'Sem correspondência AcoustID',
        );
      } else if (kind === 'tech') {
        await apiClient.analyzeTechnical(selected.id, true);
        setFeedback('Análise técnica FFmpeg concluída.');
      } else if (kind === 'musical') {
        await apiClient.analyzeMusical(selected.id, true);
        setFeedback('Análise musical Librosa concluída.');
      } else {
        const rep = await apiClient.analyzeTrackQuality(selected.id, true);
        setFeedback(
          `Qualidade: ${rep.quality_intelligence.source_classification} • Car Score ${
            rep.quality_intelligence.car_audio_score ?? '—'
          }/100`,
        );
      }
      onRefreshTracks();
    } catch (err) {
      setFeedback(`Erro: ${(err as Error).message}`);
    } finally {
      setBusy(null);
    }
  };

  const handleBatch = async (kind: 'enrich' | 'tech' | 'musical' | 'quality') => {
    setBusy(`batch_${kind}`);
    setFeedback(null);
    try {
      if (kind === 'enrich') {
        const res = await apiClient.enrichLibrary(false);
        setFeedback(res.message);
      } else if (kind === 'tech') {
        const res = await apiClient.analyzeLibraryTechnical(false);
        setFeedback(res.message);
      } else if (kind === 'musical') {
        const res = await apiClient.analyzeLibraryMusical(false);
        setFeedback(res.message);
      } else {
        const res = await apiClient.analyzeLibraryQuality(false);
        setFeedback(res.message);
      }
    } catch (err) {
      setFeedback(`Erro em lote: ${(err as Error).message}`);
    } finally {
      setBusy(null);
    }
  };

  const scanDuplicates = async () => {
    setBusy('dups');
    try {
      const res = await apiClient.getDuplicates();
      setDuplicates(res.duplicate_groups || []);
      setShowDuplicates(true);
    } finally {
      setBusy(null);
    }
  };

  const mergeGroup = async (group: DuplicateGroup) => {
    setBusy('merge');
    try {
      await apiClient.mergeDuplicates(
        group.primary.id,
        group.candidates.map((c) => c.id),
      );
      onRefreshTracks();
      await scanDuplicates();
      setFeedback(`Mescladas ${group.candidates.length} duplicatas em "${group.primary.title}".`);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      {/* Search, Filters & Batch Actions */}
      <div className="studio-panel p-3 flex flex-col gap-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="relative flex-1 min-w-[220px] max-w-md">
            <Search className="w-3.5 h-3.5 text-[#6E798C] absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Buscar título, artista, álbum, ISRC, Camelot..."
              aria-label="Filtrar biblioteca"
              className="studio-input w-full pl-8 pr-3 py-1.5 text-xs"
            />
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              variant="secondary"
              size="xs"
              disabled={busy !== null}
              onClick={() => void handleBatch('quality')}
              leftIcon={<ShieldCheck className="w-3.5 h-3.5 text-[#4ADE80]" />}
            >
              Qualidade Lote
            </Button>
            <Button
              variant="secondary"
              size="xs"
              disabled={busy !== null}
              onClick={() => void handleBatch('enrich')}
              leftIcon={<RefreshCw className="w-3.5 h-3.5 text-[#58C4EA]" />}
            >
              Enriquecer Lote
            </Button>
            <Button
              variant="secondary"
              size="xs"
              disabled={busy !== null}
              onClick={() => void handleBatch('tech')}
              leftIcon={<Gauge className="w-3.5 h-3.5 text-[#22A8D8]" />}
            >
              FFmpeg Lote
            </Button>
            <Button
              variant="secondary"
              size="xs"
              disabled={busy !== null}
              onClick={() => void handleBatch('musical')}
              leftIcon={<Waves className="w-3.5 h-3.5 text-[#8B9CF4]" />}
            >
              Librosa Lote
            </Button>
            <Button
              variant="secondary"
              size="xs"
              disabled={busy !== null}
              onClick={() => void scanDuplicates()}
              leftIcon={<CopyCheck className="w-3.5 h-3.5 text-[#FBBF24]" />}
            >
              Duplicatas
            </Button>
          </div>
        </div>

        {/* Filter Chips & Multi-select Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-[#242A36]">
          <div className="flex flex-wrap items-center gap-1.5">
            {qualityFilter !== 'ALL' && onClearQualityFilter ? (
              <button
                type="button"
                onClick={onClearQualityFilter}
                className="px-2 py-0.5 rounded text-[11px] font-mono-tech bg-[#22A8D8]/16 text-[#58C4EA] border border-[#22A8D8]/40 inline-flex items-center gap-1"
              >
                Filtro Dashboard: {qualityFilter} ({displayedTracks.length}) <X className="w-3 h-3" />
              </button>
            ) : (
              QUICK_FILTERS.map((f) => (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => setLocalFilter(f.id)}
                  className={`px-2 py-0.5 rounded text-[11px] border transition-colors ${
                    activeFilter === f.id
                      ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#58C4EA]'
                      : 'bg-[#1C2028] border-[#282E3A] text-[#9BA6B8] hover:text-[#EEF1F6]'
                  }`}
                >
                  {f.label}
                </button>
              ))
            )}
          </div>

          {checkedIds.size > 0 && (
            <div className="flex items-center gap-2 text-xs">
              <Badge tone="accent">{checkedIds.size} selecionada(s)</Badge>
              {player && (
                <Button
                  variant="primary"
                  size="xs"
                  leftIcon={<ListPlus className="w-3.5 h-3.5" />}
                  onClick={() => void handleQueueChecked()}
                >
                  Adicionar à Fila
                </Button>
              )}
              <Button variant="ghost" size="xs" onClick={() => setCheckedIds(new Set())}>
                Limpar
              </Button>
            </div>
          )}
        </div>
      </div>

      {/* Feedback / WS Banner */}
      {(wsLastEvent || feedback) && (
        <div className="studio-panel px-3 py-2 flex items-center justify-between text-xs font-mono-tech border-l-2 border-l-[#22A8D8]">
          <span className="text-[#8BD9F4]">
            {feedback || `Evento WS: ${JSON.stringify(wsLastEvent)}`}
          </span>
          {busy && <Loader2 className="w-4 h-4 animate-spin text-[#22A8D8]" />}
        </div>
      )}

      {/* Duplicate Clusters Panel */}
      {showDuplicates && (
        <div className="studio-panel p-3 flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-[#FBBF24] uppercase">
              Grupos de Duplicatas Detectados ({duplicates.length})
            </span>
            <Button variant="ghost" size="xs" onClick={() => setShowDuplicates(false)}>
              Fechar
            </Button>
          </div>
          {duplicates.length === 0 ? (
            <div className="text-xs text-[#4ADE80]">Nenhuma duplicata encontrada na biblioteca.</div>
          ) : (
            <div className="space-y-2">
              {duplicates.map((g) => (
                <div
                  key={g.primary.id}
                  className="studio-inset p-2.5 flex items-center justify-between gap-2"
                >
                  <div className="text-xs">
                    <span className="font-semibold text-[#EEF1F6]">{g.primary.title}</span> —{' '}
                    <span className="text-[#9BA6B8]">{g.primary.artist}</span>{' '}
                    <span className="text-[#FBBF24] font-mono-tech">({g.count} cópias)</span>
                  </div>
                  <Button variant="primary" size="xs" onClick={() => void mergeGroup(g)}>
                    Mesclar no Principal
                  </Button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Main Split: Library Table + Beets Inspector */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
        <div className="xl:col-span-7 studio-panel p-3 overflow-x-auto max-h-[560px] overflow-y-auto">
          {displayedTracks.length === 0 ? (
            <EmptyState
              title="Nenhuma faixa corresponde aos filtros"
              description="Ajuste a busca ou limpe o filtro ativo para visualizar todo o acervo."
            />
          ) : (
            <table className="w-full text-left border-collapse text-xs">
              <thead className="bg-[#14171D] sticky top-0 text-[10px] font-mono-tech text-[#9BA6B8] uppercase border-b border-[#282E3A]">
                <tr>
                  <th className="py-2 px-2 w-7">
                    <input
                      type="checkbox"
                      aria-label="Selecionar todas as faixas visíveis"
                      checked={allVisibleChecked}
                      onChange={toggleAllVisible}
                    />
                  </th>
                  <th
                    className="py-2 px-2 cursor-pointer hover:text-[#EEF1F6]"
                    onClick={() => toggleSort('title')}
                  >
                    <span className="inline-flex items-center gap-1">
                      Faixa <ArrowDownUp className="w-3 h-3" />
                    </span>
                  </th>
                  <th
                    className="py-2 px-2 cursor-pointer hover:text-[#EEF1F6]"
                    onClick={() => toggleSort('codec')}
                  >
                    Codec
                  </th>
                  <th
                    className="py-2 px-2 cursor-pointer hover:text-[#EEF1F6]"
                    onClick={() => toggleSort('bpm')}
                  >
                    BPM
                  </th>
                  <th
                    className="py-2 px-2 cursor-pointer hover:text-[#EEF1F6]"
                    onClick={() => toggleSort('camelot')}
                  >
                    Key
                  </th>
                  <th
                    className="py-2 px-2 cursor-pointer hover:text-[#EEF1F6]"
                    onClick={() => toggleSort('score')}
                  >
                    Car
                  </th>
                  <th className="py-2 px-2 text-right">Ações</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1D222D]">
                {displayedTracks.map((t) => {
                  const isSel = selected?.id === t.id;
                  return (
                    <tr
                      key={t.id}
                      onClick={() => handleSelectTrack(t)}
                      className={`cursor-pointer transition-colors ${
                        isSel ? 'bg-[#22A8D8]/12' : 'hover:bg-[#1C2028]'
                      }`}
                    >
                      <td className="py-2 px-2" onClick={(e) => e.stopPropagation()}>
                        <input
                          type="checkbox"
                          aria-label={`Selecionar ${t.title}`}
                          checked={checkedIds.has(t.id)}
                          onChange={() => toggleCheck(t.id)}
                        />
                      </td>
                      <td className="py-2 px-2 max-w-[230px]">
                        <div className="flex items-center gap-2">
                          <TrackArtwork
                            src={t.hd_cover_url || t.cover_url}
                            alt={t.title}
                            size="xs"
                          />
                          <div className="min-w-0">
                            <div className="font-medium text-[#EEF1F6] truncate">{t.title}</div>
                            <div className="text-[10px] text-[#9BA6B8] truncate">
                              {t.artist} {t.album ? `• ${t.album}` : ''}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td className="py-2 px-2 font-mono-tech text-[10px] text-[#9BA6B8]">
                        {t.codec ? t.codec.toUpperCase() : '—'}
                      </td>
                      <td className="py-2 px-2 font-mono-tech text-[#C5CDD9]">
                        {t.bpm ? t.bpm.toFixed(1) : '—'}
                      </td>
                      <td className="py-2 px-2">
                        <span
                          className="px-1.5 py-0.5 rounded text-[10px] font-mono-tech font-bold text-[#0D0F13]"
                          style={{ backgroundColor: getCamelotColor(t.camelot_code) }}
                        >
                          {t.camelot_code || '—'}
                        </span>
                      </td>
                      <td className="py-2 px-2 font-mono-tech text-[11px] text-[#C5CDD9]">
                        {t.car_audio_score != null ? t.car_audio_score : '—'}
                      </td>
                      <td
                        className="py-2 px-2 text-right whitespace-nowrap"
                        onClick={(ev) => ev.stopPropagation()}
                      >
                        <div className="inline-flex items-center gap-1">
                          {player && (
                            <>
                              <button
                                type="button"
                                onClick={() => void player.playTrack(t.id, { trackHint: t })}
                                aria-label={`Reproduzir ${t.title}`}
                                title="Reproduzir no Player Global"
                                className="p-1 rounded bg-[#22A8D8]/16 text-[#58C4EA] border border-[#22A8D8]/35 hover:bg-[#22A8D8]/25"
                              >
                                <Play className="w-3 h-3 fill-current" />
                              </button>
                              <button
                                type="button"
                                onClick={() => void player.addToQueue([t.id])}
                                aria-label={`Adicionar ${t.title} à fila`}
                                title="Adicionar à fila"
                                className="p-1 rounded bg-[#1C2028] text-[#C5CDD9] border border-[#282E3A] hover:text-[#EEF1F6]"
                              >
                                <ListPlus className="w-3 h-3" />
                              </button>
                            </>
                          )}
                          {onInspectInSpectrum && (
                            <button
                              type="button"
                              onClick={() => onInspectInSpectrum(t.id)}
                              aria-label={`Inspecionar ${t.title} no Spectrum`}
                              title="Abrir no Spectrum Inspector"
                              className="p-1 rounded bg-[#1C2028] text-[#9BA6B8] border border-[#282E3A] hover:text-[#58C4EA]"
                            >
                              <Activity className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>

        {/* Right Side: Beets Tag Editor & Enrichment Actions */}
        <div className="xl:col-span-5 studio-panel p-3 flex flex-col gap-3">
          {!selected ? (
            <EmptyState
              title="Nenhuma faixa selecionada"
              description="Selecione uma faixa à esquerda para inspecionar e editar metadados."
            />
          ) : (
            <>
              <div className="flex items-center gap-3 pb-2.5 border-b border-[#242A36]">
                <TrackArtwork
                  src={selected.hd_cover_url || selected.cover_url}
                  alt={selected.title}
                  size="lg"
                />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-semibold text-[#EEF1F6] truncate">
                    {selected.title}
                  </div>
                  <div className="text-xs text-[#9BA6B8] truncate">{selected.artist}</div>
                  <div className="text-[10px] font-mono-tech text-[#6E798C] truncate">
                    MBID: {selected.musicbrainz_recording_id || '—'} • AcoustID:{' '}
                    {selected.acoustid_id || '—'}
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-1.5">
                <Button
                  variant="secondary"
                  size="xs"
                  disabled={busy !== null}
                  onClick={() => void handleSingleAction('enrich')}
                  leftIcon={<RefreshCw className="w-3.5 h-3.5 text-[#4ADE80]" />}
                >
                  MusicBrainz + LRCLIB
                </Button>
                <Button
                  variant="secondary"
                  size="xs"
                  disabled={busy !== null || !selected.local_path}
                  onClick={() => void handleSingleAction('acoustid')}
                  leftIcon={<Fingerprint className="w-3.5 h-3.5 text-[#FBBF24]" />}
                >
                  Identificar AcoustID
                </Button>
                <Button
                  variant="secondary"
                  size="xs"
                  disabled={busy !== null || !selected.local_path}
                  onClick={() => void handleSingleAction('tech')}
                  leftIcon={<Gauge className="w-3.5 h-3.5 text-[#22A8D8]" />}
                >
                  Analisar FFmpeg
                </Button>
                <Button
                  variant="secondary"
                  size="xs"
                  disabled={busy !== null || !selected.local_path}
                  onClick={() => void handleSingleAction('musical')}
                  leftIcon={<Layers className="w-3.5 h-3.5 text-[#8B9CF4]" />}
                >
                  Analisar Librosa
                </Button>
                <Button
                  variant="secondary"
                  size="xs"
                  disabled={busy !== null}
                  onClick={() => void handleSingleAction('quality')}
                  leftIcon={<ShieldCheck className="w-3.5 h-3.5 text-[#58C4EA]" />}
                  className="col-span-2"
                >
                  Analisar Qualidade (Proveniência + Fake Upscale + Car Score)
                </Button>
              </div>

              <div className="flex items-center gap-2">
                <select
                  aria-label="Selecionar faixa para comparação A/B"
                  value={compareTrackId}
                  onChange={(e) => setCompareTrackId(e.target.value)}
                  className="studio-input flex-1 px-2 py-1 text-xs"
                >
                  <option value="">Comparar A/B com outra faixa...</option>
                  {tracks
                    .filter((t) => t.id !== selected.id)
                    .map((t) => (
                      <option key={t.id} value={t.id}>
                        #{t.id} • {t.title} ({t.codec || '?'})
                      </option>
                    ))}
                </select>
                <Button
                  variant="secondary"
                  size="xs"
                  disabled={!compareTrackId}
                  leftIcon={<GitCompare className="w-3.5 h-3.5 text-[#22A8D8]" />}
                  onClick={async () => {
                    if (!compareTrackId) return;
                    const res = await apiClient.compareTracks(selected.id, Number(compareTrackId));
                    setAbCompare(res);
                  }}
                >
                  A/B
                </Button>
              </div>

              <div className="grid grid-cols-2 gap-2 text-xs">
                {[
                  { key: 'title', label: 'Título', span: 2 },
                  { key: 'artist', label: 'Artista', span: 2 },
                  { key: 'album', label: 'Álbum', span: 1 },
                  { key: 'release_year', label: 'Ano', span: 1 },
                  { key: 'isrc', label: 'ISRC', span: 1 },
                  { key: 'genres_raw', label: 'Gêneros / Tags', span: 1 },
                  { key: 'bpm', label: 'BPM', span: 1 },
                  { key: 'key', label: 'Clave / Key', span: 1 },
                ].map((f) => (
                  <label
                    key={f.key}
                    className={`flex flex-col gap-1 ${f.span === 2 ? 'col-span-2' : ''}`}
                  >
                    <span className="text-[10px] font-mono-tech text-[#9BA6B8] uppercase">
                      {f.label}
                    </span>
                    <input
                      type="text"
                      value={form[f.key as keyof typeof form]}
                      onChange={(e) => setForm({ ...form, [f.key]: e.target.value })}
                      className="studio-input px-2.5 py-1.5 font-mono-tech text-xs"
                    />
                  </label>
                ))}
              </div>

              <Button
                variant="primary"
                size="md"
                onClick={() => void handleSaveMetadata()}
                disabled={busy !== null}
                leftIcon={<Save className="w-4 h-4" />}
                className="w-full"
              >
                Salvar Alterações (Beets Tagging)
              </Button>
            </>
          )}
        </div>
      </div>

      <AbComparisonModal data={abCompare} onClose={() => setAbCompare(null)} />
    </div>
  );
};
