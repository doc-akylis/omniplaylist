import { act, cleanup, render, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { djAudioEngine } from '../audio/djAudioEngine';
import type { UnifiedTrack } from '../types/music';
import type {
  PlaybackCapabilitiesResponse,
  PlaybackStateSnapshot,
  TrackPlaybackResolution,
} from '../types/playback';
import { PlayerProvider } from './PlayerContext';
import { usePlayer, type PlayerContextValue } from './playerContextValue';

class FakeAudioEl {
  private listeners = new Map<string, Set<EventListenerOrEventListenerObject>>();
  private _src = '';
  public crossOrigin: string | null = null;
  public preload = '';
  public paused = true;
  public ended = false;
  public readyState = 4;
  public currentTime = 0;
  public duration = 200;
  public volume = 1;
  public muted = false;
  public seekable = { length: 1, start: () => 0, end: () => 200 };
  public error: { code: number } | null = null;

  get src(): string {
    return this._src;
  }
  set src(val: string) {
    this._src = val;
  }
  getAttribute(name: string): string | null {
    return name === 'src' ? this._src || null : null;
  }
  removeAttribute(name: string): void {
    if (name === 'src') this._src = '';
  }
  load(): void {}
  async play(): Promise<void> {
    this.paused = false;
    this.ended = false;
    this.emit('playing');
  }
  pause(): void {
    this.paused = true;
    this.emit('pause');
  }
  addEventListener(type: string, cb: EventListenerOrEventListenerObject): void {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(cb);
  }
  removeEventListener(type: string, cb: EventListenerOrEventListenerObject): void {
    this.listeners.get(type)?.delete(cb);
  }
  emit(type: string): void {
    for (const listener of this.listeners.get(type) || []) {
      if (typeof listener === 'function') listener(new Event(type));
      else listener.handleEvent(new Event(type));
    }
  }
  listenerCount(): number {
    let n = 0;
    for (const s of this.listeners.values()) n += s.size;
    return n;
  }
}

const SAMPLE_TRACKS: UnifiedTrack[] = [
  {
    id: 1,
    title: 'Local Studio Master',
    artist: 'Studio Artist',
    album: 'Master Album',
    duration_ms: 200000,
    genres_raw: 'Electronic',
    local_path: '/music/local.flac',
    codec: 'flac',
  },
  {
    id: 2,
    title: 'Archive Stream',
    artist: 'Archive Band',
    album: 'Open Concert',
    duration_ms: 210000,
    genres_raw: 'Ambient',
    preview_url: null,
  },
];

const DEFAULT_CAPS: PlaybackCapabilitiesResponse = {
  total: 3,
  providers: [
    {
      provider_id: 'local_file',
      name: 'Arquivo Local Autorizado',
      source_kind: 'local_file',
      playback_tier: 'local_file',
      supports_catalog_search: false,
      supports_metadata: true,
      supports_preview: false,
      supports_full_stream: true,
      requires_auth: false,
      auth_configured: true,
      missing_credentials: [],
      license_or_region_restrictions: '',
      provides_playable_url: true,
      declared_supports_streaming: false,
      requires_backend_proxy: false,
      range_support: 'supported',
      allowed_stream_hosts: [],
      required_stream_headers: [],
      url_expires: false,
      verified_contract_note: 'Local',
    },
    {
      provider_id: 'audius',
      name: 'Audius',
      source_kind: 'stream',
      playback_tier: 'stream',
      supports_catalog_search: true,
      supports_metadata: true,
      supports_preview: false,
      supports_full_stream: true,
      requires_auth: false,
      auth_configured: true,
      missing_credentials: [],
      license_or_region_restrictions: '',
      provides_playable_url: true,
      declared_supports_streaming: true,
      requires_backend_proxy: true,
      range_support: 'unsupported',
      allowed_stream_hosts: ['audius.co'],
      required_stream_headers: [],
      url_expires: true,
      verified_contract_note: 'Audius',
    },
  ],
};

function makeEmptyState(overrides?: Partial<PlaybackStateSnapshot>): PlaybackStateSnapshot {
  return {
    actor: 'local_owner',
    state: 'idle',
    generation: 0,
    active_session: null,
    queue: {
      items: [],
      current_index: null,
      current_item: null,
      shuffle_enabled: false,
      repeat_mode: 'off',
      duplicate_policy: 'allow',
      source_playlist_id: null,
      total_items: 0,
    },
    recent_transitions: [],
    ...overrides,
  };
}

function makeResolution(trackId: number, rangeSupport: 'supported' | 'unsupported' = 'supported'): TrackPlaybackResolution {
  const t = SAMPLE_TRACKS.find((x) => x.id === trackId) || SAMPLE_TRACKS[0];
  return {
    track_id: trackId,
    title: t.title,
    artist: t.artist,
    album: t.album,
    duration_ms: t.duration_ms,
    playable: true,
    recommended_source_id: trackId === 1 ? 'local' : 'prov:audius:1',
    recommended_stream_url: trackId === 1 ? '/api/audio/stream/1' : '/api/audio/stream/2?source_id=prov:audius:1',
    recommended_source_type: trackId === 1 ? 'local_file' : 'authorized_stream',
    playback_metadata: {},
    sources: [
      {
        source_id: trackId === 1 ? 'local' : 'prov:audius:1',
        provider_id: trackId === 1 ? 'local_file' : 'audius',
        provider_name: trackId === 1 ? 'Arquivo Local' : 'Audius',
        source_type: trackId === 1 ? 'local_file' : 'authorized_stream',
        playable: true,
        is_preview: false,
        requires_proxy: trackId !== 1,
        range_support: rangeSupport,
        stream_url: trackId === 1 ? '/api/audio/stream/1' : '/api/audio/stream/2?source_id=prov:audius:1',
        quality_evidence_type: trackId === 1 ? 'MEASURED' : 'DECLARED',
        origin_classification: trackId === 1 ? 'LOCAL_FILE' : 'STREAM',
        suspected_transcode: false,
        is_derivative: false,
        playback_tier: trackId === 1 ? 'local_file' : 'stream',
      },
    ],
  };
}

describe('PlayerContext & PlayerProvider', () => {
  let audios: FakeAudioEl[] = [];

  beforeEach(() => {
    audios = [];
    window.localStorage.clear();
    vi.stubGlobal(
      'Audio',
      class {
        constructor() {
          const el = new FakeAudioEl();
          audios.push(el);
          return el as unknown as HTMLAudioElement;
        }
      },
    );
  });

  afterEach(() => {
    cleanup();
    djAudioEngine.disposeGlobalChannel();
    vi.unstubAllGlobals();
  });

  it('hydrates active session cleanly paused from backend on reload without localStorage authority', async () => {
    const state = makeEmptyState({
      state: 'playing',
      active_session: {
        session_id: 'sess-restored',
        actor: 'local_owner',
        track_id: 1,
        source_id: 'local',
        provider_id: 'local_file',
        request_origin: 'api',
        started_at: '2026-11-29T00:00:00Z',
        last_activity_at: '2026-11-29T00:01:00Z',
        state: 'playing',
        generation: 1,
        position_seconds: 55,
        duration_seconds: 200,
        recovery_attempts: 0,
        failed_source_ids: [],
        errors: [],
        history_recorded: false,
        active: true,
      },
      queue: {
        items: [
          { item_id: 'i1', track_id: 1, added_at: '2026-11-29T00:00:00Z', priority: false, origin: 'manual' },
          { item_id: 'i2', track_id: 2, added_at: '2026-11-29T00:00:00Z', priority: false, origin: 'manual' },
        ],
        current_index: 0,
        current_item: { item_id: 'i1', track_id: 1, added_at: '2026-11-29T00:00:00Z', priority: false, origin: 'manual' },
        shuffle_enabled: false,
        repeat_mode: 'all',
        duplicate_policy: 'allow',
        total_items: 2,
      },
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url === '/api/playback/capabilities') return new Response(JSON.stringify(DEFAULT_CAPS));
        if (url === '/api/playback/state') return new Response(JSON.stringify(state));
        if (url.startsWith('/api/playback/resolve/1')) return new Response(JSON.stringify(makeResolution(1)));
        return new Response('{}');
      }),
    );

    const captureRef = { current: null as PlayerContextValue | null };
    const Reader: React.FC = () => {
      captureRef.current = usePlayer();
      return null;
    };

    render(
      <PlayerProvider tracks={SAMPLE_TRACKS}>
        <Reader />
      </PlayerProvider>,
    );

    await waitFor(() => expect(captureRef.current?.restoredFromBackend).toBe(true));
    expect(captureRef.current?.isPlaying).toBe(false);
    expect(captureRef.current?.playbackState).toBe('paused');
    expect(captureRef.current?.currentTime).toBe(55);
    expect(captureRef.current?.upcomingTracks).toHaveLength(1);
    expect(captureRef.current?.upcomingTracks[0].track?.title).toBe('Archive Stream');
    expect(window.localStorage.getItem('omniplaylist_player_ui_prefs_v1')).not.toContain('sess-restored');
  });

  it('recovers from expired/failed media source via backend fallback and blocks seek on unsupported range', async () => {
    const transitions: Array<Record<string, unknown>> = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/playback/capabilities') return new Response(JSON.stringify(DEFAULT_CAPS));
        if (url === '/api/playback/state') return new Response(JSON.stringify(makeEmptyState()));
        if (url === '/api/playback/queue') return new Response(JSON.stringify(makeEmptyState().queue));
        if (url.startsWith('/api/playback/resolve/2')) {
          return new Response(JSON.stringify(makeResolution(2, 'unsupported')));
        }
        if (url === '/api/playback/play') {
          return new Response(
            JSON.stringify({
              accepted: true,
              deduplicated: false,
              superseded: false,
              state: 'playing',
              session: {
                session_id: 'sess-remote',
                actor: 'local_owner',
                track_id: 2,
                source_id: 'prov:audius:1',
                provider_id: 'audius',
                request_origin: 'api',
                started_at: '2026-11-29T00:00:00Z',
                last_activity_at: '2026-11-29T00:00:00Z',
                state: 'playing',
                generation: 1,
                position_seconds: 0,
                recovery_attempts: 0,
                failed_source_ids: [],
                errors: [],
                history_recorded: false,
                active: true,
              },
              selection: {
                track_id: 2,
                preference: 'lossless_first',
                selected_source_id: 'prov:audius:1',
                selected_provider_id: 'audius',
                selected_source_type: 'authorized_stream',
                selected_stream_url: '/api/audio/stream/2?source_id=prov:audius:1',
                fallback_source_ids: ['prov:wm:1'],
                candidates_ranked: [],
                diagnostics: [],
              },
            }),
          );
        }
        if (url === '/api/playback/sessions/sess-remote/transition') {
          const body = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>;
          transitions.push(body);
          if (body.action === 'report_failure') {
            return new Response(
              JSON.stringify({
                stale: false,
                recovered: true,
                action: 'switch_source',
                source_id: 'prov:wm:1',
                provider_id: 'wikimedia_commons',
                stream_url: '/api/audio/stream/2?source_id=prov:wm:1',
                state: 'playing',
                session: {
                  session_id: 'sess-remote',
                  actor: 'local_owner',
                  track_id: 2,
                  source_id: 'prov:wm:1',
                  provider_id: 'wikimedia_commons',
                  request_origin: 'api',
                  started_at: '2026-11-29T00:00:00Z',
                  last_activity_at: '2026-11-29T00:00:01Z',
                  state: 'playing',
                  generation: 1,
                  position_seconds: 0,
                  recovery_attempts: 1,
                  failed_source_ids: ['prov:audius:1'],
                  errors: [],
                  history_recorded: false,
                  active: true,
                },
              }),
            );
          }
          return new Response(JSON.stringify({ stale: false, recorded: true }));
        }
        if (url === '/api/playback/queue/control') {
          return new Response(
            JSON.stringify({
              has_track: false,
              queue: makeEmptyState().queue,
            }),
          );
        }
        return new Response('{}');
      }),
    );

    const playerRef = { current: null as PlayerContextValue | null };
    const Reader: React.FC = () => {
      playerRef.current = usePlayer();
      return null;
    };

    const view = render(
      <PlayerProvider tracks={SAMPLE_TRACKS}>
        <Reader />
      </PlayerProvider>,
    );

    await waitFor(() => expect(playerRef.current).not.toBeNull());
    await act(async () => {
      const ok = await playerRef.current!.playTrack(2);
      expect(ok).toBe(true);
    });

    // Seek should be blocked cleanly because Audius declared range_support = 'unsupported'
    act(() => {
      playerRef.current!.seek(30);
    });
    expect(playerRef.current!.canSeek).toBe(false);
    expect(playerRef.current!.error).toContain('não suporta Range');

    // Simulate expired/decoding error on audio element -> backend triggers switch_source fallback
    const audioEl = audios[0];
    expect(audioEl).toBeDefined();
    await act(async () => {
      audioEl.error = { code: 4 };
      audioEl.emit('error');
    });

    await waitFor(() => expect(playerRef.current?.activeSession?.source_id).toBe('prov:wm:1'));
    expect(transitions[0]?.action).toBe('report_failure');
    expect(transitions[0]?.error_category).toBe('expired_url');
    expect(audioEl.src).toBe('/api/audio/stream/2?source_id=prov:wm:1');

    // Verify completed playback triggers history progress event with completed=true
    await act(async () => {
      audioEl.emit('ended');
    });
    expect(transitions.some((t) => t.action === 'progress' && t.completed === true)).toBe(true);

    // Unmount must remove every DOM listener on FakeAudioEl
    view.unmount();
    expect(audioEl.listenerCount()).toBe(0);
  });

  it('aborts superseded play requests and warns on duplicate PlayerProvider mount', async () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const fetchSignals: Array<AbortSignal | null | undefined> = [];

    vi.stubGlobal(
      'fetch',
      vi.fn((url: string, init?: RequestInit) => {
        if (url === '/api/playback/capabilities') return Promise.resolve(new Response(JSON.stringify(DEFAULT_CAPS)));
        if (url === '/api/playback/state') return Promise.resolve(new Response(JSON.stringify(makeEmptyState())));
        if (url === '/api/playback/queue') return Promise.resolve(new Response(JSON.stringify(makeEmptyState().queue)));
        if (url === '/api/playback/play') {
          fetchSignals.push(init?.signal);
          const body = JSON.parse(String(init?.body || '{}')) as { track_id: number };
          if (body.track_id === 1) {
            return new Promise<Response>((_resolve, reject) => {
              init?.signal?.addEventListener('abort', () => {
                reject(new DOMException('Aborted', 'AbortError'));
              });
            });
          }
          return Promise.resolve(
            new Response(
              JSON.stringify({
                accepted: true,
                deduplicated: false,
                superseded: false,
                state: 'playing',
                session: {
                  session_id: 'sess-2',
                  actor: 'local_owner',
                  track_id: 2,
                  source_id: 'local',
                  provider_id: 'local_file',
                  request_origin: 'api',
                  started_at: '2026-11-29T00:00:00Z',
                  last_activity_at: '2026-11-29T00:00:00Z',
                  state: 'playing',
                  generation: 2,
                  position_seconds: 0,
                  recovery_attempts: 0,
                  failed_source_ids: [],
                  errors: [],
                  history_recorded: false,
                  active: true,
                },
                selection: {
                  track_id: 2,
                  preference: 'lossless_first',
                  selected_source_id: 'local',
                  selected_provider_id: 'local_file',
                  selected_source_type: 'local_file',
                  selected_stream_url: '/api/audio/stream/2',
                  fallback_source_ids: [],
                  candidates_ranked: [],
                  diagnostics: [],
                },
              }),
            ),
          );
        }
        return Promise.resolve(new Response(JSON.stringify(makeResolution(2))));
      }),
    );

    const playerRef = { current: null as PlayerContextValue | null };
    const Reader: React.FC = () => {
      playerRef.current = usePlayer();
      return null;
    };

    render(
      <PlayerProvider tracks={SAMPLE_TRACKS}>
        <PlayerProvider tracks={SAMPLE_TRACKS}>
          <Reader />
        </PlayerProvider>
      </PlayerProvider>,
    );

    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('PlayerProvider duplicado'));
    await waitFor(() => expect(playerRef.current).not.toBeNull());

    await act(async () => {
      const p1 = playerRef.current!.playTrack(1);
      const p2 = playerRef.current!.playTrack(2);
      expect(await p1).toBe(false);
      expect(await p2).toBe(true);
    });

    expect(fetchSignals[0]?.aborted).toBe(true);
    expect(playerRef.current!.currentTrack?.id).toBe(2);
    expect(audios[0].listenerCount()).toBe(10);
  });
});
