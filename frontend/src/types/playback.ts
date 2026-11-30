import type { UnifiedTrack } from './music';

export type PlaybackState =
  | 'idle'
  | 'resolving'
  | 'ready'
  | 'playing'
  | 'paused'
  | 'buffering'
  | 'stopping'
  | 'error';

export type PlaybackErrorCategory =
  | 'timeout'
  | 'http_403'
  | 'http_404'
  | 'http_429'
  | 'http_5xx'
  | 'source_unavailable'
  | 'invalid_credentials'
  | 'incompatible_format'
  | 'expired_url'
  | 'resolution_error'
  | 'connection_interrupted'
  | 'unknown';

export type QualityPreference = 'lossless_first' | 'low_latency' | 'preview_fallback_only';

export type RepeatMode = 'off' | 'one' | 'all';

export type DuplicatePolicy = 'allow' | 'deduplicate' | 'move_to_position';

export type PlaybackTier =
  | 'local_file'
  | 'catalog'
  | 'preview'
  | 'stream'
  | 'authenticated_stream'
  | 'unavailable';

export type PlaybackSourceKind =
  | 'local_file'
  | 'stream'
  | 'preview'
  | 'catalog'
  | 'unavailable';

export type RangeSupport = 'supported' | 'unsupported' | 'unknown';

export type ResolvedSourceType =
  | 'local_file'
  | 'authorized_stream'
  | 'authorized_preview'
  | 'metadata_only'
  | 'unavailable';

export interface PlaybackProviderCapability {
  provider_id: string;
  name: string;
  source_kind: PlaybackSourceKind;
  playback_tier: PlaybackTier;
  supports_catalog_search: boolean;
  supports_metadata: boolean;
  supports_preview: boolean;
  supports_full_stream: boolean;
  requires_auth: boolean;
  auth_configured: boolean;
  missing_credentials: string[];
  license_or_region_restrictions: string;
  provides_playable_url: boolean;
  declared_supports_streaming: boolean;
  requires_backend_proxy: boolean;
  range_support: RangeSupport;
  allowed_stream_hosts: string[];
  required_stream_headers: string[];
  url_expires: boolean;
  verified_contract_note: string;
}

export interface PlaybackCapabilitiesResponse {
  total: number;
  providers: PlaybackProviderCapability[];
}

export interface ResolvedPlaybackSource {
  source_id: string;
  provider_id: string;
  provider_name: string;
  source_type: ResolvedSourceType;
  playable: boolean;
  is_preview: boolean;
  requires_proxy: boolean;
  range_support: RangeSupport;
  stream_url?: string | null;
  codec?: string | null;
  bitrate_kbps?: number | null;
  sample_rate_hz?: number | null;
  bit_depth?: number | null;
  duration_ms?: number | null;
  license_info?: string | null;
  reason?: string | null;
  quality_evidence_type: string;
  origin_classification: string;
  suspected_transcode: boolean;
  is_derivative: boolean;
  playback_tier: PlaybackTier | string;
}

export interface SourceRankingBreakdown {
  source_id: string;
  provider_id: string;
  source_type: ResolvedSourceType;
  eligible: boolean;
  exclusion_reason?: string | null;
  score: number;
  reasons: string[];
  range_support: RangeSupport;
  is_preview: boolean;
  quality_evidence_type: string;
  origin_classification: string;
  latency_ms?: number | null;
  recent_failures: number;
}

export interface SourceSelectionDecision {
  track_id: number;
  preference: QualityPreference;
  selected_source_id?: string | null;
  selected_provider_id?: string | null;
  selected_source_type: ResolvedSourceType;
  selected_stream_url?: string | null;
  fallback_source_ids: string[];
  candidates_ranked: SourceRankingBreakdown[];
  diagnostics: string[];
  unavailable_reason?: string | null;
}

export interface TrackPlaybackResolution {
  track_id: number;
  title: string;
  artist: string;
  album?: string | null;
  duration_ms?: number | null;
  cover_url?: string | null;
  playable: boolean;
  recommended_source_id?: string | null;
  recommended_stream_url?: string | null;
  recommended_source_type: ResolvedSourceType;
  playback_metadata: Record<string, unknown>;
  sources: ResolvedPlaybackSource[];
  unavailable_reason?: string | null;
  selection?: SourceSelectionDecision | null;
}

export interface SessionErrorRecord {
  timestamp: string;
  category: PlaybackErrorCategory;
  provider_id?: string | null;
  source_id?: string | null;
  message: string;
  recoverable: boolean;
  attempt: number;
}

export interface PlaybackSession {
  session_id: string;
  actor: string;
  track_id: number;
  source_id?: string | null;
  provider_id?: string | null;
  request_origin: string;
  started_at: string;
  last_activity_at: string;
  ended_at?: string | null;
  state: PlaybackState;
  generation: number;
  position_seconds: number;
  duration_seconds?: number | null;
  recovery_attempts: number;
  failed_source_ids: string[];
  errors: SessionErrorRecord[];
  close_reason?: string | null;
  history_recorded: boolean;
  active: boolean;
  idempotency_key?: string | null;
}

export interface StateTransitionRecord {
  timestamp: string;
  from_state: PlaybackState;
  to_state: PlaybackState;
  session_id?: string | null;
  request_id?: string | null;
  reason: string;
  generation: number;
}

export interface QueueItem {
  item_id: string;
  track_id: number;
  added_at: string;
  priority: boolean;
  origin: string;
}

export interface EnrichedQueueItem extends QueueItem {
  track: UnifiedTrack | null;
}

export interface QueueSnapshot {
  items: QueueItem[];
  current_index: number | null;
  current_item: QueueItem | null;
  shuffle_enabled: boolean;
  repeat_mode: RepeatMode;
  duplicate_policy: DuplicatePolicy;
  source_playlist_id?: number | null;
  total_items: number;
}

export interface PlaybackStateSnapshot {
  actor: string;
  state: PlaybackState;
  generation: number;
  active_session: PlaybackSession | null;
  queue: QueueSnapshot;
  recent_transitions: StateTransitionRecord[];
}

export interface PlayStartPayload {
  track_id: number;
  source_id?: string | null;
  preference?: QualityPreference;
  auto_play?: boolean;
  idempotency_key?: string | null;
}

export interface PlayResponse {
  accepted: boolean;
  deduplicated: boolean;
  superseded: boolean;
  state: PlaybackState;
  session: PlaybackSession | null;
  selection: SourceSelectionDecision | null;
}

export interface SessionTransitionPayload {
  action: 'play' | 'pause' | 'resume' | 'buffering' | 'progress' | 'report_failure';
  played_seconds?: number;
  duration_seconds?: number;
  progress_ratio?: number;
  completed?: boolean;
  error_category?: PlaybackErrorCategory;
  status_code?: number;
  retry_after?: string;
  error_message?: string;
}

export interface SessionTransitionResponse {
  stale?: boolean;
  state?: PlaybackState;
  session?: PlaybackSession | null;
  recorded?: boolean;
  qualified?: boolean;
  deduplicated?: boolean;
  recovered?: boolean;
  action?: string;
  source_id?: string | null;
  provider_id?: string | null;
  stream_url?: string | null;
  delay_seconds?: number;
  category?: PlaybackErrorCategory;
  reason?: string;
}

export interface PlaybackStopResponse {
  stopped: boolean;
  stale: boolean;
  state: PlaybackState;
  session: PlaybackSession | null;
}

export interface QueueItemsPayload {
  action: 'add' | 'play_next' | 'insert_priority' | 'play_now' | 'load_playlist';
  track_ids?: number[];
  playlist_id?: number;
  duplicate_policy?: DuplicatePolicy;
  replace?: boolean;
}

export interface QueuePlayNowResponse {
  queue: QueueSnapshot;
  playback: PlayResponse;
}

export interface QueueReorderPayload {
  from_index?: number;
  to_index?: number;
  ordered_track_ids?: number[];
}

export interface QueueControlPayload {
  action: 'next' | 'previous' | 'shuffle' | 'repeat' | 'clear';
  enabled?: boolean;
  repeat_mode?: RepeatMode;
  force_advance?: boolean;
  seed?: number;
}

export interface QueueNavigationResponse {
  has_track: boolean;
  queue: QueueSnapshot;
  accepted?: boolean;
  deduplicated?: boolean;
  superseded?: boolean;
  state?: PlaybackState;
  session?: PlaybackSession | null;
  selection?: SourceSelectionDecision | null;
  stop?: PlaybackStopResponse;
}

export interface PlaybackDiagnosticsSnapshot {
  architecture_mode: string;
  persistence_boundary: {
    transient_in_memory: string[];
    persisted_sqlite: string[];
  };
  actor_state: PlaybackStateSnapshot;
  runtime: {
    actors_count: number;
    max_actors: number;
    sessions: Record<string, number>;
    cleanup_task_running: boolean;
    cleanup_runs: number;
    last_cleanup_at: string | null;
    shutdown_count: number;
    last_shutdown_at: string | null;
  };
  metrics: Record<string, unknown>;
  providers: Record<string, unknown>;
  recent_events: Array<Record<string, unknown>>;
}

