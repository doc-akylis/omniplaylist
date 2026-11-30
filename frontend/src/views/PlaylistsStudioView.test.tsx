import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../api/client';
import { PlayerContext, type PlayerContextValue } from '../context/playerContextValue';
import type { PlaylistDetailsResponse, PlaylistModel, UnifiedTrack } from '../types/music';
import { PlaylistsStudioView } from './PlaylistsStudioView';

const TRACK_A: UnifiedTrack = {
  id: 10,
  title: 'Opening Set',
  artist: 'Artist A',
  genres_raw: 'Deep House',
  bpm: 120,
  camelot_code: '8A',
};

const TRACK_B: UnifiedTrack = {
  id: 11,
  title: 'Peak Hour',
  artist: 'Artist B',
  genres_raw: 'Tech House',
  bpm: 124,
  camelot_code: '9A',
};

const PLAYLIST: PlaylistModel = {
  id: 5,
  name: 'Club Warmup',
  source_provider: 'local',
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

const DETAILS: PlaylistDetailsResponse = {
  playlist: PLAYLIST,
  has_original_order_snapshot: false,
  metrics: {
    total_tracks: 2,
    total_duration_ms: 420000,
    avg_bpm: 122,
    min_bpm: 120,
    max_bpm: 124,
    avg_energy: 0.72,
    camelot_distribution: { '8A': 1, '9A': 1 },
    avg_lufs: -9.5,
    avg_quality_score: 90,
    complete_count: 2,
    preview_count: 0,
    missing_count: 0,
    corrupted_count: 0,
    upgrades_available_count: 0,
    fake_upscale_count: 0,
    metrics_notes: [],
  },
  tracks: [
    { position: 0, track: TRACK_A, quality_statuses: ['COMPLETE'] },
    { position: 1, track: TRACK_B, quality_statuses: ['COMPLETE'] },
  ],
};

describe('PlaylistsStudioView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(apiClient, 'getPlaylists').mockResolvedValue([PLAYLIST]);
    vi.spyOn(apiClient, 'getPlaylistDetails').mockResolvedValue(DETAILS);
  });

  it('supports inline rename, arrow reorder, queue playback, M3U8 export, and modal delete confirmation', async () => {
    const loadPlaylistToQueue = vi.fn(async () => {});
    const playerStub = {
      loadPlaylistToQueue,
      playTrack: vi.fn(async () => true),
      addToQueue: vi.fn(async () => {}),
    } as unknown as PlayerContextValue;

    vi.spyOn(apiClient, 'updatePlaylist').mockResolvedValue({ ...PLAYLIST, name: 'Club Mainroom' });
    vi.spyOn(apiClient, 'reorderPlaylist').mockResolvedValue({ count: 2 });
    vi.spyOn(apiClient, 'exportPlaylistM3u').mockResolvedValue({
      exported_file: 'club_warmup.m3u8',
      format: 'm3u8',
      total_tracks: 2,
      exported_local_count: 2,
      missing_files: [],
    });
    vi.spyOn(apiClient, 'deletePlaylist').mockResolvedValue({ deleted: true });

    render(
      <PlayerContext.Provider value={playerStub}>
        <PlaylistsStudioView tracks={[TRACK_A, TRACK_B]} onOpenPlaylistInDj={vi.fn()} />
      </PlayerContext.Provider>,
    );

    await waitFor(() => expect(screen.getByText('Club Warmup')).toBeTruthy());

    // Inline rename
    fireEvent.click(screen.getByText('Renomear'));
    const renameInput = screen.getByLabelText('Novo nome da playlist');
    fireEvent.change(renameInput, { target: { value: 'Club Mainroom' } });
    fireEvent.click(screen.getByLabelText('Salvar nome'));
    await waitFor(() =>
      expect(apiClient.updatePlaylist).toHaveBeenCalledWith(5, { name: 'Club Mainroom' }),
    );

    // Play in global queue
    fireEvent.click(screen.getByText('Tocar na Fila'));
    expect(loadPlaylistToQueue).toHaveBeenCalledWith(5, true, true);

    // Arrow reorder moves second track up
    fireEvent.click(screen.getByLabelText('Mover Peak Hour para cima'));
    await waitFor(() => expect(apiClient.reorderPlaylist).toHaveBeenCalledWith(5, [11, 10]));

    // Export M3U8
    fireEvent.click(screen.getByText('M3U8'));
    await waitFor(() => expect(apiClient.exportPlaylistM3u).toHaveBeenCalledWith(5, 'm3u8'));

    // Accessible modal delete confirmation (zero window.confirm)
    fireEvent.click(screen.getByText('Excluir'));
    expect(screen.getByRole('dialog')).toBeTruthy();
    fireEvent.click(screen.getByText('Confirmar exclusão'));
    await waitFor(() => expect(apiClient.deletePlaylist).toHaveBeenCalledWith(5));
  });
});
