import { createContext, useContext } from 'react';
import type { UnifiedTrack } from '../types/music';
import type {
  DuplicatePolicy,
  EnrichedQueueItem,
  PlaybackDiagnosticsSnapshot,
  PlaybackProviderCapability,
  PlaybackSession,
  PlaybackState,
  QualityPreference,
  QueueSnapshot,
  RepeatMode,
  ResolvedPlaybackSource,
  SourceSelectionDecision,
  TrackPlaybackResolution,
} from '../types/playback';

export interface PlayTrackOptions {
  sourceId?: string | null;
  preference?: QualityPreference;
  idempotencyKey?: string | null;
  trackHint?: UnifiedTrack | null;
}

export interface PlayerContextValue {
  currentTrack: UnifiedTrack | null;
  playbackState: PlaybackState;
  isPlaying: boolean;
  isLoading: boolean;
  currentTime: number;
  duration: number;
  volume: number;
  muted: boolean;
  canSeek: boolean;
  isPreviewSource: boolean;
  restoredFromBackend: boolean;

  queue: QueueSnapshot;
  previousTracks: EnrichedQueueItem[];
  upcomingTracks: EnrichedQueueItem[];
  repeatMode: RepeatMode;
  shuffleEnabled: boolean;

  activeSession: PlaybackSession | null;
  selectedSource: ResolvedPlaybackSource | null;
  selection: SourceSelectionDecision | null;
  resolution: TrackPlaybackResolution | null;
  capabilities: PlaybackProviderCapability[];
  diagnostics: PlaybackDiagnosticsSnapshot | null;

  preference: QualityPreference;
  error: string | null;
  authRequired: boolean;

  queueOpen: boolean;
  expandedOpen: boolean;
  setQueueOpen: (open: boolean) => void;
  setExpandedOpen: (open: boolean) => void;

  playTrack: (trackId: number, options?: PlayTrackOptions) => Promise<boolean>;
  togglePlayPause: () => Promise<void>;
  pause: () => Promise<void>;
  resume: () => Promise<void>;
  stop: () => Promise<void>;
  seek: (timeSec: number) => void;
  setVolume: (volume: number) => void;
  toggleMute: () => void;
  setPreference: (preference: QualityPreference) => void;
  switchSource: (sourceId: string) => Promise<boolean>;

  addToQueue: (trackIds: number[], duplicatePolicy?: DuplicatePolicy) => Promise<void>;
  playNextInQueue: (trackId: number) => Promise<void>;
  playNowInQueue: (trackId: number) => Promise<boolean>;
  loadPlaylistToQueue: (playlistId: number, replace?: boolean, autoPlayFirst?: boolean) => Promise<void>;
  removeFromQueue: (itemId: string) => Promise<void>;
  reorderQueue: (fromIndex: number, toIndex: number) => Promise<void>;
  nextTrack: (forceAdvance?: boolean) => Promise<void>;
  previousTrack: (forceRetreat?: boolean) => Promise<void>;
  toggleShuffle: () => Promise<void>;
  cycleRepeatMode: () => Promise<void>;
  clearQueue: () => Promise<void>;

  refreshCapabilities: () => Promise<void>;
  refreshDiagnostics: () => Promise<void>;
  refreshState: () => Promise<void>;
  clearError: () => void;
}

export const EMPTY_QUEUE_SNAPSHOT: QueueSnapshot = {
  items: [],
  current_index: null,
  current_item: null,
  shuffle_enabled: false,
  repeat_mode: 'off',
  duplicate_policy: 'allow',
  source_playlist_id: null,
  total_items: 0,
};

export const PlayerContext = createContext<PlayerContextValue | null>(null);

export function usePlayer(): PlayerContextValue {
  const ctx = useContext(PlayerContext);
  if (!ctx) {
    throw new Error('usePlayer deve ser utilizado dentro de um PlayerProvider.');
  }
  return ctx;
}

export function useOptionalPlayer(): PlayerContextValue | null {
  return useContext(PlayerContext);
}

