import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { PlaybackApiError, playbackClient } from '../api/playbackClient';
import { djAudioEngine } from '../audio/djAudioEngine';
import type { UnifiedTrack } from '../types/music';
import type {
  DuplicatePolicy,
  EnrichedQueueItem,
  PlaybackDiagnosticsSnapshot,
  PlaybackErrorCategory,
  PlaybackProviderCapability,
  PlaybackSession,
  PlaybackState,
  PlayResponse,
  QualityPreference,
  QueueNavigationResponse,
  QueuePlayNowResponse,
  QueueSnapshot,
  RepeatMode,
  ResolvedPlaybackSource,
  SourceSelectionDecision,
  TrackPlaybackResolution,
} from '../types/playback';
import {
  EMPTY_QUEUE_SNAPSHOT,
  PlayerContext,
  type PlayerContextValue,
  type PlayTrackOptions,
} from './playerContextValue';

const UI_PREFS_STORAGE_KEY = 'omniplaylist_player_ui_prefs_v1';
const PROGRESS_REPORT_INTERVAL_MS = 5000;

interface StoredUiPrefs {
  volume?: number;
  muted?: boolean;
  preference?: QualityPreference;
}

function loadUiPrefs(): StoredUiPrefs {
  if (typeof window === 'undefined' || !window.localStorage) return {};
  try {
    const raw = window.localStorage.getItem(UI_PREFS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as StoredUiPrefs;
    const volume =
      typeof parsed.volume === 'number' && Number.isFinite(parsed.volume)
        ? Math.max(0, Math.min(1, parsed.volume))
        : 0.85;
    const muted = Boolean(parsed.muted);
    const pref =
      parsed.preference === 'lossless_first' ||
      parsed.preference === 'low_latency' ||
      parsed.preference === 'preview_fallback_only'
        ? parsed.preference
        : 'lossless_first';
    return { volume, muted, preference: pref };
  } catch {
    return {};
  }
}

function saveUiPrefs(prefs: Required<StoredUiPrefs>): void {
  if (typeof window === 'undefined' || !window.localStorage) return;
  try {
    window.localStorage.setItem(UI_PREFS_STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // Ignore storage quota or private-mode restrictions
  }
}

function buildFallbackTrack(res: TrackPlaybackResolution): UnifiedTrack {
  return {
    id: res.track_id,
    title: res.title,
    artist: res.artist,
    album: res.album ?? null,
    duration_ms: res.duration_ms ?? null,
    genres_raw: '',
    cover_url: res.cover_url ?? null,
  };
}

function buildSourceFromSelection(
  selection: SourceSelectionDecision,
  trackId: number,
  caps: PlaybackProviderCapability[],
): ResolvedPlaybackSource | null {
  if (!selection.selected_source_id || !selection.selected_provider_id) return null;
  const rank = selection.candidates_ranked.find((c) => c.source_id === selection.selected_source_id);
  const cap = caps.find((c) => c.provider_id === selection.selected_provider_id);
  return {
    source_id: selection.selected_source_id,
    provider_id: selection.selected_provider_id,
    provider_name: cap?.name || selection.selected_provider_id,
    source_type: selection.selected_source_type,
    playable: true,
    is_preview: rank?.is_preview ?? selection.selected_source_type === 'authorized_preview',
    requires_proxy: cap?.requires_backend_proxy ?? selection.selected_source_id !== 'local',
    range_support: rank?.range_support ?? cap?.range_support ?? 'unknown',
    stream_url: selection.selected_stream_url || playbackClient.buildStreamUrl(trackId, selection.selected_source_id),
    quality_evidence_type: rank?.quality_evidence_type ?? 'DECLARED',
    origin_classification: rank?.origin_classification ?? 'UNKNOWN_SOURCE',
    suspected_transcode: false,
    is_derivative: false,
    playback_tier: cap?.playback_tier ?? 'stream',
  };
}

function extractFailureReason(res: PlayResponse): string {
  if (res.selection?.unavailable_reason) {
    return res.selection.unavailable_reason;
  }
  const errs = res.session?.errors;
  if (errs && errs.length > 0) {
    return errs[errs.length - 1].message;
  }
  return 'Nenhuma fonte de áudio reproduzível disponível para esta faixa.';
}

let activeProviderCount = 0;

interface PlayerProviderProps {
  children: React.ReactNode;
  tracks: UnifiedTrack[];
  authEpoch?: number;
}

export const PlayerProvider: React.FC<PlayerProviderProps> = ({ children, tracks, authEpoch = 0 }) => {
  const initialPrefs = useMemo(() => loadUiPrefs(), []);

  const [fallbackTrackMap, setFallbackTrackMap] = useState<Record<number, UnifiedTrack>>({});
  const [currentTrackId, setCurrentTrackId] = useState<number | null>(null);
  const [playbackState, setPlaybackState] = useState<PlaybackState>('idle');
  const [isPlaying, setIsPlaying] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [volume, setVolumeState] = useState<number>(initialPrefs.volume ?? 0.85);
  const [muted, setMutedState] = useState<boolean>(initialPrefs.muted ?? false);
  const [preference, setPreferenceState] = useState<QualityPreference>(
    initialPrefs.preference ?? 'lossless_first',
  );
  const [restoredFromBackend, setRestoredFromBackend] = useState(false);

  const [queue, setQueue] = useState<QueueSnapshot>(EMPTY_QUEUE_SNAPSHOT);
  const [activeSession, setActiveSession] = useState<PlaybackSession | null>(null);
  const [selectedSource, setSelectedSource] = useState<ResolvedPlaybackSource | null>(null);
  const [selection, setSelection] = useState<SourceSelectionDecision | null>(null);
  const [resolution, setResolution] = useState<TrackPlaybackResolution | null>(null);
  const [capabilities, setCapabilities] = useState<PlaybackProviderCapability[]>([]);
  const [diagnostics, setDiagnostics] = useState<PlaybackDiagnosticsSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [authRequired, setAuthRequired] = useState(false);

  const [queueOpen, setQueueOpen] = useState(false);
  const [expandedOpen, setExpandedOpen] = useState(false);

  const isPrimaryRef = useRef(false);
  const opSeqRef = useRef(0);
  const inFlightAbortRef = useRef<AbortController | null>(null);
  const recoveryInFlightRef = useRef(false);
  const retryTimerRef = useRef<number | null>(null);
  const endHandledSessionRef = useRef<string | null>(null);
  const pendingSeekOnLoadRef = useRef<number | null>(null);

  const activeSessionRef = useRef<PlaybackSession | null>(null);
  const selectedSourceRef = useRef<ResolvedPlaybackSource | null>(null);
  const capabilitiesRef = useRef<PlaybackProviderCapability[]>([]);
  const preferenceRef = useRef<QualityPreference>(preference);
  const isPlayingRef = useRef(false);
  const durationRef = useRef(0);
  const currentTimeRef = useRef(0);

  useEffect(() => {
    activeSessionRef.current = activeSession;
    selectedSourceRef.current = selectedSource;
    capabilitiesRef.current = capabilities;
    preferenceRef.current = preference;
    isPlayingRef.current = isPlaying;
    durationRef.current = duration;
    currentTimeRef.current = currentTime;
  }, [activeSession, selectedSource, capabilities, preference, isPlaying, duration, currentTime]);

  const playedAccumulatorRef = useRef(0);
  const lastAudioTimeRef = useRef(0);
  const lastProgressSentAtRef = useRef(0);

  const tracksById = useMemo(() => {
    const map = new Map<number, UnifiedTrack>();
    for (const key of Object.keys(fallbackTrackMap)) {
      const idNum = Number(key);
      if (Number.isFinite(idNum)) map.set(idNum, fallbackTrackMap[idNum]);
    }
    for (const t of tracks) {
      map.set(t.id, t);
    }
    return map;
  }, [tracks, fallbackTrackMap]);

  const currentTrack = useMemo(
    () => (currentTrackId !== null ? tracksById.get(currentTrackId) ?? null : null),
    [currentTrackId, tracksById],
  );

  const previousTracks = useMemo<EnrichedQueueItem[]>(() => {
    if (queue.current_index === null || queue.current_index <= 0) return [];
    return queue.items.slice(0, queue.current_index).map((item) => ({
      ...item,
      track: tracksById.get(item.track_id) ?? null,
    }));
  }, [queue, tracksById]);

  const upcomingTracks = useMemo<EnrichedQueueItem[]>(() => {
    const start = queue.current_index === null ? 0 : queue.current_index + 1;
    return queue.items.slice(start).map((item) => ({
      ...item,
      track: tracksById.get(item.track_id) ?? null,
    }));
  }, [queue, tracksById]);

  const applyQueueSnapshot = useCallback((snap: QueueSnapshot | null | undefined) => {
    if (!snap || !Array.isArray(snap.items)) return;
    setQueue(snap);
  }, []);

  const handleApiError = useCallback((err: unknown, fallbackMessage: string): string => {
    if (err instanceof PlaybackApiError) {
      if (err.isAuthError) {
        setAuthRequired(true);
        const msg =
          'Autenticação administrativa necessária para controlar a reprodução. Faça login no cadeado da barra lateral.';
        setError(msg);
        return msg;
      }
      setError(err.detail);
      return err.detail;
    }
    const msg = err instanceof Error && err.message ? err.message : fallbackMessage;
    setError(msg);
    return msg;
  }, []);

  const cacheResolutionTrack = useCallback((res: TrackPlaybackResolution) => {
    setFallbackTrackMap((prev) => ({
      ...prev,
      [res.track_id]: prev[res.track_id] ? { ...prev[res.track_id], ...buildFallbackTrack(res) } : buildFallbackTrack(res),
    }));
  }, []);

  const syncResolutionForTrack = useCallback(
    async (
      trackId: number,
      preferredSourceId: string | null | undefined,
      pref: QualityPreference,
      signal?: AbortSignal,
    ): Promise<TrackPlaybackResolution | null> => {
      try {
        const res = await playbackClient.resolveTrack(trackId, pref, signal);
        cacheResolutionTrack(res);
        setResolution(res);
        if (res.selection) setSelection(res.selection);
        const targetId = preferredSourceId || res.recommended_source_id;
        const found = res.sources.find((s) => s.source_id === targetId) || res.sources.find((s) => s.playable) || null;
        if (found) setSelectedSource(found);
        if (res.duration_ms && durationRef.current <= 0) {
          setDuration(res.duration_ms / 1000);
        }
        return res;
      } catch {
        return null;
      }
    },
    [cacheResolutionTrack],
  );

  // Sync volume & mute to djAudioEngine & persist UI-only preferences
  useEffect(() => {
    djAudioEngine.setGlobalVolume(volume);
    djAudioEngine.setGlobalMuted(muted);
    saveUiPrefs({ volume, muted, preference });
  }, [volume, muted, preference]);

  const clearScheduledRetry = useCallback(() => {
    if (retryTimerRef.current !== null) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
  }, []);

  const applyPlayResult = useCallback(
    async (
      res: PlayResponse,
      opSeq: number,
      signal: AbortSignal,
      trackHint?: UnifiedTrack | null,
      prefUsed?: QualityPreference,
    ): Promise<boolean> => {
      if (opSeq !== opSeqRef.current || signal.aborted) return false;

      if (trackHint) {
        setFallbackTrackMap((prev) => ({ ...prev, [trackHint.id]: trackHint }));
      }

      if (!res.accepted) {
        djAudioEngine.stopGlobal();
        setActiveSession(res.session);
        setSelection(res.selection);
        setSelectedSource(null);
        setPlaybackState('error');
        setIsPlaying(false);
        setIsLoading(false);
        setError(extractFailureReason(res));
        if (res.session?.track_id) {
          setCurrentTrackId(res.session.track_id);
          void syncResolutionForTrack(res.session.track_id, null, prefUsed ?? preferenceRef.current, signal);
        }
        return false;
      }

      const sess = res.session;
      const sel = res.selection;
      const tid = sess?.track_id ?? sel?.track_id ?? null;
      if (tid !== null) {
        setCurrentTrackId(tid);
      }
      setActiveSession(sess);
      setSelection(sel);
      setPlaybackState(res.state);
      setRestoredFromBackend(false);
      endHandledSessionRef.current = null;
      playedAccumulatorRef.current = 0;
      lastAudioTimeRef.current = 0;
      pendingSeekOnLoadRef.current = null;

      const resolvedSrc =
        sel && tid !== null ? buildSourceFromSelection(sel, tid, capabilitiesRef.current) : null;
      if (resolvedSrc) {
        setSelectedSource(resolvedSrc);
      }

      if (tid !== null) {
        void syncResolutionForTrack(
          tid,
          sess?.source_id ?? sel?.selected_source_id,
          prefUsed ?? preferenceRef.current,
          signal,
        );
      }

      const streamUrl =
        sel?.selected_stream_url ||
        (tid !== null ? playbackClient.buildStreamUrl(tid, sess?.source_id ?? sel?.selected_source_id) : null);
      if (!streamUrl) {
        setIsLoading(false);
        setIsPlaying(false);
        setPlaybackState('error');
        setError('URL de stream ausente na resposta do servidor.');
        return false;
      }

      djAudioEngine.loadGlobalUrl(streamUrl);
      try {
        await djAudioEngine.playGlobal();
        if (opSeq !== opSeqRef.current || signal.aborted) return false;
        setIsPlaying(true);
        setIsLoading(false);
        setPlaybackState('playing');
        return true;
      } catch (playErr) {
        if (opSeq !== opSeqRef.current || signal.aborted) return false;
        const name = playErr instanceof Error ? playErr.name : '';
        if (name === 'NotAllowedError') {
          setIsPlaying(false);
          setIsLoading(false);
          setPlaybackState('paused');
          setError('Autoplay bloqueado pelo navegador. Clique em Play para iniciar a reprodução.');
          return true;
        }
        if (name === 'AbortError') {
          return false;
        }
        setIsPlaying(false);
        setIsLoading(false);
        setPlaybackState('error');
        setError('Não foi possível iniciar a reprodução do fluxo de áudio.');
        return false;
      }
    },
    [syncResolutionForTrack],
  );

  const playTrack = useCallback(
    async (trackId: number, options?: PlayTrackOptions): Promise<boolean> => {
      clearScheduledRetry();
      inFlightAbortRef.current?.abort();
      const controller = new AbortController();
      inFlightAbortRef.current = controller;
      const opSeq = ++opSeqRef.current;
      const pref = options?.preference ?? preferenceRef.current;

      setError(null);
      setAuthRequired(false);
      setIsLoading(true);
      setPlaybackState('resolving');
      setCurrentTrackId(trackId);
      setCurrentTime(0);

      try {
        const res = await playbackClient.play(
          {
            track_id: trackId,
            source_id: options?.sourceId ?? null,
            preference: pref,
            auto_play: true,
            idempotency_key: options?.idempotencyKey ?? undefined,
          },
          controller.signal,
        );
        const ok = await applyPlayResult(res, opSeq, controller.signal, options?.trackHint, pref);
        if (opSeq === opSeqRef.current && !controller.signal.aborted) {
          void playbackClient
            .getQueue(controller.signal)
            .then((q) => {
              if (opSeq === opSeqRef.current) applyQueueSnapshot(q);
            })
            .catch(() => {});
        }
        return ok;
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return false;
        if (controller.signal.aborted || opSeq !== opSeqRef.current) return false;
        setIsLoading(false);
        setIsPlaying(false);
        setPlaybackState('error');
        handleApiError(err, 'Falha ao iniciar reprodução.');
        return false;
      }
    },
    [applyPlayResult, applyQueueSnapshot, clearScheduledRetry, handleApiError],
  );

  const switchSource = useCallback(
    async (sourceId: string): Promise<boolean> => {
      if (currentTrackId === null) return false;
      return playTrack(currentTrackId, { sourceId });
    },
    [currentTrackId, playTrack],
  );

  const stop = useCallback(async () => {
    clearScheduledRetry();
    inFlightAbortRef.current?.abort();
    opSeqRef.current += 1;
    const sid = activeSessionRef.current?.active ? activeSessionRef.current.session_id : null;
    djAudioEngine.stopGlobal();
    setIsPlaying(false);
    setIsLoading(false);
    setPlaybackState('idle');
    setCurrentTime(0);
    setActiveSession(null);
    setRestoredFromBackend(false);
    playedAccumulatorRef.current = 0;

    try {
      await playbackClient.stop(sid);
    } catch (err) {
      if (!(err instanceof PlaybackApiError && (err.isNotFound || err.isConflict))) {
        handleApiError(err, 'Erro ao encerrar sessão de reprodução.');
      }
    }
  }, [clearScheduledRetry, handleApiError]);

  const pause = useCallback(async () => {
    djAudioEngine.pauseGlobal();
    setIsPlaying(false);
    setIsLoading(false);
    setPlaybackState('paused');
    const sess = activeSessionRef.current;
    if (!sess || !sess.active) return;
    try {
      const res = await playbackClient.transitionSession(sess.session_id, { action: 'pause' });
      if (res.session) setActiveSession(res.session);
    } catch (err) {
      if (err instanceof PlaybackApiError && (err.isAuthError || err.isNotFound)) {
        if (err.isAuthError) handleApiError(err, 'Autenticação necessária.');
      }
    }
  }, [handleApiError]);

  const resume = useCallback(async () => {
    const sess = activeSessionRef.current;
    const tid = currentTrackId ?? sess?.track_id ?? null;
    if (tid === null) return;

    const audioState = djAudioEngine.getGlobalState();
    const expectedUrl =
      selectedSourceRef.current?.stream_url || playbackClient.buildStreamUrl(tid, sess?.source_id);

    if (!audioState.initialized || !audioState.src) {
      if (sess?.position_seconds && sess.position_seconds > 0) {
        pendingSeekOnLoadRef.current = sess.position_seconds;
      }
      djAudioEngine.loadGlobalUrl(expectedUrl);
    }

    setError(null);
    setAuthRequired(false);
    try {
      await djAudioEngine.playGlobal();
      setIsPlaying(true);
      setRestoredFromBackend(false);
      setPlaybackState('playing');
    } catch (err) {
      setIsPlaying(false);
      setPlaybackState('error');
      setError(err instanceof Error ? err.message : 'Falha ao retomar reprodução.');
      return;
    }

    if (sess && sess.active && (sess.state === 'paused' || sess.state === 'buffering' || sess.state === 'ready')) {
      const action = sess.state === 'ready' ? 'play' : 'resume';
      try {
        const res = await playbackClient.transitionSession(sess.session_id, { action });
        if (res.session) setActiveSession(res.session);
      } catch (err) {
        if (err instanceof PlaybackApiError && err.isAuthError) {
          handleApiError(err, 'Autenticação necessária.');
        }
      }
    }
  }, [currentTrackId, handleApiError]);

  const togglePlayPause = useCallback(async () => {
    if (isPlayingRef.current) {
      await pause();
    } else if (currentTrackId !== null || activeSessionRef.current) {
      await resume();
    } else if (queue.current_item) {
      await playTrack(queue.current_item.track_id);
    } else if (queue.items.length > 0) {
      await playTrack(queue.items[0].track_id);
    }
  }, [currentTrackId, pause, playTrack, queue, resume]);

  const canSeek = useMemo(() => {
    if (!selectedSource) return duration > 0;
    if (selectedSource.range_support === 'unsupported') return false;
    return duration > 0;
  }, [selectedSource, duration]);

  const isPreviewSource = Boolean(
    selectedSource?.is_preview ||
      selectedSource?.source_type === 'authorized_preview' ||
      currentTrack?.is_preview,
  );

  const seek = useCallback(
    (timeSec: number) => {
      if (selectedSourceRef.current?.range_support === 'unsupported') {
        setError('Busca de posição indisponível: origem remota não suporta Range HTTP.');
        return;
      }
      if (djAudioEngine.seekGlobal(timeSec)) {
        lastAudioTimeRef.current = timeSec;
        setCurrentTime(timeSec);
      }
    },
    [],
  );

  const nextTrack = useCallback(
    async (forceAdvance = true) => {
      clearScheduledRetry();
      inFlightAbortRef.current?.abort();
      const controller = new AbortController();
      inFlightAbortRef.current = controller;
      const opSeq = ++opSeqRef.current;

      setError(null);
      setIsLoading(true);
      try {
        const nav = (await playbackClient.controlQueue(
          { action: 'next', force_advance: forceAdvance },
          controller.signal,
        )) as QueueNavigationResponse;
        if (opSeq !== opSeqRef.current || controller.signal.aborted) return;
        applyQueueSnapshot(nav.queue);
        if (!nav.has_track) {
          djAudioEngine.stopGlobal();
          setIsPlaying(false);
          setIsLoading(false);
          setPlaybackState('idle');
          setActiveSession(null);
          setCurrentTime(0);
          return;
        }
        await applyPlayResult(
          {
            accepted: Boolean(nav.accepted),
            deduplicated: Boolean(nav.deduplicated),
            superseded: Boolean(nav.superseded),
            state: nav.state ?? 'ready',
            session: nav.session ?? null,
            selection: nav.selection ?? null,
          },
          opSeq,
          controller.signal,
        );
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setIsLoading(false);
        handleApiError(err, 'Falha ao avançar para próxima faixa.');
      }
    },
    [applyPlayResult, applyQueueSnapshot, clearScheduledRetry, handleApiError],
  );

  const previousTrack = useCallback(
    async (forceRetreat = true) => {
      if (currentTime > 3 && canSeek) {
        seek(0);
        return;
      }
      clearScheduledRetry();
      inFlightAbortRef.current?.abort();
      const controller = new AbortController();
      inFlightAbortRef.current = controller;
      const opSeq = ++opSeqRef.current;

      setError(null);
      setIsLoading(true);
      try {
        const nav = (await playbackClient.controlQueue(
          { action: 'previous', force_advance: forceRetreat },
          controller.signal,
        )) as QueueNavigationResponse;
        if (opSeq !== opSeqRef.current || controller.signal.aborted) return;
        applyQueueSnapshot(nav.queue);
        if (!nav.has_track) {
          setIsLoading(false);
          return;
        }
        await applyPlayResult(
          {
            accepted: Boolean(nav.accepted),
            deduplicated: Boolean(nav.deduplicated),
            superseded: Boolean(nav.superseded),
            state: nav.state ?? 'ready',
            session: nav.session ?? null,
            selection: nav.selection ?? null,
          },
          opSeq,
          controller.signal,
        );
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setIsLoading(false);
        handleApiError(err, 'Falha ao voltar para faixa anterior.');
      }
    },
    [applyPlayResult, applyQueueSnapshot, canSeek, clearScheduledRetry, currentTime, handleApiError, seek],
  );

  const addToQueue = useCallback(
    async (trackIds: number[], duplicatePolicy: DuplicatePolicy = 'allow') => {
      if (!trackIds.length) return;
      try {
        const snap = await playbackClient.modifyQueueItems<QueueSnapshot>({
          action: 'add',
          track_ids: trackIds,
          duplicate_policy: duplicatePolicy,
        });
        applyQueueSnapshot(snap);
      } catch (err) {
        handleApiError(err, 'Falha ao adicionar faixas na fila.');
      }
    },
    [applyQueueSnapshot, handleApiError],
  );

  const playNextInQueue = useCallback(
    async (trackId: number) => {
      try {
        const snap = await playbackClient.modifyQueueItems<QueueSnapshot>({
          action: 'play_next',
          track_ids: [trackId],
        });
        applyQueueSnapshot(snap);
      } catch (err) {
        handleApiError(err, 'Falha ao agendar faixa em seguida.');
      }
    },
    [applyQueueSnapshot, handleApiError],
  );

  const playNowInQueue = useCallback(
    async (trackId: number): Promise<boolean> => {
      clearScheduledRetry();
      inFlightAbortRef.current?.abort();
      const controller = new AbortController();
      inFlightAbortRef.current = controller;
      const opSeq = ++opSeqRef.current;

      setError(null);
      setAuthRequired(false);
      setIsLoading(true);
      setPlaybackState('resolving');
      setCurrentTrackId(trackId);

      try {
        const res = await playbackClient.modifyQueueItems<QueuePlayNowResponse>(
          { action: 'play_now', track_ids: [trackId] },
          controller.signal,
        );
        if (opSeq !== opSeqRef.current || controller.signal.aborted) return false;
        applyQueueSnapshot(res.queue);
        return await applyPlayResult(res.playback, opSeq, controller.signal);
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return false;
        setIsLoading(false);
        setIsPlaying(false);
        setPlaybackState('error');
        handleApiError(err, 'Falha ao reproduzir faixa imediatamente.');
        return false;
      }
    },
    [applyPlayResult, applyQueueSnapshot, clearScheduledRetry, handleApiError],
  );

  const loadPlaylistToQueue = useCallback(
    async (playlistId: number, replace = true, autoPlayFirst = false) => {
      try {
        const snap = await playbackClient.modifyQueueItems<QueueSnapshot>({
          action: 'load_playlist',
          playlist_id: playlistId,
          replace,
        });
        applyQueueSnapshot(snap);
        if (autoPlayFirst && snap.items.length > 0) {
          await playTrack(snap.items[0].track_id);
        }
      } catch (err) {
        handleApiError(err, 'Falha ao carregar playlist na fila.');
      }
    },
    [applyQueueSnapshot, handleApiError, playTrack],
  );

  const removeFromQueue = useCallback(
    async (itemId: string) => {
      try {
        const snap = await playbackClient.removeQueueItem(itemId);
        applyQueueSnapshot(snap);
      } catch (err) {
        handleApiError(err, 'Falha ao remover item da fila.');
      }
    },
    [applyQueueSnapshot, handleApiError],
  );

  const reorderQueue = useCallback(
    async (fromIndex: number, toIndex: number) => {
      try {
        const snap = await playbackClient.reorderQueue({ from_index: fromIndex, to_index: toIndex });
        applyQueueSnapshot(snap);
      } catch (err) {
        handleApiError(err, 'Falha ao reordenar fila.');
      }
    },
    [applyQueueSnapshot, handleApiError],
  );

  const toggleShuffle = useCallback(async () => {
    try {
      const snap = (await playbackClient.controlQueue({
        action: 'shuffle',
        enabled: !queue.shuffle_enabled,
      })) as QueueSnapshot;
      applyQueueSnapshot(snap);
    } catch (err) {
      handleApiError(err, 'Falha ao alternar modo aleatório.');
    }
  }, [applyQueueSnapshot, handleApiError, queue.shuffle_enabled]);

  const cycleRepeatMode = useCallback(async () => {
    const order: RepeatMode[] = ['off', 'all', 'one'];
    const next = order[(order.indexOf(queue.repeat_mode) + 1) % order.length];
    try {
      const snap = (await playbackClient.controlQueue({
        action: 'repeat',
        repeat_mode: next,
      })) as QueueSnapshot;
      applyQueueSnapshot(snap);
    } catch (err) {
      handleApiError(err, 'Falha ao alterar modo de repetição.');
    }
  }, [applyQueueSnapshot, handleApiError, queue.repeat_mode]);

  const clearQueue = useCallback(async () => {
    try {
      const snap = (await playbackClient.controlQueue({ action: 'clear' })) as QueueSnapshot;
      applyQueueSnapshot(snap);
    } catch (err) {
      handleApiError(err, 'Falha ao limpar fila.');
    }
  }, [applyQueueSnapshot, handleApiError]);

  const refreshCapabilities = useCallback(async () => {
    try {
      const caps = await playbackClient.getCapabilities();
      setCapabilities(caps.providers);
    } catch {
      // Optional telemetry refresh
    }
  }, []);

  const refreshDiagnostics = useCallback(async () => {
    try {
      const diag = await playbackClient.getDiagnostics();
      setDiagnostics(diag);
    } catch {
      // Optional diagnostics refresh
    }
  }, []);

  const refreshState = useCallback(async () => {
    try {
      const st = await playbackClient.getState();
      applyQueueSnapshot(st.queue);
      setAuthRequired(false);
      if (st.active_session && st.active_session.active) {
        const sess = st.active_session;
        setActiveSession(sess);
        setCurrentTrackId(sess.track_id);
        setCurrentTime(sess.position_seconds || 0);
        if (sess.duration_seconds) setDuration(sess.duration_seconds);

        const audioLive = djAudioEngine.getGlobalState();
        if (!audioLive.isPlaying) {
          setPlaybackState(sess.state === 'error' ? 'error' : 'paused');
          setIsPlaying(false);
          setRestoredFromBackend(true);
        }
        const res = await syncResolutionForTrack(sess.track_id, sess.source_id, preferenceRef.current);
        if (!audioLive.initialized && res) {
          const url =
            res.sources.find((s) => s.source_id === sess.source_id)?.stream_url ||
            res.recommended_stream_url;
          if (url) {
            if (sess.position_seconds > 0) {
              pendingSeekOnLoadRef.current = sess.position_seconds;
            }
            djAudioEngine.loadGlobalUrl(url);
          }
        }
      } else {
        const audioLive = djAudioEngine.getGlobalState();
        if (!audioLive.isPlaying) {
          setActiveSession(null);
          setPlaybackState(st.state);
          setRestoredFromBackend(false);
        }
      }
    } catch (err) {
      if (err instanceof PlaybackApiError && err.isAuthError) {
        setAuthRequired(true);
      }
    }
  }, [applyQueueSnapshot, syncResolutionForTrack]);

  // Mount hydration + re-sync on auth change
  useEffect(() => {
    const controller = new AbortController();
    void playbackClient
      .getCapabilities(controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setCapabilities(res.providers);
      })
      .catch(() => {});
    void Promise.resolve().then(() => {
      if (!controller.signal.aborted) {
        void refreshState();
      }
    });
    return () => controller.abort();
  }, [authEpoch, refreshState]);

  // Single global audio event subscription with strict cleanup & duplicate provider guard
  useEffect(() => {
    if (activeProviderCount > 0) {
      console.warn(
        '[OmniPlaylist] PlayerProvider duplicado detectado; ignorando segunda inscrição de áudio para manter instância única.',
      );
      return;
    }

    activeProviderCount += 1;
    isPrimaryRef.current = true;

    const handleMediaFailure = async (code: number | null, message: string) => {
      const sess = activeSessionRef.current;
      if (!sess || !sess.active || recoveryInFlightRef.current) {
        setIsPlaying(false);
        setIsLoading(false);
        setPlaybackState('error');
        setError(message);
        return;
      }

      recoveryInFlightRef.current = true;
      setIsLoading(true);
      const src = selectedSourceRef.current;
      const cap = capabilitiesRef.current.find((c) => c.provider_id === (src?.provider_id || sess.provider_id));
      let category: PlaybackErrorCategory = 'source_unavailable';
      if (code === 2) category = 'connection_interrupted';
      else if (code === 3 || code === 4) {
        category = cap?.url_expires ? 'expired_url' : 'incompatible_format';
      }

      const opSeq = opSeqRef.current;
      try {
        const rec = await playbackClient.transitionSession(sess.session_id, {
          action: 'report_failure',
          error_category: category,
          error_message: message,
        });
        if (rec.stale || opSeq !== opSeqRef.current) return;
        if (rec.session) setActiveSession(rec.session);

        if (rec.recovered && rec.action === 'switch_source' && rec.stream_url) {
          setError(`Fonte anterior falhou; alternando para ${rec.provider_id || 'fonte alternativa'}.`);
          void syncResolutionForTrack(sess.track_id, rec.source_id, preferenceRef.current);
          djAudioEngine.loadGlobalUrl(rec.stream_url);
          await djAudioEngine.playGlobal();
          setIsPlaying(true);
          setIsLoading(false);
          setPlaybackState('playing');
          return;
        }

        if (rec.recovered && rec.action === 'retry_same') {
          const retryUrl = playbackClient.buildStreamUrl(sess.track_id, rec.source_id || sess.source_id);
          const delayMs = Math.min(2500, Math.max(50, Math.round((rec.delay_seconds || 0.2) * 1000)));
          clearScheduledRetry();
          retryTimerRef.current = window.setTimeout(() => {
            if (opSeq !== opSeqRef.current) return;
            djAudioEngine.loadGlobalUrl(retryUrl);
            void djAudioEngine
              .playGlobal()
              .then(() => {
                if (opSeq !== opSeqRef.current) return;
                setIsPlaying(true);
                setIsLoading(false);
                setPlaybackState('playing');
              })
              .catch(() => {
                setIsPlaying(false);
                setIsLoading(false);
                setPlaybackState('error');
                setError(message);
              });
          }, delayMs);
          return;
        }

        djAudioEngine.stopGlobal();
        setIsPlaying(false);
        setIsLoading(false);
        setPlaybackState('error');
        setError(rec.reason || message);
      } catch (err) {
        djAudioEngine.stopGlobal();
        setIsPlaying(false);
        setIsLoading(false);
        setPlaybackState('error');
        handleApiError(err, message);
      } finally {
        recoveryInFlightRef.current = false;
      }
    };

    const unsubscribe = djAudioEngine.subscribeGlobalEvents({
      onLoadedMetadata: (durSec) => {
        if (durSec > 0) setDuration(durSec);
        if (pendingSeekOnLoadRef.current !== null && pendingSeekOnLoadRef.current > 0) {
          const targetSec = pendingSeekOnLoadRef.current;
          pendingSeekOnLoadRef.current = null;
          if (selectedSourceRef.current?.range_support !== 'unsupported') {
            djAudioEngine.seekGlobal(targetSec);
          }
        }
      },
      onDurationChange: (durSec) => {
        if (durSec > 0) setDuration(durSec);
      },
      onTimeUpdate: (timeSec, durSec) => {
        setCurrentTime(timeSec);
        if (durSec > 0) setDuration(durSec);

        const dt = timeSec - lastAudioTimeRef.current;
        if (isPlayingRef.current && dt > 0 && dt <= 2.5) {
          playedAccumulatorRef.current += dt;
        }
        lastAudioTimeRef.current = timeSec;

        const sess = activeSessionRef.current;
        const now = Date.now();
        if (
          sess &&
          sess.active &&
          isPlayingRef.current &&
          now - lastProgressSentAtRef.current >= PROGRESS_REPORT_INTERVAL_MS
        ) {
          lastProgressSentAtRef.current = now;
          const totalDur = durSec > 0 ? durSec : durationRef.current;
          const ratio = totalDur > 0 ? Math.max(0, Math.min(1, timeSec / totalDur)) : undefined;
          void playbackClient
            .transitionSession(sess.session_id, {
              action: 'progress',
              played_seconds: playedAccumulatorRef.current,
              duration_seconds: totalDur > 0 ? totalDur : undefined,
              progress_ratio: ratio,
              completed: false,
            })
            .catch(() => {});
        }
      },
      onPlaying: () => {
        setIsPlaying(true);
        setIsLoading(false);
        setPlaybackState('playing');
      },
      onPause: () => {
        setIsPlaying(false);
        setPlaybackState((prev) => (prev === 'idle' || prev === 'error' ? prev : 'paused'));
      },
      onWaiting: () => {
        setIsLoading(true);
        setPlaybackState((prev) => (prev === 'error' ? prev : 'buffering'));
      },
      onCanPlay: () => {
        setIsLoading(false);
      },
      onStalled: () => {
        setIsLoading(true);
      },
      onEnded: () => {
        setIsPlaying(false);
        setIsLoading(false);
        const sess = activeSessionRef.current;
        if (!sess || !sess.active || endHandledSessionRef.current === sess.session_id) return;
        endHandledSessionRef.current = sess.session_id;
        const totalDur = durationRef.current;
        const playedSec = Math.max(playedAccumulatorRef.current, currentTimeRef.current, totalDur);
        void playbackClient
          .transitionSession(sess.session_id, {
            action: 'progress',
            played_seconds: playedSec,
            duration_seconds: totalDur > 0 ? totalDur : undefined,
            progress_ratio: 1.0,
            completed: true,
          })
          .catch(() => {})
          .finally(() => {
            void nextTrack(false);
          });
      },
      onError: (code, msg) => {
        void handleMediaFailure(code, msg);
      },
    });

    return () => {
      unsubscribe();
      clearScheduledRetry();
      inFlightAbortRef.current?.abort();
      if (isPrimaryRef.current) {
        activeProviderCount = Math.max(0, activeProviderCount - 1);
        isPrimaryRef.current = false;
      }
    };
  }, [clearScheduledRetry, handleApiError, nextTrack, syncResolutionForTrack]);

  const contextValue = useMemo<PlayerContextValue>(
    () => ({
      currentTrack,
      playbackState,
      isPlaying,
      isLoading,
      currentTime,
      duration,
      volume,
      muted,
      canSeek,
      isPreviewSource,
      restoredFromBackend,
      queue,
      previousTracks,
      upcomingTracks,
      repeatMode: queue.repeat_mode,
      shuffleEnabled: queue.shuffle_enabled,
      activeSession,
      selectedSource,
      selection,
      resolution,
      capabilities,
      diagnostics,
      preference,
      error,
      authRequired,
      queueOpen,
      expandedOpen,
      setQueueOpen,
      setExpandedOpen,
      playTrack,
      togglePlayPause,
      pause,
      resume,
      stop,
      seek,
      setVolume: (v: number) => setVolumeState(Math.max(0, Math.min(1, v))),
      toggleMute: () => setMutedState((m) => !m),
      setPreference: (p: QualityPreference) => setPreferenceState(p),
      switchSource,
      addToQueue,
      playNextInQueue,
      playNowInQueue,
      loadPlaylistToQueue,
      removeFromQueue,
      reorderQueue,
      nextTrack,
      previousTrack,
      toggleShuffle,
      cycleRepeatMode,
      clearQueue,
      refreshCapabilities,
      refreshDiagnostics,
      refreshState,
      clearError: () => {
        setError(null);
        setAuthRequired(false);
      },
    }),
    [
      currentTrack,
      playbackState,
      isPlaying,
      isLoading,
      currentTime,
      duration,
      volume,
      muted,
      canSeek,
      isPreviewSource,
      restoredFromBackend,
      queue,
      previousTracks,
      upcomingTracks,
      activeSession,
      selectedSource,
      selection,
      resolution,
      capabilities,
      diagnostics,
      preference,
      error,
      authRequired,
      queueOpen,
      expandedOpen,
      playTrack,
      togglePlayPause,
      pause,
      resume,
      stop,
      seek,
      switchSource,
      addToQueue,
      playNextInQueue,
      playNowInQueue,
      loadPlaylistToQueue,
      removeFromQueue,
      reorderQueue,
      nextTrack,
      previousTrack,
      toggleShuffle,
      cycleRepeatMode,
      clearQueue,
      refreshCapabilities,
      refreshDiagnostics,
      refreshState,
    ],
  );

  return <PlayerContext.Provider value={contextValue}>{children}</PlayerContext.Provider>;
};
