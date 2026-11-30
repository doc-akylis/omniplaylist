import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../api/client';
import { PlayerContext, type PlayerContextValue } from '../context/playerContextValue';
import type { UnifiedTrack } from '../types/music';
import { LibraryManagerView } from './LibraryManagerView';

const TRACKS: UnifiedTrack[] = [
  {
    id: 1,
    title: 'Alpha Pulse',
    artist: 'Neon Core',
    album: 'Pulse EP',
    genres_raw: 'Techno',
    local_path: '/music/alpha.flac',
    codec: 'flac',
    bpm: 128,
    camelot_code: '8A',
    source_classification: 'LOSSLESS_SOURCE',
    car_audio_score: 94,
  },
  {
    id: 2,
    title: 'Beta Preview',
    artist: 'Cloud Nine',
    album: 'Demo',
    genres_raw: 'House',
    preview_url: 'https://cdn.example/beta.mp3',
    is_preview: true,
    codec: 'mp3',
    bpm: 122,
    camelot_code: '9A',
    car_audio_score: 62,
  },
];

describe('LibraryManagerView', () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('filters tracks, queues multi-selected rows, opens Spectrum, and saves Beets metadata', async () => {
    const addToQueue = vi.fn(async () => {});
    const playTrack = vi.fn(async () => true);
    const onInspectInSpectrum = vi.fn();
    const onRefreshTracks = vi.fn();

    vi.spyOn(apiClient, 'updateTrack').mockResolvedValue(TRACKS[0]);

    const playerStub = {
      playTrack,
      addToQueue,
    } as unknown as PlayerContextValue;

    render(
      <PlayerContext.Provider value={playerStub}>
        <LibraryManagerView
          tracks={TRACKS}
          wsLastEvent={null}
          onInspectInSpectrum={onInspectInSpectrum}
          onRefreshTracks={onRefreshTracks}
        />
      </PlayerContext.Provider>,
    );

    // Search filters table down to Beta Preview
    const searchInput = screen.getByLabelText('Filtrar biblioteca');
    fireEvent.change(searchInput, { target: { value: 'Beta' } });
    const table = screen.getByRole('table');
    expect(within(table).queryByText('Alpha Pulse')).toBeNull();
    expect(within(table).getByText('Beta Preview')).toBeTruthy();

    fireEvent.change(searchInput, { target: { value: '' } });

    // Select both rows and queue them in batch
    fireEvent.click(screen.getByLabelText('Selecionar todas as faixas visíveis'));
    fireEvent.click(screen.getByText('Adicionar à Fila'));
    await waitFor(() => expect(addToQueue).toHaveBeenCalledWith([1, 2]));

    // Inspect in Spectrum callback
    fireEvent.click(screen.getByLabelText('Inspecionar Alpha Pulse no Spectrum'));
    expect(onInspectInSpectrum).toHaveBeenCalledWith(1);

    // Save Beets metadata
    fireEvent.click(screen.getByText('Salvar Alterações (Beets Tagging)'));
    await waitFor(() => expect(apiClient.updateTrack).toHaveBeenCalledWith(1, expect.objectContaining({ title: 'Alpha Pulse' })));
    expect(onRefreshTracks).toHaveBeenCalledTimes(1);
  });
});
