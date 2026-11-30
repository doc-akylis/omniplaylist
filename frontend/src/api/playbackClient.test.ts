import { afterEach, describe, expect, it, vi } from 'vitest';
import { PlaybackApiError, playbackClient } from './playbackClient';

describe('playbackClient', () => {
  afterEach(() => {
    document.cookie = 'omni_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
    vi.unstubAllGlobals();
  });

  it('sends CSRF token and same-origin credentials on mutating requests', async () => {
    document.cookie = 'omni_csrf_token=csrf_test_123; path=/';
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          accepted: true,
          deduplicated: false,
          superseded: false,
          state: 'playing',
          session: null,
          selection: null,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);

    await playbackClient.play({ track_id: 7, preference: 'lossless_first', auto_play: true });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const call = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(call[0]).toBe('/api/playback/play');
    expect(call[1].method).toBe('POST');
    expect(call[1].credentials).toBe('same-origin');
    const hdrs = call[1].headers as Record<string, string>;
    expect(hdrs['X-CSRF-Token']).toBe('csrf_test_123');
    expect(JSON.parse(String(call[1].body))).toEqual({
      track_id: 7,
      preference: 'lossless_first',
      auto_play: true,
    });
  });

  it('hits real playback endpoints and maps HTTP errors into PlaybackApiError', async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/playback/capabilities')) {
        return new Response(JSON.stringify({ total: 1, providers: [] }), { status: 200 });
      }
      if (url.startsWith('/api/playback/resolve/15')) {
        return new Response(
          JSON.stringify({ detail: 'Sessão administrativa exigida.' }),
          { status: 401 },
        );
      }
      if (url === '/api/playback/queue/reorder' && init?.method === 'PUT') {
        return new Response(
          JSON.stringify({
            items: [],
            current_index: null,
            current_item: null,
            shuffle_enabled: false,
            repeat_mode: 'off',
            duplicate_policy: 'allow',
            total_items: 0,
          }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const caps = await playbackClient.getCapabilities();
    expect(caps.total).toBe(1);

    await playbackClient.reorderQueue({ from_index: 1, to_index: 0 });
    await expect(playbackClient.resolveTrack(15, 'low_latency')).rejects.toSatisfy((err: unknown) => {
      return (
        err instanceof PlaybackApiError &&
        err.status === 401 &&
        err.isAuthError &&
        err.detail === 'Sessão administrativa exigida.'
      );
    });

    expect(playbackClient.buildStreamUrl(12)).toBe('/api/audio/stream/12');
    expect(playbackClient.buildStreamUrl(12, 'local')).toBe('/api/audio/stream/12');
    expect(playbackClient.buildStreamUrl(12, 'prov:ia 1')).toBe(
      '/api/audio/stream/12?source_id=prov%3Aia%201',
    );
  });
});

