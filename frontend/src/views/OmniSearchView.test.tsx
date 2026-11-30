import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../api/client';
import { djAudioEngine } from '../audio/djAudioEngine';
import { OmniSearchView } from './OmniSearchView';

describe('OmniSearchView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('searches omnichannel providers, plays preview via djAudioEngine, opens lyrics dialog, and imports track', async () => {
    vi.spyOn(apiClient, 'omniSearch').mockResolvedValue({
      query: 'Daft Punk',
      mode: 'all',
      count: 1,
      results: [
        {
          id: 'res-1',
          in_library: false,
          title: 'One More Time',
          artist: 'Daft Punk',
          album: 'Discovery',
          preview_url: 'https://cdn.example/onemoretime.mp3',
          genres_raw: 'French House',
          has_synced_lyrics: true,
          lyrics_synced: '[00:05.00] One more time',
          sources: ['itunes', 'lrclib'],
        },
      ],
    });
    vi.spyOn(apiClient, 'importOnlineTrack').mockResolvedValue({
      status: 'imported',
      track: {
        id: 88,
        title: 'One More Time',
        artist: 'Daft Punk',
        album: 'Discovery',
        genres_raw: 'French House',
      },
    });
    const playPreviewSpy = vi.spyOn(djAudioEngine, 'playPreview').mockResolvedValue(true);
    const onTrackImported = vi.fn();

    render(
      <OmniSearchView onLoadPreviewToDeck={vi.fn()} onTrackImported={onTrackImported} />,
    );

    fireEvent.change(screen.getByLabelText('Termo de busca Omni'), {
      target: { value: 'Daft Punk' },
    });
    fireEvent.click(screen.getByText('Buscar Agora'));

    await waitFor(() => expect(screen.getByText('One More Time')).toBeTruthy());

    // 30s preview uses centralized djAudioEngine
    fireEvent.click(screen.getByText('30s'));
    expect(playPreviewSpy).toHaveBeenCalledWith(
      'https://cdn.example/onemoretime.mp3',
      expect.any(Object),
    );

    // Lyrics modal opens as accessible dialog
    fireEvent.click(screen.getByText('.LRC'));
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByText('[00:05.00] One more time')).toBeTruthy();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();

    // Import & Enrich
    fireEvent.click(screen.getByText('Importar & Enriquecer'));
    await waitFor(() => expect(onTrackImported).toHaveBeenCalledTimes(1));
    expect(screen.getByText('Na Biblioteca')).toBeTruthy();
  });
});
