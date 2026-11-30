import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../api/client';
import { djAudioEngine } from '../audio/djAudioEngine';
import { DownloadStudioView } from './DownloadStudioView';

describe('DownloadStudioView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(apiClient, 'getAudioProfiles').mockResolvedValue({
      profiles: [{ id: 'FLAC_ARCHIVE', name: 'FLAC Archive', format: 'flac', description: 'Lossless' }],
    });
    vi.spyOn(apiClient, 'getDownloadJobs').mockResolvedValue({
      jobs: [
        {
          id: 42,
          provider: 'jamendo',
          source_label: 'Night Drive',
          profile: 'ORIGINAL',
          status: 'AWAITING_APPROVAL',
          progress: 0,
          current_stage: 'approval',
          logs_json: '[]',
          attempts: 0,
          max_attempts: 3,
          created_at: '2026-01-01T00:00:00Z',
        },
      ],
    });
    vi.spyOn(apiClient, 'getMusicSources').mockResolvedValue({
      total: 1,
      providers: [
        {
          provider_id: 'jamendo',
          name: 'Jamendo',
          category: 'AUTHORIZED_DOWNLOAD',
          enabled: true,
          priority: 1,
          requires_auth: false,
          auth_configured: true,
          missing_credentials: [],
          supports_search_tracks: true,
          supports_search_artists: true,
          supports_search_albums: true,
          supports_streaming: true,
          supports_download: true,
          formats: ['mp3', 'flac'],
          docs_verified: true,
          cost_info: 'Gratuito CC',
          rate_limit_info: '60/min',
          restrictions: 'Creative Commons',
        },
      ],
      credential_keys: ['JAMENDO_CLIENT_ID'],
    });
    vi.spyOn(apiClient, 'getAcquisitionRecords').mockResolvedValue({ total: 0, records: [] });
  });

  it('runs discovery search, plays preview through managed djAudioEngine, switches tabs, and approves commercial job', async () => {
    vi.spyOn(apiClient, 'discoverySearch').mockResolvedValue({
      query: 'Ambient',
      search_type: 'track',
      cached: false,
      total_raw_results: 1,
      total_groups: 1,
      downloadable_groups: 1,
      provider_statuses: [
        {
          provider_id: 'jamendo',
          provider_name: 'Jamendo',
          category: 'AUTHORIZED_DOWNLOAD',
          status: 'ok',
          count: 1,
          latency_ms: 85,
        },
      ],
      groups: [
        {
          group_key: 'g1',
          title: 'Ambient Waves',
          artist: 'Oceanic',
          version_type: 'original',
          match_confidence: 0.98,
          match_strategy: 'title_artist',
          has_downloadable_source: true,
          has_free_download: true,
          has_commercial_download: false,
          candidates: [],
          comparison: {
            group_key: 'g1',
            has_authorized_download: true,
            selection_reason: 'Melhor fonte CC gratuita',
            ranked_candidates: [
              {
                provider_id: 'jamendo',
                provider_name: 'Jamendo',
                category: 'AUTHORIZED_DOWNLOAD',
                source_item_id: 'j-1',
                title: 'Ambient Waves',
                artist: 'Oceanic',
                version_type: 'original',
                downloadable: true,
                permission_status: 'ALLOWED_FREE',
                requires_payment: false,
                requires_credentials: false,
                origin_classification: 'LOSSLESS_SOURCE',
                suspected_transcode: false,
                identity_score: 95,
                technical_score: 90,
                reliability_score: 92,
                total_score: 93,
                preview_url: 'https://cdn.example/ambient.mp3',
                explanation: [],
              },
            ],
          },
        },
      ],
    });

    const playPreviewSpy = vi.spyOn(djAudioEngine, 'playPreview').mockResolvedValue(true);
    const approveSpy = vi.spyOn(apiClient, 'approveAcquisitionJob').mockResolvedValue({
      approved: true,
      job: {
        id: 42,
        provider: 'jamendo',
        source_label: 'Night Drive',
        profile: 'ORIGINAL',
        status: 'QUEUED',
        progress: 0,
        current_stage: 'queued',
        logs_json: '[]',
        attempts: 0,
        max_attempts: 3,
        created_at: '2026-01-01T00:00:00Z',
      },
    });

    render(<DownloadStudioView tracks={[]} wsLastEvent={null} onRefreshTracks={vi.fn()} />);

    await waitFor(() => expect(screen.getByText('#42 • Night Drive')).toBeTruthy());

    // Run discovery search
    fireEvent.change(screen.getByLabelText('Pesquisa multi-fonte de aquisição'), {
      target: { value: 'Ambient' },
    });
    fireEvent.click(screen.getByText('Buscar'));

    await waitFor(() => expect(screen.getByText('Ambient Waves')).toBeTruthy());

    // Preview routes through djAudioEngine (zero rogue <audio autoPlay>)
    fireEvent.click(screen.getByText('Prévia'));
    expect(playPreviewSpy).toHaveBeenCalledWith(
      'https://cdn.example/ambient.mp3',
      expect.any(Object),
    );
    expect(document.querySelector('audio')).toBeNull();

    // Approve awaiting commercial job
    fireEvent.click(screen.getByText('Aprovar Comercial'));
    await waitFor(() => expect(approveSpy).toHaveBeenCalledWith(42));

    // Switch to Providers tab
    fireEvent.click(screen.getByRole('tab', { name: /Fontes & Credenciais/i }));
    expect(screen.getByText('Fontes Musicais Registradas (1)')).toBeTruthy();

    // Switch to Manual tab
    fireEvent.click(screen.getByRole('tab', { name: /URL \/ Local Manual/i }));
    expect(screen.getByText('Verificar Upgrade')).toBeTruthy();
  });
});
