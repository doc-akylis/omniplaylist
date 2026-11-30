import React, { useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2,
  Download,
  FileText,
  ListPlus,
  Loader2,
  Pause,
  Play,
  Search,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { djAudioEngine } from '../audio/djAudioEngine';
import { Badge, type Tone } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { Dialog } from '../components/ui/Dialog';
import { EmptyState, ErrorState } from '../components/ui/States';
import { TrackArtwork } from '../components/ui/TrackArtwork';
import { useOptionalPlayer } from '../context/playerContextValue';
import type { DeckId, OmniSearchResult, UnifiedTrack } from '../types/music';

interface OmniSearchViewProps {
  onLoadPreviewToDeck: (deck: DeckId, item: OmniSearchResult) => void;
  onTrackImported: () => void;
}

type FilterTab = 'all' | 'local' | 'itunes_deezer' | 'musicbrainz' | 'lrclib';

const SOURCE_TONE: Record<string, Tone> = {
  local: 'success',
  itunes: 'accent',
  deezer: 'info',
  musicbrainz: 'warning',
  cover_art_archive: 'warning',
  lrclib: 'info',
};

export const OmniSearchView: React.FC<OmniSearchViewProps> = ({
  onLoadPreviewToDeck,
  onTrackImported,
}) => {
  const [query, setQuery] = useState('');
  const [tab, setTab] = useState<FilterTab>('all');
  const [loading, setLoading] = useState(false);
  const [results, setResults] = useState<OmniSearchResult[]>([]);
  const [importingId, setImportingId] = useState<string | null>(null);
  const [importedIds, setImportedIds] = useState<Set<string>>(new Set());
  const [playingPreviewId, setPlayingPreviewId] = useState<string | null>(null);
  const [lyricsModal, setLyricsModal] = useState<OmniSearchResult | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const player = useOptionalPlayer();

  useEffect(() => {
    return () => {
      djAudioEngine.stopPreview();
    };
  }, []);

  const runSearch = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const q = query.trim();
    if (!q) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const mode = tab === 'local' ? 'local' : 'all';
      const data = await apiClient.omniSearch(q, mode);
      setResults(data.results || []);
    } catch (err) {
      setErrorMsg((err as Error).message);
    } finally {
      setLoading(false);
    }
  };

  const filteredResults = useMemo(() => {
    if (tab === 'all') return results;
    if (tab === 'local') return results.filter((r) => r.in_library || r.sources.includes('local'));
    if (tab === 'itunes_deezer') {
      return results.filter((r) => r.sources.includes('itunes') || r.sources.includes('deezer'));
    }
    if (tab === 'musicbrainz') {
      return results.filter(
        (r) => r.sources.includes('musicbrainz') || r.sources.includes('cover_art_archive'),
      );
    }
    if (tab === 'lrclib') {
      return results.filter((r) => r.sources.includes('lrclib') || r.has_synced_lyrics);
    }
    return results;
  }, [results, tab]);

  const toggleMiniPreview = async (item: OmniSearchResult) => {
    if (!item.preview_url) return;
    if (playingPreviewId === item.id) {
      djAudioEngine.stopPreview();
      setPlayingPreviewId(null);
      return;
    }

    if (player?.isPlaying) {
      await player.pause();
    }

    setErrorMsg(null);
    setPlayingPreviewId(item.id);
    try {
      await djAudioEngine.playPreview(item.preview_url, {
        onEnded: () => setPlayingPreviewId((cur) => (cur === item.id ? null : cur)),
        onStop: () => setPlayingPreviewId((cur) => (cur === item.id ? null : cur)),
        onError: () => {
          setPlayingPreviewId((cur) => (cur === item.id ? null : cur));
          setErrorMsg(`Não foi possível reproduzir a prévia de "${item.title}".`);
        },
      });
    } catch {
      setPlayingPreviewId(null);
      setErrorMsg(`Não foi possível reproduzir a prévia de "${item.title}".`);
    }
  };

  const handleImport = async (item: OmniSearchResult) => {
    setImportingId(item.id);
    setErrorMsg(null);
    try {
      const res = await apiClient.importOnlineTrack(item, true);
      setImportedIds((prev) => new Set(prev).add(item.id));
      const importedTrack: UnifiedTrack = res.track;
      setResults((prev) =>
        prev.map((r) =>
          r.id === item.id
            ? {
                ...r,
                in_library: true,
                local_track_id: importedTrack.id,
                isrc: importedTrack.isrc || r.isrc,
                hd_cover_url: importedTrack.hd_cover_url || r.hd_cover_url,
                has_synced_lyrics: Boolean(importedTrack.lyrics_synced || r.has_synced_lyrics),
                lyrics_synced: importedTrack.lyrics_synced || r.lyrics_synced,
                lyrics_plain: importedTrack.lyrics_plain || r.lyrics_plain,
              }
            : r,
        ),
      );
      onTrackImported();
    } catch (err) {
      setErrorMsg(`Falha ao importar: ${(err as Error).message}`);
    } finally {
      setImportingId(null);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      {/* Search Bar & Filter Tabs */}
      <div className="studio-panel p-4 flex flex-col gap-3">
        <form onSubmit={(e) => void runSearch(e)} className="flex gap-2">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-[#6E798C] absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Buscar artista, música, álbum ou ISRC (ex: Daft Punk One More Time)..."
              aria-label="Termo de busca Omni"
              className="studio-input w-full pl-9 pr-4 py-2 text-sm"
            />
          </div>
          <Button
            type="submit"
            variant="primary"
            size="md"
            disabled={loading}
            leftIcon={
              loading ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Search className="w-4 h-4" />
              )
            }
          >
            Buscar Agora
          </Button>
        </form>

        <div className="flex flex-wrap gap-1.5">
          {[
            { id: 'all', label: 'Todas as Fontes' },
            { id: 'local', label: 'Biblioteca Local' },
            { id: 'itunes_deezer', label: 'iTunes & Deezer' },
            { id: 'musicbrainz', label: 'MusicBrainz & ISRC' },
            { id: 'lrclib', label: 'Letras LRCLIB' },
          ].map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setTab(t.id as FilterTab)}
              className={`px-3 py-1 rounded text-xs font-medium border transition-colors ${
                tab === t.id
                  ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#58C4EA]'
                  : 'bg-[#1C2028] border-[#282E3A] text-[#9BA6B8] hover:text-[#EEF1F6]'
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>

        {errorMsg && <ErrorState message={errorMsg} />}
      </div>

      {/* Results Grid */}
      {filteredResults.length === 0 ? (
        <EmptyState
          title={loading ? 'Consultando provedores simultaneamente...' : 'Nenhum resultado exibido'}
          description={
            loading
              ? 'Aguardando resposta dos adaptadores configurados.'
              : 'Digite um termo de busca acima para pesquisar em SQLite, iTunes, Deezer, MusicBrainz, CAA e LRCLIB.'
          }
        />
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
          {filteredResults.map((item) => {
            const isImported = item.in_library || importedIds.has(item.id);
            const isPlayingThis = playingPreviewId === item.id;
            return (
              <div key={item.id} className="studio-panel p-3 flex flex-col justify-between gap-3">
                <div className="flex gap-3">
                  <TrackArtwork
                    src={item.hd_cover_url || item.cover_url}
                    alt={item.title}
                    size="lg"
                  />
                  <div className="min-w-0 flex-1 flex flex-col justify-between">
                    <div>
                      <div className="text-sm font-semibold text-[#EEF1F6] truncate">
                        {item.title}
                      </div>
                      <div className="text-xs text-[#C5CDD9] truncate">{item.artist}</div>
                      <div className="text-[11px] text-[#6E798C] truncate">
                        {item.album || 'Single'} {item.release_year ? `• ${item.release_year}` : ''}
                      </div>
                    </div>

                    <div className="flex flex-wrap gap-1 mt-1.5">
                      {item.sources.map((src) => (
                        <Badge key={src} tone={SOURCE_TONE[src] || 'neutral'}>
                          {src}
                        </Badge>
                      ))}
                      {item.isrc && <Badge tone="neutral">{item.isrc}</Badge>}
                    </div>
                  </div>
                </div>

                {/* Action Footer */}
                <div className="flex flex-wrap items-center justify-between gap-1.5 pt-2 border-t border-[#242A36]">
                  <div className="flex items-center gap-1">
                    {item.preview_url && (
                      <>
                        <Button
                          variant={isPlayingThis ? 'primary' : 'secondary'}
                          size="xs"
                          onClick={() => void toggleMiniPreview(item)}
                          leftIcon={
                            isPlayingThis ? (
                              <Pause className="w-3 h-3" />
                            ) : (
                              <Play className="w-3 h-3" />
                            )
                          }
                        >
                          30s
                        </Button>
                        <button
                          type="button"
                          onClick={() => onLoadPreviewToDeck('A', item)}
                          className="px-2 py-1 rounded text-[10px] font-mono-tech font-semibold bg-[#22A8D8]/14 text-[#58C4EA] border border-[#22A8D8]/35 hover:bg-[#22A8D8]/24"
                        >
                          Deck A
                        </button>
                        <button
                          type="button"
                          onClick={() => onLoadPreviewToDeck('B', item)}
                          className="px-2 py-1 rounded text-[10px] font-mono-tech font-semibold bg-[#F59E0B]/14 text-[#FBBF24] border border-[#F59E0B]/35 hover:bg-[#F59E0B]/24"
                        >
                          Deck B
                        </button>
                      </>
                    )}

                    {(item.lyrics_synced || item.lyrics_plain) && (
                      <Button
                        variant="secondary"
                        size="xs"
                        leftIcon={<FileText className="w-3 h-3 text-[#8B9CF4]" />}
                        onClick={() => setLyricsModal(item)}
                      >
                        {item.has_synced_lyrics ? '.LRC' : 'Letra'}
                      </Button>
                    )}
                  </div>

                  {isImported && item.local_track_id && player && (
                    <div className="flex items-center gap-1">
                      <Button
                        variant="secondary"
                        size="xs"
                        leftIcon={<Play className="w-3 h-3 fill-current text-[#22A8D8]" />}
                        onClick={() => void player.playTrack(item.local_track_id!)}
                      >
                        Tocar Global
                      </Button>
                      <Button
                        variant="secondary"
                        size="xs"
                        leftIcon={<ListPlus className="w-3 h-3" />}
                        onClick={() => void player.addToQueue([item.local_track_id!])}
                      >
                        Fila
                      </Button>
                    </div>
                  )}

                  {isImported ? (
                    <Badge tone="success">
                      <CheckCircle2 className="w-3 h-3" /> Na Biblioteca
                    </Badge>
                  ) : (
                    <Button
                      variant="primary"
                      size="xs"
                      disabled={importingId === item.id}
                      onClick={() => void handleImport(item)}
                      leftIcon={
                        importingId === item.id ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Download className="w-3.5 h-3.5" />
                        )
                      }
                    >
                      Importar & Enriquecer
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Synced Lyrics Viewer Dialog */}
      <Dialog
        open={Boolean(lyricsModal)}
        onClose={() => setLyricsModal(null)}
        title={lyricsModal ? `${lyricsModal.title} — ${lyricsModal.artist}` : 'Letra'}
        icon={<FileText className="w-4 h-4 text-[#8B9CF4]" />}
        maxWidthClass="max-w-xl"
      >
        <pre className="text-xs font-mono-tech text-[#C5CDD9] whitespace-pre-wrap leading-relaxed">
          {lyricsModal?.lyrics_synced || lyricsModal?.lyrics_plain}
        </pre>
      </Dialog>
    </div>
  );
};
