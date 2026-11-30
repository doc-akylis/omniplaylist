import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React, { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { djAudioEngine } from '../../audio/djAudioEngine';
import { PlayerProvider } from '../../context/PlayerContext';
import { usePlayer } from '../../context/playerContextValue';
import type { UnifiedTrack } from '../../types/music';
import type { QueueSnapshot } from '../../types/playback';
import { GlobalPlayer } from './GlobalPlayer';

class MockPlayerAudio {
  private listeners = new Map<string, Set<EventListenerOrEventListenerObject>>();
  private _src = '';
  public crossOrigin: string | null = null;
  public preload = '';
  public paused = true;
  public ended = false;
  public readyState = 4;
  public currentTime = 0;
  public duration = 180;
  public volume = 1;
  public muted = false;
  public seekable = { length: 1, start: () => 0, end: () => 180 };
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
    for (const cb of this.listeners.get('playing') || []) {
      if (typeof cb === 'function') cb(new Event('playing'));
    }
  }
  pause(): void {
    this.paused = true;
    for (const cb of this.listeners.get('pause') || []) {
      if (typeof cb === 'function') cb(new Event('pause'));
    }
  }
  addEventListener(type: string, cb: EventListenerOrEventListenerObject): void {
    let s = this.listeners.get(type);
    if (!s) {
      s = new Set();
      this.listeners.set(type, s);
    }
    s.add(cb);
  }
  removeEventListener(type: string, cb: EventListenerOrEventListenerObject): void {
    this.listeners.get(type)?.delete(cb);
  }
}

const TRACKS: UnifiedTrack[] = [
  {
    id: 1,
    title: 'Solar Wind',
    artist: 'Orbital Synth',
    album: 'Spectrum',
    duration_ms: 180000,
    genres_raw: 'Synthwave',
    local_path: '/audio/solar.flac',
    bpm: 124,
    camelot_code: '8A',
  },
  {
    id: 2,
    title: 'Deep Horizon',
    artist: 'Crate Digger',
    album: 'Dubs',
    duration_ms: 210000,
    genres_raw: 'Dub',
  },
];

describe('GlobalPlayer integration & view navigation', () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.stubGlobal(
      'Audio',
      class {
        constructor() {
          return new MockPlayerAudio() as unknown as HTMLAudioElement;
        }
      },
    );
  });

  afterEach(() => {
    cleanup();
    djAudioEngine.disposeGlobalChannel();
    vi.unstubAllGlobals();
  });

  it('keeps playback uninterrupted across page navigation and drives queue + expanded panel actions', async () => {
    let queueState: QueueSnapshot = {
      items: [
        { item_id: 'q1', track_id: 1, added_at: '2026-11-29T00:00:00Z', priority: false, origin: 'manual' },
        { item_id: 'q2', track_id: 2, added_at: '2026-11-29T00:00:00Z', priority: false, origin: 'manual' },
      ],
      current_index: 0,
      current_item: { item_id: 'q1', track_id: 1, added_at: '2026-11-29T00:00:00Z', priority: false, origin: 'manual' },
      shuffle_enabled: false,
      repeat_mode: 'off',
      duplicate_policy: 'allow',
      total_items: 2,
    };

    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/playback/capabilities') return new Response(JSON.stringify({ total: 0, providers: [] }));
      if (url === '/api/playback/state') {
        return new Response(
          JSON.stringify({
            actor: 'local_owner',
            state: 'idle',
            generation: 0,
            active_session: null,
            queue: queueState,
            recent_transitions: [],
          }),
        );
      }
      if (url === '/api/playback/queue') return new Response(JSON.stringify(queueState));
      if (url.startsWith('/api/playback/resolve/1')) {
        return new Response(
          JSON.stringify({
            track_id: 1,
            title: 'Solar Wind',
            artist: 'Orbital Synth',
            playable: true,
            recommended_source_id: 'local',
            recommended_stream_url: '/api/audio/stream/1',
            recommended_source_type: 'local_file',
            playback_metadata: {},
            sources: [
              {
                source_id: 'local',
                provider_id: 'local_file',
                provider_name: 'Arquivo Local',
                source_type: 'local_file',
                playable: true,
                is_preview: false,
                requires_proxy: false,
                range_support: 'supported',
                stream_url: '/api/audio/stream/1',
                quality_evidence_type: 'MEASURED',
                origin_classification: 'LOCAL_FILE',
                suspected_transcode: false,
                is_derivative: false,
                playback_tier: 'local_file',
              },
              {
                source_id: 'meta:spotify',
                provider_id: 'spotify',
                provider_name: 'Spotify',
                source_type: 'metadata_only',
                playable: false,
                is_preview: false,
                requires_proxy: false,
                range_support: 'unsupported',
                quality_evidence_type: 'DECLARED',
                origin_classification: 'CATALOG',
                suspected_transcode: false,
                is_derivative: false,
                playback_tier: 'catalog',
                reason: 'Fonte apenas de catálogo.',
              },
            ],
          }),
        );
      }
      if (url === '/api/playback/play') {
        return new Response(
          JSON.stringify({
            accepted: true,
            deduplicated: false,
            superseded: false,
            state: 'playing',
            session: {
              session_id: 'sess-1',
              actor: 'local_owner',
              track_id: 1,
              source_id: 'local',
              provider_id: 'local_file',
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
              track_id: 1,
              preference: 'lossless_first',
              selected_source_id: 'local',
              selected_provider_id: 'local_file',
              selected_source_type: 'local_file',
              selected_stream_url: '/api/audio/stream/1',
              fallback_source_ids: [],
              candidates_ranked: [],
              diagnostics: [],
            },
          }),
        );
      }
      if (url === '/api/playback/queue/control') {
        const body = JSON.parse(String(init?.body || '{}')) as { action: string };
        if (body.action === 'clear') {
          queueState = { ...queueState, items: [], current_item: null, current_index: null, total_items: 0 };
        }
        return new Response(JSON.stringify(queueState));
      }
      if (url === '/api/playback/diagnostics') {
        return new Response(
          JSON.stringify({
            architecture_mode: 'single_process_in_memory',
            persistence_boundary: { transient_in_memory: [], persisted_sqlite: [] },
            actor_state: { actor: 'local_owner', state: 'playing', generation: 1, active_session: null, queue: queueState, recent_transitions: [] },
            runtime: {
              actors_count: 1,
              max_actors: 256,
              sessions: { active: 1 },
              cleanup_task_running: true,
              cleanup_runs: 1,
              last_cleanup_at: null,
              shutdown_count: 0,
              last_shutdown_at: null,
            },
            metrics: {},
            providers: {},
            recent_events: [],
          }),
        );
      }
      return new Response('{}');
    });
    vi.stubGlobal('fetch', fetchMock);

    const Harness: React.FC = () => {
      const [page, setPage] = useState<'library' | 'playlists'>('library');
      const { playTrack, isPlaying } = usePlayer();
      return (
        <div>
          <span data-testid="active-page">{page}</span>
          <span data-testid="playing-flag">{isPlaying ? 'YES' : 'NO'}</span>
          <button type="button" onClick={() => void playTrack(1)}>
            Iniciar Faixa 1
          </button>
          <button type="button" onClick={() => setPage('playlists')}>
            Ir Playlists
          </button>
        </div>
      );
    };

    render(
      <PlayerProvider tracks={TRACKS}>
        <Harness />
        <GlobalPlayer />
      </PlayerProvider>,
    );

    fireEvent.click(screen.getByText('Iniciar Faixa 1'));
    await waitFor(() => expect(screen.getByTestId('playing-flag').textContent).toBe('YES'));
    expect(screen.getByText('Solar Wind')).toBeTruthy();

    // Switch active view -> playback remains active
    fireEvent.click(screen.getByText('Ir Playlists'));
    expect(screen.getByTestId('active-page').textContent).toBe('playlists');
    expect(screen.getByTestId('playing-flag').textContent).toBe('YES');
    expect(screen.getByText('LOCAL HI-FI')).toBeTruthy();

    // Open expanded player & verify resolved catalog vs local sources
    fireEvent.click(screen.getByLabelText('Expandir player global'));
    await waitFor(() => expect(screen.getByText('Fontes Resolvidas pelo Backend (2)')).toBeTruthy());
    expect(screen.getByText('Não reproduzível')).toBeTruthy();
    fireEvent.click(screen.getByLabelText('Fechar player expandido'));

    // Open queue panel & clear queue via backend
    fireEvent.click(screen.getByLabelText('Abrir fila de reprodução'));
    expect(screen.getByText('Deep Horizon')).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getByLabelText('Limpar fila'));
    });
    await waitFor(() => expect(screen.getByText(/A fila do backend está vazia/)).toBeTruthy());
  });
});

