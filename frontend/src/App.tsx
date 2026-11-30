import { useCallback, useEffect, useRef, useState } from 'react';
import { Compass } from 'lucide-react';
import { apiClient } from './api/client';
import { djAudioEngine } from './audio/djAudioEngine';
import { AppHeader } from './components/AppHeader';
import { GlobalPlayer } from './components/player/GlobalPlayer';
import { Sidebar } from './components/Sidebar';
import { Button } from './components/ui/Button';
import { PlayerProvider } from './context/PlayerContext';
import { useAppRouter } from './router/appRouter';
import type {
  DeckId,
  DeckState,
  OmniSearchResult,
  SecurityStatusResponse,
  UnifiedTrack,
} from './types/music';
import { buildHotCuesFromSections } from './utils/camelot';
import { DjModeProView } from './views/DjModeProView';
import { DownloadStudioView } from './views/DownloadStudioView';
import { LibraryManagerView } from './views/LibraryManagerView';
import { OmniSearchView } from './views/OmniSearchView';
import { PlaylistsStudioView } from './views/PlaylistsStudioView';
import { ProvidersStatusView } from './views/ProvidersStatusView';
import { QualityDashboardView } from './views/QualityDashboardView';
import { SpectrumInspectorView } from './views/SpectrumInspectorView';

const makeInitialDeck = (deck: DeckId): DeckState => ({
  deck,
  track: null,
  audioUrl: null,
  isPlaying: false,
  currentTime: 0,
  duration: 0,
  pitchRate: 1.0,
  pitchRange: 0.08,
  keyLock: true,
  cuePoint: 0,
  eqLow: 0,
  eqMid: 0,
  eqHigh: 0,
  filter: 0,
  trimGain: 1.0,
  hotCues: buildHotCuesFromSections(null, null),
  waveform: null,
  waveformStatus: 'idle',
  waveformError: null,
  rmsL: 0,
  rmsR: 0,
  peakL: 0,
  peakR: 0,
});

export function App() {
  const { route, navigate } = useAppRouter();
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [tracks, setTracks] = useState<UnifiedTrack[]>([]);
  const [djPlaylistTracks, setDjPlaylistTracks] = useState<UnifiedTrack[] | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [wsLastEvent, setWsLastEvent] = useState<Record<string, unknown> | null>(null);
  const [crossfader, setCrossfader] = useState(0);
  const [deckA, setDeckA] = useState<DeckState>(() => makeInitialDeck('A'));
  const [deckB, setDeckB] = useState<DeckState>(() => makeInitialDeck('B'));
  const [securityStatus, setSecurityStatus] = useState<SecurityStatusResponse | null>(null);
  const decodeAbortRef = useRef<Record<DeckId, AbortController | null>>({ A: null, B: null });

  const refreshTracks = useCallback(async () => {
    try {
      const list = await apiClient.getTracks(500);
      setTracks(list);
    } catch {
      // Backend might be restarting
    }
  }, []);

  const refreshSecurityStatus = useCallback(async () => {
    try {
      const sec = await apiClient.getSecurityStatus();
      setSecurityStatus(sec);
    } catch {
      // Ignore if offline
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    void apiClient
      .getTracks(500)
      .then((list) => {
        if (!cancelled) setTracks(list);
      })
      .catch(() => {});
    void apiClient
      .getSecurityStatus()
      .then((sec) => {
        if (!cancelled) setSecurityStatus(sec);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  // Live WebSocket telemetry for background batch jobs
  useEffect(() => {
    let ws: WebSocket | null = null;
    let retryTimer: number | undefined;

    const connect = () => {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      ws = new WebSocket(`${proto}//${window.location.host}/api/ws/progress`);
      ws.onopen = () => setWsConnected(true);
      ws.onmessage = (ev) => {
        try {
          const parsed = JSON.parse(ev.data) as Record<string, unknown>;
          setWsLastEvent(parsed);
          void refreshTracks();
        } catch {
          // Ignore malformed payload
        }
      };
      ws.onclose = () => {
        setWsConnected(false);
        retryTimer = window.setTimeout(connect, 3500);
      };
    };

    connect();
    return () => {
      if (retryTimer) window.clearTimeout(retryTimer);
      ws?.close();
    };
  }, [refreshTracks]);

  const updateDeck = (deck: DeckId, updater: (prev: DeckState) => DeckState) => {
    if (deck === 'A') setDeckA(updater);
    else setDeckB(updater);
  };

  const handleLoadTrack = async (deck: DeckId, track: UnifiedTrack, autoPlay = false) => {
    const audioUrl = track.local_path
      ? `/api/audio/stream/${track.id}`
      : track.preview_url || null;
    if (!audioUrl) return;

    djAudioEngine.loadUrl(deck, audioUrl);
    djAudioEngine.setPitchRate(deck, 1.0);
    djAudioEngine.setKeyLock(deck, true);

    const hotCues = buildHotCuesFromSections(track.sections_json, track.beatgrid_json);
    updateDeck(deck, (prev) => ({
      ...prev,
      track,
      audioUrl,
      isPlaying: false,
      currentTime: 0,
      duration: track.duration_ms ? track.duration_ms / 1000 : 0,
      pitchRate: 1.0,
      cuePoint: 0,
      hotCues,
      waveform: null,
      waveformStatus: 'loading',
      waveformError: null,
    }));

    if (autoPlay) {
      try {
        await djAudioEngine.play(deck);
      } catch {
        // Autoplay policy guard
      }
    }

    decodeAbortRef.current[deck]?.abort();
    const controller = new AbortController();
    decodeAbortRef.current[deck] = controller;

    const wf = await djAudioEngine.decodeRgbWaveform(audioUrl, 480, controller.signal);
    if (controller.signal.aborted) return;

    if (wf) {
      updateDeck(deck, (prev) =>
        prev.track?.id === track.id
          ? {
              ...prev,
              waveform: wf,
              waveformStatus: 'ready',
              waveformError: null,
              duration: wf.duration || prev.duration,
            }
          : prev,
      );
    } else {
      updateDeck(deck, (prev) =>
        prev.track?.id === track.id
          ? {
              ...prev,
              waveform: null,
              waveformStatus: 'error',
              waveformError: 'Waveform indisponível para esta origem (seek e beatgrid ativos)',
            }
          : prev,
      );
    }
  };

  const handleLoadPreviewToDeck = async (deck: DeckId, item: OmniSearchResult) => {
    const tempTrack: UnifiedTrack = {
      id: item.local_track_id || Date.now(),
      title: item.title,
      artist: item.artist,
      album: item.album,
      duration_ms: item.duration_ms || 30000,
      genres_raw: item.genres_raw,
      cover_url: item.cover_url,
      hd_cover_url: item.hd_cover_url,
      preview_url: item.preview_url,
      bpm: item.bpm,
      camelot_code: item.camelot_code,
    };
    await handleLoadTrack(deck, tempTrack, true);
    navigate('dj-mode');
  };

  const handleTogglePlay = async (deck: DeckId) => {
    await djAudioEngine.togglePlay(deck);
  };

  const handleCue = (deck: DeckId) => {
    const cur = deck === 'A' ? deckA : deckB;
    if (!cur.audioUrl) return;
    const live = djAudioEngine.getDeckTelemetry(deck);
    if (live.isPlaying) {
      djAudioEngine.pause(deck);
      djAudioEngine.seek(deck, cur.cuePoint);
    } else {
      updateDeck(deck, (prev) => ({ ...prev, cuePoint: live.currentTime }));
      djAudioEngine.seek(deck, live.currentTime);
    }
  };

  const handleSync = (targetDeck: DeckId) => {
    const target = targetDeck === 'A' ? deckA : deckB;
    const master = targetDeck === 'A' ? deckB : deckA;
    if (!target.track?.bpm || !master.track?.bpm) return;

    const masterBpm = master.track.bpm * master.pitchRate;
    let ratio = masterBpm / target.track.bpm;
    if (ratio > 1.45) ratio /= 2;
    if (ratio < 0.65) ratio *= 2;
    const clamped = Math.max(1 - target.pitchRange, Math.min(1 + target.pitchRange, ratio));
    djAudioEngine.setPitchRate(targetDeck, clamped);
    updateDeck(targetDeck, (prev) => ({ ...prev, pitchRate: clamped }));
  };

  const handleSeek = (deck: DeckId, sec: number) => {
    djAudioEngine.seek(deck, sec);
  };

  const handlePitchChange = (deck: DeckId, rate: number) => {
    djAudioEngine.setPitchRate(deck, rate);
    updateDeck(deck, (prev) => ({ ...prev, pitchRate: rate }));
  };

  const handleTogglePitchRange = (deck: DeckId) => {
    updateDeck(deck, (prev) => ({
      ...prev,
      pitchRange: prev.pitchRange === 0.08 ? 0.16 : 0.08,
    }));
  };

  const handleToggleKeyLock = (deck: DeckId) => {
    const cur = deck === 'A' ? deckA : deckB;
    const next = !cur.keyLock;
    djAudioEngine.setKeyLock(deck, next);
    updateDeck(deck, (prev) => ({ ...prev, keyLock: next }));
  };

  const handleEqChange = (deck: DeckId, band: 'low' | 'mid' | 'high', val: number) => {
    djAudioEngine.setEq(deck, band, val);
    updateDeck(deck, (prev) => ({
      ...prev,
      ...(band === 'low' ? { eqLow: val } : band === 'mid' ? { eqMid: val } : { eqHigh: val }),
    }));
  };

  const handleFilterChange = (deck: DeckId, val: number) => {
    djAudioEngine.setFilter(deck, val);
    updateDeck(deck, (prev) => ({ ...prev, filter: val }));
  };

  const handleHotCueClick = (deck: DeckId, idx: number, shiftKey: boolean) => {
    const cur = deck === 'A' ? deckA : deckB;
    const cue = cur.hotCues[idx];
    if (!cue) return;
    if (shiftKey || cue.timeSec === null) {
      const liveTime = djAudioEngine.getDeckTelemetry(deck).currentTime;
      updateDeck(deck, (prev) => {
        const nextCues = [...prev.hotCues];
        nextCues[idx] = { ...nextCues[idx], timeSec: Number(liveTime.toFixed(2)) };
        return { ...prev, hotCues: nextCues };
      });
    } else {
      djAudioEngine.seek(deck, cue.timeSec);
    }
  };

  const handleCrossfaderChange = (pos: number) => {
    setCrossfader(pos);
    djAudioEngine.setCrossfader(pos);
  };

  const activeView = route.view;
  const qualityFilter = route.params.filter || 'ALL';
  const parsedTrackParam = route.params.track ? Number(route.params.track) : null;
  const spectrumTrackId =
    parsedTrackParam !== null && Number.isFinite(parsedTrackParam) ? parsedTrackParam : null;

  return (
    <PlayerProvider tracks={tracks} authEpoch={securityStatus?.admin_authenticated ? 1 : 0}>
      <div className="h-screen flex flex-col overflow-hidden bg-[#111317] text-[#EEF1F6]">
        <div className="flex-1 flex min-h-0 overflow-hidden">
          <Sidebar
            activeView={activeView}
            onNavigate={(view) => navigate(view)}
            collapsed={sidebarCollapsed}
            onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
            mobileOpen={mobileNavOpen}
            onCloseMobile={() => setMobileNavOpen(false)}
            wsConnected={wsConnected}
            deckA={deckA}
            deckB={deckB}
            securityStatus={securityStatus}
            onSecurityRefresh={refreshSecurityStatus}
          />

          <div className="flex-1 flex flex-col min-w-0 min-h-0">
            <AppHeader
              activeView={activeView}
              trackCount={tracks.length}
              wsConnected={wsConnected}
              onOpenMobileNav={() => setMobileNavOpen(true)}
            />

            <main className="flex-1 min-h-0 overflow-y-auto p-3.5 md:p-5">
              {route.unknownPath && (
                <div className="mb-4 studio-panel p-3.5 border-[#F59E0B]/35 bg-[#F59E0B]/8 flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-center gap-2 text-xs text-[#FCD34D]">
                    <Compass className="w-4 h-4 shrink-0 text-[#F59E0B]" />
                    <span>
                      Rota <code className="font-mono-tech text-[#EEF1F6]">{route.unknownPath}</code>{' '}
                      não encontrada. Exibindo a Biblioteca principal.
                    </span>
                  </div>
                  <Button variant="secondary" size="xs" onClick={() => navigate('library', { replace: true })}>
                    Ir para /library
                  </Button>
                </div>
              )}

              {activeView === 'dj-mode' && (
                <DjModeProView
                  tracks={tracks}
                  playlistFilterTracks={djPlaylistTracks}
                  onClearPlaylistFilter={() => setDjPlaylistTracks(null)}
                  deckA={deckA}
                  deckB={deckB}
                  crossfader={crossfader}
                  onLoadTrack={handleLoadTrack}
                  onTogglePlay={handleTogglePlay}
                  onCue={handleCue}
                  onSync={handleSync}
                  onSeek={handleSeek}
                  onPitchChange={handlePitchChange}
                  onTogglePitchRange={handleTogglePitchRange}
                  onToggleKeyLock={handleToggleKeyLock}
                  onEqChange={handleEqChange}
                  onFilterChange={handleFilterChange}
                  onHotCueClick={handleHotCueClick}
                  onCrossfaderChange={handleCrossfaderChange}
                  onRefreshTracks={refreshTracks}
                />
              )}

              {activeView === 'spectrum' && (
                <SpectrumInspectorView
                  tracks={tracks}
                  deckA={deckA}
                  deckB={deckB}
                  initialTrackId={spectrumTrackId}
                  onRefreshTracks={refreshTracks}
                />
              )}

              {activeView === 'quality-dashboard' && (
                <QualityDashboardView
                  onNavigateToFilteredLibrary={(filterKey) => {
                    navigate('library', { params: { filter: filterKey } });
                  }}
                />
              )}

              {activeView === 'playlists' && (
                <PlaylistsStudioView
                  tracks={tracks}
                  onOpenPlaylistInDj={(plTracks) => {
                    setDjPlaylistTracks(plTracks);
                    navigate('dj-mode');
                  }}
                />
              )}

              {activeView === 'downloads' && (
                <DownloadStudioView
                  tracks={tracks}
                  wsLastEvent={wsLastEvent}
                  onRefreshTracks={refreshTracks}
                />
              )}

              {activeView === 'search' && (
                <OmniSearchView
                  onLoadPreviewToDeck={handleLoadPreviewToDeck}
                  onTrackImported={refreshTracks}
                />
              )}

              {activeView === 'library' && (
                <LibraryManagerView
                  tracks={tracks}
                  wsLastEvent={wsLastEvent}
                  qualityFilter={qualityFilter}
                  onClearQualityFilter={() => navigate('library', { replace: true })}
                  onInspectInSpectrum={(trackId) => navigate('spectrum', { params: { track: trackId } })}
                  onRefreshTracks={refreshTracks}
                />
              )}

              {activeView === 'providers' && (
                <ProvidersStatusView tracks={tracks} securityStatus={securityStatus} />
              )}
            </main>
          </div>
        </div>

        <GlobalPlayer />
      </div>
    </PlayerProvider>
  );
}

export default App;
