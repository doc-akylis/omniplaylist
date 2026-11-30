import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../api/client';
import { djAudioEngine } from '../audio/djAudioEngine';
import { PlayerContext, type PlayerContextValue } from '../context/playerContextValue';
import type { DeckState, UnifiedTrack } from '../types/music';
import { buildHotCuesFromSections } from '../utils/camelot';
import { SpectrumInspectorView } from './SpectrumInspectorView';

const TRACK_1: UnifiedTrack = {
  id: 1,
  title: 'Midnight Drive',
  artist: 'Synth Lab',
  album: 'Nocturne',
  duration_ms: 210000,
  genres_raw: 'Electronic',
  local_path: '/music/midnight.flac',
  codec: 'flac',
  bitrate_kbps: 1050,
  sample_rate_hz: 44100,
  bit_depth: 16,
  bpm: 124,
  camelot_code: '8A',
};

const TRACK_2: UnifiedTrack = {
  id: 2,
  title: 'Solar Flare',
  artist: 'Orbit',
  album: 'Horizon',
  duration_ms: 195000,
  genres_raw: 'House',
  local_path: '/music/solar.flac',
  codec: 'flac',
  bpm: 126,
  camelot_code: '9A',
};

const makeDeck = (deck: 'A' | 'B'): DeckState => ({
  deck,
  track: null,
  audioUrl: null,
  isPlaying: false,
  currentTime: 0,
  duration: 0,
  pitchRate: 1,
  pitchRange: 0.08,
  keyLock: true,
  cuePoint: 0,
  eqLow: 0,
  eqMid: 0,
  eqHigh: 0,
  filter: 0,
  trimGain: 1,
  hotCues: buildHotCuesFromSections(null, null),
  waveform: null,
  rmsL: 0,
  rmsR: 0,
  peakL: 0,
  peakR: 0,
});

function makePlayerMock(overrides: Partial<PlayerContextValue> = {}): PlayerContextValue {
  return {
    currentTrack: null,
    playbackState: 'idle',
    isPlaying: false,
    isLoading: false,
    currentTime: 0,
    duration: 0,
    volume: 0.8,
    muted: false,
    canSeek: true,
    isPreviewSource: false,
    restoredFromBackend: false,
    queue: {
      items: [],
      current_index: -1,
      current_item: null,
      repeat_mode: 'off',
      shuffle_enabled: false,
      duplicate_policy: 'allow',
      total_items: 0,
    },
    previousTracks: [],
    upcomingTracks: [],
    repeatMode: 'off',
    shuffleEnabled: false,
    activeSession: null,
    selectedSource: null,
    selection: null,
    resolution: null,
    capabilities: [],
    diagnostics: null,
    preference: 'lossless_first',
    error: null,
    authRequired: false,
    queueOpen: false,
    expandedOpen: false,
    setQueueOpen: vi.fn(),
    setExpandedOpen: vi.fn(),
    playTrack: vi.fn(async () => true),
    togglePlayPause: vi.fn(async () => {}),
    pause: vi.fn(async () => {}),
    resume: vi.fn(async () => {}),
    stop: vi.fn(async () => {}),
    seek: vi.fn(),
    setVolume: vi.fn(),
    toggleMute: vi.fn(),
    setPreference: vi.fn(),
    switchSource: vi.fn(async () => true),
    addToQueue: vi.fn(async () => {}),
    playNextInQueue: vi.fn(async () => {}),
    playNowInQueue: vi.fn(async () => true),
    loadPlaylistToQueue: vi.fn(async () => {}),
    removeFromQueue: vi.fn(async () => {}),
    reorderQueue: vi.fn(async () => {}),
    nextTrack: vi.fn(async () => {}),
    previousTrack: vi.fn(async () => {}),
    toggleShuffle: vi.fn(async () => {}),
    cycleRepeatMode: vi.fn(async () => {}),
    clearQueue: vi.fn(async () => {}),
    refreshState: vi.fn(async () => {}),
    refreshCapabilities: vi.fn(async () => {}),
    refreshDiagnostics: vi.fn(async () => {}),
    clearError: vi.fn(),
    ...overrides,
  };
}

describe('SpectrumInspectorView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    vi.spyOn(apiClient, 'getTrackQuality').mockRejectedValue(new Error('not analyzed'));
    vi.spyOn(djAudioEngine, 'getMasterSpectrumData').mockReturnValue(null);
    vi.spyOn(djAudioEngine, 'getMasterTimeDomainData').mockReturnValue(null);
    vi.spyOn(djAudioEngine, 'getActiveAudioSourceInfo').mockReturnValue({
      kind: 'none',
      label: 'Sem sinal ativo',
      globalPlaying: false,
      deckAPlaying: false,
      deckBPlaying: false,
      previewPlaying: false,
      previewUrl: null,
    });
  });

  it('allows contextual playback of the selected track and displays mismatch alert when another track is live', async () => {
    const player = makePlayerMock({
      currentTrack: TRACK_1,
      isPlaying: true,
      playbackState: 'playing',
      currentTime: 45,
      duration: 210,
    });

    vi.spyOn(djAudioEngine, 'getActiveAudioSourceInfo').mockReturnValue({
      kind: 'global',
      label: 'Player Global',
      globalPlaying: true,
      deckAPlaying: false,
      deckBPlaying: false,
      previewPlaying: false,
      previewUrl: null,
    });

    render(
      <PlayerContext.Provider value={player}>
        <SpectrumInspectorView
          tracks={[TRACK_1, TRACK_2]}
          deckA={makeDeck('A')}
          deckB={makeDeck('B')}
          initialTrackId={2}
          onRefreshTracks={vi.fn()}
        />
      </PlayerContext.Provider>,
    );

    // Mismatch alert shown because TRACK_1 is playing globally while TRACK_2 is inspected
    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('Midnight Drive');
    expect(alert.textContent).toContain('Solar Flare');

    // Clicking contextual play starts TRACK_2 via global PlayerContext
    fireEvent.click(screen.getByLabelText('Reproduzir faixa selecionada'));
    expect(player.playTrack).toHaveBeenCalledWith(2, { trackHint: TRACK_2 });

    // Switching FFT windowing mode updates DSP badge
    const windowSelect = screen.getByLabelText('Janela espectral FFT');
    fireEvent.change(windowSelect, { target: { value: 'hann' } });
    expect(screen.getByText('DSP FFT 4096 • hann')).toBeTruthy();

    // Switching to Waterfall shows Limpar Waterfall action
    fireEvent.click(screen.getByText('Waterfall'));
    expect(screen.getByText('Limpar Waterfall')).toBeTruthy();

    // Clicking "Inspecionar ativa" aligns selected track with live global track and clears mismatch
    fireEvent.click(screen.getByText('Inspecionar ativa'));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });
});
