import React, { useEffect, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Check,
  Copy,
  Disc3,
  Download,
  GripVertical,
  ListPlus,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Sliders,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { Dialog } from '../components/ui/Dialog';
import { EmptyState } from '../components/ui/States';
import { useOptionalPlayer } from '../context/playerContextValue';
import type {
  PlaylistDetailsResponse,
  PlaylistModel,
  SequencerPreviewResponse,
  UnifiedTrack,
} from '../types/music';
import { getCamelotColor } from '../utils/camelot';

interface PlaylistsStudioViewProps {
  tracks: UnifiedTrack[];
  onOpenPlaylistInDj: (playlistTracks: UnifiedTrack[]) => void;
}

export const PlaylistsStudioView: React.FC<PlaylistsStudioViewProps> = ({
  tracks,
  onOpenPlaylistInDj,
}) => {
  const [playlists, setPlaylists] = useState<PlaylistModel[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [details, setDetails] = useState<PlaylistDetailsResponse | null>(null);
  const [statusFilter, setStatusFilter] = useState<string>('ALL');
  const [sortBy, setSortBy] = useState<string>('manual');
  const [newName, setNewName] = useState('');
  const [addTrackId, setAddTrackId] = useState<string>('');
  const [feedback, setFeedback] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [renameDraft, setRenameDraft] = useState('');
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const player = useOptionalPlayer();

  // Smart Sequencer state
  const [seqMode, setSeqMode] = useState<string>('balanced_dj_flow');
  const [harmonicPriority, setHarmonicPriority] = useState<number>(0.85);
  const [bpmTolerance, setBpmTolerance] = useState<number>(6);
  const [allowHalfTime, setAllowHalfTime] = useState<boolean>(true);
  const [allowRepeatedArtists, setAllowRepeatedArtists] = useState<boolean>(false);
  const [seqPreview, setSeqPreview] = useState<SequencerPreviewResponse | null>(null);

  const selectedPlaylist = playlists.find((p) => p.id === selectedId) || null;

  const loadPlaylists = async (selectId?: number) => {
    const list = await apiClient.getPlaylists();
    setPlaylists(list);
    const target = selectId ?? selectedId ?? list[0]?.id ?? null;
    setSelectedId(target);
    if (target) {
      const det = await apiClient.getPlaylistDetails(target, statusFilter);
      setDetails(det);
    } else {
      setDetails(null);
    }
  };

  useEffect(() => {
    let cancelled = false;
    void apiClient
      .getPlaylists()
      .then(async (list) => {
        if (cancelled) return;
        setPlaylists(list);
        const firstId = list[0]?.id ?? null;
        setSelectedId((prev) => prev ?? firstId);
        if (firstId) {
          const det = await apiClient.getPlaylistDetails(firstId, 'ALL');
          if (!cancelled) setDetails(det);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    let cancelled = false;
    void apiClient
      .getPlaylistDetails(selectedId, statusFilter)
      .then((det) => {
        if (!cancelled) {
          setDetails(det);
          setSeqPreview(null);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [selectedId, statusFilter]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) return;
    const pl = await apiClient.createPlaylist({ name: newName.trim() });
    setNewName('');
    setFeedback(`Playlist "${pl.name}" criada.`);
    await loadPlaylists(pl.id);
  };

  const handleStartRename = () => {
    if (!selectedPlaylist) return;
    setRenameDraft(selectedPlaylist.name);
    setRenaming(true);
  };

  const handleConfirmRename = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedId || !renameDraft.trim()) return;
    const updated = await apiClient.updatePlaylist(selectedId, { name: renameDraft.trim() });
    setRenaming(false);
    setFeedback(`Playlist renomeada para "${updated.name}".`);
    await loadPlaylists(updated.id);
  };

  const handleDuplicate = async () => {
    if (!selectedId) return;
    const dup = await apiClient.duplicatePlaylist(selectedId);
    setFeedback(`Playlist duplicada como "${dup.name}".`);
    await loadPlaylists(dup.id);
  };

  const handleConfirmDelete = async () => {
    if (!selectedId) return;
    await apiClient.deletePlaylist(selectedId);
    setDeleteDialogOpen(false);
    setSelectedId(null);
    setFeedback('Playlist excluída. As faixas permanecem na biblioteca.');
    await loadPlaylists();
  };

  const handleAddTrack = async () => {
    if (!selectedId || !addTrackId) return;
    await apiClient.addTracksToPlaylist(selectedId, [Number(addTrackId)]);
    setAddTrackId('');
    const det = await apiClient.getPlaylistDetails(selectedId, statusFilter);
    setDetails(det);
  };

  const handleRemoveTrack = async (tid: number) => {
    if (!selectedId) return;
    await apiClient.removeTracksFromPlaylist(selectedId, [tid]);
    const det = await apiClient.getPlaylistDetails(selectedId, statusFilter);
    setDetails(det);
  };

  const reorderIndices = async (fromIndex: number, toIndex: number) => {
    if (!selectedId || !details) return;
    const ids = details.tracks.map((entry) => entry.track.id);
    if (
      fromIndex < 0 ||
      toIndex < 0 ||
      fromIndex >= ids.length ||
      toIndex >= ids.length ||
      fromIndex === toIndex
    ) {
      return;
    }
    const [moved] = ids.splice(fromIndex, 1);
    ids.splice(toIndex, 0, moved);
    await apiClient.reorderPlaylist(selectedId, ids);
    const det = await apiClient.getPlaylistDetails(selectedId, statusFilter);
    setDetails(det);
  };

  const handleSort = async (mode: string) => {
    setSortBy(mode);
    if (!selectedId) return;
    await apiClient.sortPlaylist(selectedId, mode, true);
    const det = await apiClient.getPlaylistDetails(selectedId, statusFilter);
    setDetails(det);
    setFeedback(`Ordenação "${mode}" aplicada e salva.`);
  };

  const handleExportM3u = async (fmt: 'm3u' | 'm3u8') => {
    if (!selectedId) return;
    const res = await apiClient.exportPlaylistM3u(selectedId, fmt);
    setFeedback(
      `Exportado ${res.format.toUpperCase()} (${res.exported_local_count}/${res.total_tracks} locais): ${
        res.exported_file
      }` + (res.missing_files.length > 0 ? ` • ${res.missing_files.length} ausente(s)` : ''),
    );
  };

  const runSmartSequencer = async () => {
    if (!selectedId) return;
    const res = await apiClient.previewSmartSequence(selectedId, {
      mode: seqMode,
      harmonic_priority: harmonicPriority,
      bpm_tolerance_pct: bpmTolerance,
      allow_half_time: allowHalfTime,
      allow_double_time: allowHalfTime,
      allow_repeated_artists: allowRepeatedArtists,
    });
    setSeqPreview(res);
  };

  const applySmartSequence = async () => {
    if (!selectedId || !seqPreview) return;
    await apiClient.applySmartSequence(
      selectedId,
      seqPreview.ordered_tracks.map((t) => t.id),
    );
    const det = await apiClient.getPlaylistDetails(selectedId, statusFilter);
    setDetails(det);
    setFeedback(
      'Sequência inteligente aplicada à playlist (ordem original preservada para restauração).',
    );
  };

  const restoreOriginalOrder = async () => {
    if (!selectedId) return;
    await apiClient.restoreSmartSequence(selectedId);
    const det = await apiClient.getPlaylistDetails(selectedId, statusFilter);
    setDetails(det);
    setSeqPreview(null);
    setFeedback('Ordem manual original restaurada.');
  };

  return (
    <div className="flex flex-col gap-3">
      {/* Create Bar */}
      <div className="studio-panel p-3 flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs text-[#9BA6B8]">
          Gerencie sets persistentes, reordene via arrastar ou setas, exporte M3U8 e otimize a sequência harmônica.
        </div>

        <form onSubmit={(e) => void handleCreate(e)} className="flex gap-2">
          <input
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder="Nova playlist..."
            aria-label="Nome da nova playlist"
            className="studio-input px-3 py-1.5 text-xs"
          />
          <Button type="submit" variant="primary" size="sm" leftIcon={<Plus className="w-3.5 h-3.5" />}>
            Criar
          </Button>
        </form>
      </div>

      {feedback && (
        <div className="studio-panel px-3 py-2 text-xs font-mono-tech text-[#8BD9F4] border-l-2 border-l-[#22A8D8] flex items-center justify-between">
          <span>{feedback}</span>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            aria-label="Fechar mensagem"
            className="text-[#9BA6B8] hover:text-[#EEF1F6]"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
        {/* Left: Playlist Selector + Metrics + Smart Sequencer */}
        <div className="xl:col-span-4 flex flex-col gap-3">
          <div className="studio-panel p-3 space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-[#EEF1F6] uppercase">
                Suas Playlists ({playlists.length})
              </span>
            </div>

            {playlists.length === 0 ? (
              <EmptyState
                title="Nenhuma playlist criada"
                description="Crie uma playlist acima para organizar e sequenciar suas faixas."
              />
            ) : (
              <div className="space-y-1 max-h-[210px] overflow-y-auto">
                {playlists.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => {
                      setSelectedId(p.id);
                      setRenaming(false);
                    }}
                    className={`w-full text-left px-2.5 py-2 rounded text-xs border transition-colors ${
                      selectedId === p.id
                        ? 'bg-[#22A8D8]/14 border-[#22A8D8]/40 text-[#EEF1F6]'
                        : 'bg-[#0D0F13] border-[#242A36] text-[#C5CDD9] hover:border-[#343C4C]'
                    }`}
                  >
                    <div className="font-semibold truncate">{p.name}</div>
                    {p.description && (
                      <div className="text-[10px] text-[#6E798C] truncate">{p.description}</div>
                    )}
                  </button>
                ))}
              </div>
            )}

            {selectedId && selectedPlaylist && (
              <div className="space-y-2 pt-2 border-t border-[#242A36]">
                {renaming ? (
                  <form
                    onSubmit={(e) => void handleConfirmRename(e)}
                    className="flex items-center gap-1.5"
                  >
                    <input
                      type="text"
                      value={renameDraft}
                      onChange={(e) => setRenameDraft(e.target.value)}
                      aria-label="Novo nome da playlist"
                      className="studio-input flex-1 px-2 py-1 text-xs"
                    />
                    <Button type="submit" variant="primary" size="xs" aria-label="Salvar nome">
                      <Check className="w-3.5 h-3.5" />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      onClick={() => setRenaming(false)}
                      aria-label="Cancelar renomeação"
                    >
                      <X className="w-3.5 h-3.5" />
                    </Button>
                  </form>
                ) : null}

                <div className="flex flex-wrap gap-1.5">
                  <Button
                    variant="secondary"
                    size="xs"
                    leftIcon={<Pencil className="w-3 h-3" />}
                    onClick={handleStartRename}
                  >
                    Renomear
                  </Button>
                  <Button
                    variant="secondary"
                    size="xs"
                    leftIcon={<Copy className="w-3 h-3" />}
                    onClick={() => void handleDuplicate()}
                  >
                    Duplicar
                  </Button>
                  <Button
                    variant="secondary"
                    size="xs"
                    leftIcon={<Disc3 className="w-3 h-3 text-[#22A8D8]" />}
                    onClick={() => details && onOpenPlaylistInDj(details.tracks.map((e) => e.track))}
                  >
                    Abrir no DJ
                  </Button>
                  {player && (
                    <Button
                      variant="primary"
                      size="xs"
                      leftIcon={<Play className="w-3 h-3 fill-current" />}
                      onClick={() => void player.loadPlaylistToQueue(selectedId, true, true)}
                    >
                      Tocar na Fila
                    </Button>
                  )}
                  <Button
                    variant="danger"
                    size="xs"
                    leftIcon={<Trash2 className="w-3 h-3" />}
                    onClick={() => setDeleteDialogOpen(true)}
                    className="ml-auto"
                  >
                    Excluir
                  </Button>
                </div>
              </div>
            )}
          </div>

          {details && (
            <div className="studio-panel p-3 space-y-1.5 text-xs">
              <div className="text-xs font-semibold text-[#EEF1F6] uppercase">
                Métricas da Playlist
              </div>
              {[
                [
                  'Faixas / Duração',
                  `${details.metrics.total_tracks} • ${Math.round(
                    details.metrics.total_duration_ms / 60000,
                  )} min`,
                ],
                [
                  'BPM Médio (Min–Max)',
                  details.metrics.avg_bpm
                    ? `${details.metrics.avg_bpm} (${details.metrics.min_bpm}–${details.metrics.max_bpm})`
                    : '—',
                ],
                [
                  'Energy Média',
                  details.metrics.avg_energy != null
                    ? `${Math.round(details.metrics.avg_energy * 100)}%`
                    : '—',
                ],
                [
                  'LUFS Médio',
                  details.metrics.avg_lufs != null ? `${details.metrics.avg_lufs} LUFS` : '—',
                ],
                [
                  'Qualidade Média',
                  details.metrics.avg_quality_score != null
                    ? `${details.metrics.avg_quality_score}/100`
                    : '—',
                ],
                [
                  'Completas / Previews / Ausentes',
                  `${details.metrics.complete_count} / ${details.metrics.preview_count} / ${details.metrics.missing_count}`,
                ],
                [
                  'Upgrades / Fake Upscale',
                  `${details.metrics.upgrades_available_count} / ${details.metrics.fake_upscale_count}`,
                ],
              ].map(([k, v]) => (
                <div key={k} className="flex justify-between border-b border-[#1D222D] py-0.5">
                  <span className="text-[#9BA6B8]">{k}</span>
                  <span className="font-mono-tech text-[#EEF1F6]">{v}</span>
                </div>
              ))}
              {details.metrics.metrics_notes.map((n, idx) => (
                <div key={idx} className="text-[10px] text-[#6E798C]">
                  • {n}
                </div>
              ))}
            </div>
          )}

          {/* Smart Sequencer Config */}
          {selectedId && (
            <div className="studio-panel p-3 space-y-2.5 text-xs">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-[#4ADE80] uppercase">
                <Sliders className="w-4 h-4" /> Smart Playlist Sequencer
              </div>

              <label className="flex flex-col gap-1">
                <span className="text-[10px] font-mono-tech text-[#9BA6B8]">MODO DE SEQUÊNCIA</span>
                <select
                  value={seqMode}
                  onChange={(e) => setSeqMode(e.target.value)}
                  className="studio-input px-2 py-1.5 text-xs"
                >
                  <option value="balanced_dj_flow">Balanced DJ Flow (40/35/15/10)</option>
                  <option value="harmonic_flow">Harmonic Flow (Camelot)</option>
                  <option value="bpm_progression">BPM Progression (Crescente)</option>
                  <option value="energy_progression">Energy Progression</option>
                </select>
              </label>

              <div className="grid grid-cols-2 gap-2">
                <label className="flex flex-col gap-1">
                  <span className="text-[10px] font-mono-tech text-[#9BA6B8]">
                    HARMÔNICA ({Math.round(harmonicPriority * 100)}%)
                  </span>
                  <input
                    type="range"
                    min={0}
                    max={1}
                    step={0.05}
                    value={harmonicPriority}
                    onChange={(e) => setHarmonicPriority(Number(e.target.value))}
                    className="studio-fader h-1.5"
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-[10px] font-mono-tech text-[#9BA6B8]">
                    TOL. BPM (±{bpmTolerance}%)
                  </span>
                  <input
                    type="range"
                    min={2}
                    max={20}
                    step={1}
                    value={bpmTolerance}
                    onChange={(e) => setBpmTolerance(Number(e.target.value))}
                    className="studio-fader h-1.5"
                  />
                </label>
              </div>

              <div className="flex flex-wrap gap-3 text-[11px] text-[#C5CDD9]">
                <label className="inline-flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={allowHalfTime}
                    onChange={(e) => setAllowHalfTime(e.target.checked)}
                  />
                  Half/Double-Time
                </label>
                <label className="inline-flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={allowRepeatedArtists}
                    onChange={(e) => setAllowRepeatedArtists(e.target.checked)}
                  />
                  Repetir Artistas
                </label>
              </div>

              <div className="flex flex-wrap gap-1.5">
                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => void runSmartSequencer()}
                  className="flex-1"
                >
                  Gerar Sequência
                </Button>
                {seqPreview && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => void applySmartSequence()}
                    className="flex-1"
                  >
                    Salvar Ordem
                  </Button>
                )}
                {details?.has_original_order_snapshot && (
                  <Button
                    variant="secondary"
                    size="sm"
                    leftIcon={<RotateCcw className="w-3.5 h-3.5 text-[#FBBF24]" />}
                    onClick={() => void restoreOriginalOrder()}
                  >
                    Restaurar
                  </Button>
                )}
              </div>
            </div>
          )}
        </div>

        {/* Right: Track List + Export + Sequencer Explainability */}
        <div className="xl:col-span-8 flex flex-col gap-3">
          {details && (
            <div className="studio-panel p-3 flex flex-col gap-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <select
                    aria-label="Adicionar faixa da biblioteca"
                    value={addTrackId}
                    onChange={(e) => setAddTrackId(e.target.value)}
                    className="studio-input px-2 py-1 text-xs max-w-[240px]"
                  >
                    <option value="">Adicionar faixa da biblioteca...</option>
                    {tracks.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.title} — {t.artist}
                      </option>
                    ))}
                  </select>
                  <Button
                    variant="secondary"
                    size="xs"
                    disabled={!addTrackId}
                    onClick={() => void handleAddTrack()}
                  >
                    + Adicionar
                  </Button>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <select
                    aria-label="Filtrar faixas por status"
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                    className="studio-input px-2 py-1 text-xs"
                  >
                    <option value="ALL">Status: Todos</option>
                    <option value="COMPLETE">Completas</option>
                    <option value="PREVIEW">Previews</option>
                    <option value="MISSING">Ausentes</option>
                    <option value="CORRUPTED">Corrompidas</option>
                    <option value="SUSPECTED_FAKE_UPSCALE">Fake Upscale</option>
                    <option value="UPGRADE_AVAILABLE">Upgrade Disponível</option>
                  </select>

                  <select
                    aria-label="Ordenar playlist"
                    value={sortBy}
                    onChange={(e) => void handleSort(e.target.value)}
                    className="studio-input px-2 py-1 text-xs"
                  >
                    <option value="manual">Ordem Manual</option>
                    <option value="bpm_asc">BPM Crescente</option>
                    <option value="bpm_desc">BPM Decrescente</option>
                    <option value="energy_asc">Energy Crescente</option>
                    <option value="energy_desc">Energy Decrescente</option>
                    <option value="camelot">Camelot</option>
                    <option value="artist">Artista</option>
                    <option value="quality">Qualidade (Car Score)</option>
                    <option value="loudness">Loudness (LUFS)</option>
                  </select>

                  <Button
                    variant="secondary"
                    size="xs"
                    leftIcon={<Download className="w-3.5 h-3.5 text-[#4ADE80]" />}
                    onClick={() => void handleExportM3u('m3u8')}
                  >
                    M3U8
                  </Button>
                  <Button
                    variant="secondary"
                    size="xs"
                    onClick={() => void handleExportM3u('m3u')}
                  >
                    M3U
                  </Button>
                </div>
              </div>

              <div className="overflow-x-auto max-h-[380px] overflow-y-auto border border-[#242A36] rounded">
                <table className="w-full text-left border-collapse text-xs">
                  <thead className="bg-[#14171D] sticky top-0 text-[10px] font-mono-tech text-[#9BA6B8] uppercase border-b border-[#282E3A]">
                    <tr>
                      <th className="py-2 px-2">#</th>
                      <th className="py-2 px-2">Faixa</th>
                      <th className="py-2 px-2">BPM</th>
                      <th className="py-2 px-2">Camelot</th>
                      <th className="py-2 px-2">Qualidade / Status</th>
                      <th className="py-2 px-2 text-right">Ordem / Ações</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1D222D]">
                    {details.tracks.map((entry, idx) => (
                      <tr
                        key={entry.track.id}
                        draggable
                        onDragStart={() => setDragIndex(idx)}
                        onDragOver={(e) => e.preventDefault()}
                        onDrop={() => {
                          if (dragIndex !== null && dragIndex !== idx) {
                            void reorderIndices(dragIndex, idx);
                          }
                          setDragIndex(null);
                        }}
                        onDragEnd={() => setDragIndex(null)}
                        className={`hover:bg-[#1C2028] transition-colors ${
                          dragIndex === idx ? 'opacity-50' : ''
                        }`}
                      >
                        <td className="py-1.5 px-2 font-mono-tech text-[#6E798C] whitespace-nowrap">
                          <span className="inline-flex items-center gap-1 cursor-grab">
                            <GripVertical className="w-3 h-3 text-[#49556B]" />
                            {idx + 1}
                          </span>
                        </td>
                        <td className="py-1.5 px-2">
                          <div className="font-medium text-[#EEF1F6]">{entry.track.title}</div>
                          <div className="text-[10px] text-[#9BA6B8]">{entry.track.artist}</div>
                        </td>
                        <td className="py-1.5 px-2 font-mono-tech text-[#C5CDD9]">
                          {entry.track.bpm ? entry.track.bpm.toFixed(1) : '—'}
                        </td>
                        <td className="py-1.5 px-2">
                          <span
                            className="px-1.5 py-0.5 rounded text-[10px] font-mono-tech font-bold text-[#0D0F13]"
                            style={{ backgroundColor: getCamelotColor(entry.track.camelot_code) }}
                          >
                            {entry.track.camelot_code || '—'}
                          </span>
                        </td>
                        <td className="py-1.5 px-2">
                          <div className="flex flex-wrap gap-1">
                            {entry.quality_statuses.slice(0, 3).map((st) => (
                              <Badge key={st} tone="neutral">
                                {st}
                              </Badge>
                            ))}
                          </div>
                        </td>
                        <td className="py-1.5 px-2 text-right whitespace-nowrap">
                          {player && (
                            <>
                              <button
                                type="button"
                                onClick={() =>
                                  void player.playTrack(entry.track.id, { trackHint: entry.track })
                                }
                                aria-label={`Tocar ${entry.track.title}`}
                                className="p-1 text-[#58C4EA] hover:text-[#EEF1F6] mr-0.5"
                              >
                                <Play className="w-3.5 h-3.5 fill-current" />
                              </button>
                              <button
                                type="button"
                                onClick={() => void player.addToQueue([entry.track.id])}
                                aria-label={`Enfileirar ${entry.track.title}`}
                                className="p-1 text-[#9BA6B8] hover:text-[#EEF1F6] mr-1"
                              >
                                <ListPlus className="w-3.5 h-3.5" />
                              </button>
                            </>
                          )}
                          <button
                            type="button"
                            aria-label={`Mover ${entry.track.title} para cima`}
                            onClick={() => void reorderIndices(idx, idx - 1)}
                            disabled={idx === 0}
                            className="p-1 text-[#9BA6B8] hover:text-[#EEF1F6] disabled:opacity-30"
                          >
                            <ArrowUp className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            aria-label={`Mover ${entry.track.title} para baixo`}
                            onClick={() => void reorderIndices(idx, idx + 1)}
                            disabled={idx === details.tracks.length - 1}
                            className="p-1 text-[#9BA6B8] hover:text-[#EEF1F6] disabled:opacity-30"
                          >
                            <ArrowDown className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            aria-label={`Remover ${entry.track.title} da playlist`}
                            onClick={() => void handleRemoveTrack(entry.track.id)}
                            className="p-1 text-[#F87171] hover:text-[#FCA5A5] ml-1"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Smart Sequencer Explainable Transitions Preview */}
          {seqPreview && (
            <div className="studio-panel p-3 flex flex-col gap-2">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-[#4ADE80] uppercase">
                  Prévia do Smart Sequencer • Score Médio{' '}
                  {Math.round(seqPreview.average_score * 100)}%
                </span>
                <span className="text-[11px] font-mono-tech text-[#9BA6B8]">
                  {seqPreview.transitions.length} transições avaliadas
                </span>
              </div>

              <div className="space-y-1.5 max-h-[260px] overflow-y-auto">
                {seqPreview.transitions.map((tr, idx) => (
                  <div
                    key={`${tr.track_a_id}-${tr.track_b_id}-${idx}`}
                    className="studio-inset p-2.5 text-xs space-y-1"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="font-semibold text-[#EEF1F6]">
                        {idx + 1}. {tr.title_a} ({tr.camelot_a || '—'} •{' '}
                        {tr.bpm_a?.toFixed(1) ?? '—'}) → {tr.title_b} ({tr.camelot_b || '—'} •{' '}
                        {tr.bpm_b?.toFixed(1) ?? '—'})
                      </div>
                      <Badge tone={tr.compatibility ? 'success' : 'warning'}>
                        {Math.round(tr.score * 100)}% • Out {tr.mix_out_sec.toFixed(0)}s / In{' '}
                        {tr.mix_in_sec.toFixed(0)}s
                      </Badge>
                    </div>
                    <div className="text-[11px] text-[#C5CDD9]">{tr.justification}</div>
                    {tr.alerts.length > 0 && (
                      <div className="text-[10px] text-[#FBBF24]">
                        Alertas: {tr.alerts.join(' • ')}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Delete Confirmation Dialog */}
      <Dialog
        open={deleteDialogOpen}
        onClose={() => setDeleteDialogOpen(false)}
        title="Excluir playlist"
        maxWidthClass="max-w-md"
        footer={
          <>
            <Button variant="secondary" size="sm" onClick={() => setDeleteDialogOpen(false)}>
              Cancelar
            </Button>
            <Button variant="danger" size="sm" onClick={() => void handleConfirmDelete()}>
              Confirmar exclusão
            </Button>
          </>
        }
      >
        <p className="text-xs text-[#C5CDD9]">
          Excluir a playlist{' '}
          <strong className="text-[#EEF1F6]">{selectedPlaylist?.name}</strong>? As faixas
          permanecerão intactas na sua biblioteca.
        </p>
      </Dialog>
    </div>
  );
};
