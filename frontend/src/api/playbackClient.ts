import type {
  PlaybackCapabilitiesResponse,
  PlaybackDiagnosticsSnapshot,
  PlaybackSession,
  PlaybackStateSnapshot,
  PlaybackStopResponse,
  PlayResponse,
  PlayStartPayload,
  QualityPreference,
  QueueControlPayload,
  QueueItemsPayload,
  QueueNavigationResponse,
  QueuePlayNowResponse,
  QueueReorderPayload,
  QueueSnapshot,
  SessionTransitionPayload,
  SessionTransitionResponse,
  TrackPlaybackResolution,
} from '../types/playback';

function readCookie(name: string): string | null {
  if (typeof document === 'undefined') return null;
  const parts = document.cookie ? document.cookie.split('; ') : [];
  for (const part of parts) {
    const idx = part.indexOf('=');
    if (idx > 0 && part.slice(0, idx) === name) {
      return decodeURIComponent(part.slice(idx + 1));
    }
  }
  return null;
}

export class PlaybackApiError extends Error {
  public readonly status: number;
  public readonly detail: string;
  public readonly retryAfter: string | null;
  public readonly isAuthError: boolean;
  public readonly isNotFound: boolean;
  public readonly isConflict: boolean;

  constructor(status: number, detail: string, retryAfter: string | null = null) {
    super(detail ? `HTTP ${status}: ${detail}` : `HTTP ${status}`);
    this.name = 'PlaybackApiError';
    this.status = status;
    this.detail = detail;
    this.retryAfter = retryAfter;
    this.isAuthError = status === 401 || status === 403;
    this.isNotFound = status === 404;
    this.isConflict = status === 409;
  }
}

async function parseErrorDetail(res: Response): Promise<string> {
  const raw = await res.text().catch(() => '');
  if (!raw) return res.statusText || 'Erro de comunicação';
  try {
    const parsed = JSON.parse(raw) as { detail?: unknown; message?: unknown };
    if (typeof parsed.detail === 'string' && parsed.detail.trim()) return parsed.detail;
    if (typeof parsed.message === 'string' && parsed.message.trim()) return parsed.message;
  } catch {
    // plain text body
  }
  return raw;
}

async function requestPlaybackJson<T>(url: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || 'GET').toUpperCase();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...((init?.headers as Record<string, string>) || {}),
  };

  if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
    const csrf = readCookie('omni_csrf_token');
    if (csrf && !headers['X-CSRF-Token']) {
      headers['X-CSRF-Token'] = csrf;
    }
  }

  const res = await fetch(url, {
    credentials: 'same-origin',
    ...init,
    headers,
  });

  if (!res.ok) {
    const detail = await parseErrorDetail(res);
    const retryAfter = res.headers?.get('Retry-After') || null;
    throw new PlaybackApiError(res.status, detail, retryAfter);
  }

  return res.json() as Promise<T>;
}

export const playbackClient = {
  getCapabilities: (signal?: AbortSignal) =>
    requestPlaybackJson<PlaybackCapabilitiesResponse>('/api/playback/capabilities', { signal }),

  resolveTrack: (
    trackId: number,
    preference: QualityPreference = 'lossless_first',
    signal?: AbortSignal,
  ) =>
    requestPlaybackJson<TrackPlaybackResolution>(
      `/api/playback/resolve/${trackId}?preference=${encodeURIComponent(preference)}`,
      { signal },
    ),

  getState: (signal?: AbortSignal) =>
    requestPlaybackJson<PlaybackStateSnapshot>('/api/playback/state', {
      cache: 'no-store',
      signal,
    }),

  getSession: (sessionId: string, signal?: AbortSignal) =>
    requestPlaybackJson<{ session: PlaybackSession }>(
      `/api/playback/sessions/${encodeURIComponent(sessionId)}`,
      { cache: 'no-store', signal },
    ),

  play: (payload: PlayStartPayload, signal?: AbortSignal) =>
    requestPlaybackJson<PlayResponse>('/api/playback/play', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal,
    }),

  transitionSession: (
    sessionId: string,
    payload: SessionTransitionPayload,
    signal?: AbortSignal,
  ) =>
    requestPlaybackJson<SessionTransitionResponse>(
      `/api/playback/sessions/${encodeURIComponent(sessionId)}/transition`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
        signal,
      },
    ),

  stop: (sessionId?: string | null, signal?: AbortSignal) =>
    requestPlaybackJson<PlaybackStopResponse>('/api/playback/stop', {
      method: 'POST',
      body: JSON.stringify(sessionId ? { session_id: sessionId } : {}),
      signal,
    }),

  getQueue: (signal?: AbortSignal) =>
    requestPlaybackJson<QueueSnapshot>('/api/playback/queue', {
      cache: 'no-store',
      signal,
    }),

  modifyQueueItems: <T = QueueSnapshot | QueuePlayNowResponse>(
    payload: QueueItemsPayload,
    signal?: AbortSignal,
  ) =>
    requestPlaybackJson<T>('/api/playback/queue/items', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal,
    }),

  removeQueueItem: (itemId: string, signal?: AbortSignal) =>
    requestPlaybackJson<QueueSnapshot>(
      `/api/playback/queue/items/${encodeURIComponent(itemId)}`,
      {
        method: 'DELETE',
        signal,
      },
    ),

  reorderQueue: (payload: QueueReorderPayload, signal?: AbortSignal) =>
    requestPlaybackJson<QueueSnapshot>('/api/playback/queue/reorder', {
      method: 'PUT',
      body: JSON.stringify(payload),
      signal,
    }),

  controlQueue: (payload: QueueControlPayload, signal?: AbortSignal) =>
    requestPlaybackJson<QueueNavigationResponse | QueueSnapshot>('/api/playback/queue/control', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal,
    }),

  getDiagnostics: (signal?: AbortSignal) =>
    requestPlaybackJson<PlaybackDiagnosticsSnapshot>('/api/playback/diagnostics', {
      cache: 'no-store',
      signal,
    }),

  buildStreamUrl: (trackId: number, sourceId?: string | null) => {
    const clean = (sourceId || '').trim();
    if (!clean || clean === 'local') {
      return `/api/audio/stream/${trackId}`;
    }
    return `/api/audio/stream/${trackId}?source_id=${encodeURIComponent(clean)}`;
  },
};

