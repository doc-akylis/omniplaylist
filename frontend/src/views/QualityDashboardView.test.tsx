import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../api/client';
import { QualityDashboardView } from './QualityDashboardView';

describe('QualityDashboardView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('loads real metrics, navigates to filtered library on card click, and triggers batch analysis', async () => {
    vi.spyOn(apiClient, 'getQualityDashboard').mockResolvedValue({
      total_tracks: 120,
      complete_files: 100,
      previews: 20,
      lossless_source: 60,
      lossy_source: 40,
      unknown_source: 20,
      suspected_fake_upscale: 4,
      corrupted: 1,
      clipping: 3,
      critical_true_peak: 2,
      unanalyzed: 10,
      missing_files: 0,
      upgrades_available: 15,
      avg_car_audio_score: 88,
      codec_distribution: { flac: 60, mp3: 40 },
      bitrate_distribution: { '320+': 60 },
      sample_rate_distribution: { '44100': 90 },
      car_audio_status_distribution: { EXCELLENT: 70 },
    });
    vi.spyOn(apiClient, 'analyzeLibraryQuality').mockResolvedValue({
      status: 'started',
      message: 'Análise de qualidade em lote iniciada.',
    });

    const onNavigate = vi.fn();
    render(<QualityDashboardView onNavigateToFilteredLibrary={onNavigate} />);

    await waitFor(() => expect(screen.getByText('88 / 100')).toBeTruthy());

    fireEvent.click(screen.getByText('Fake Upscale Suspeito'));
    expect(onNavigate).toHaveBeenCalledWith('FAKE_UPSCALE');

    fireEvent.click(screen.getByText('Analisar Acervo'));
    await waitFor(() =>
      expect(screen.getByText('Análise de qualidade em lote iniciada.')).toBeTruthy(),
    );
  });
});
