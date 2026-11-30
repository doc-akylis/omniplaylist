import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../api/client';
import { Sidebar } from './Sidebar';
import type { DeckState, SecurityStatusResponse } from '../types/music';
import { buildHotCuesFromSections } from '../utils/camelot';

const emptyDeck = (deck: 'A' | 'B'): DeckState => ({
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

const SEC_UNAUTHED: SecurityStatusResponse = {
  version: '2.3.0',
  app_env: 'local',
  debug: false,
  exposure_mode: 'LOCAL_ONLY',
  bind_host: '127.0.0.1',
  allow_lan: false,
  admin_authenticated: false,
  admin_token_configured_via: 'local_file',
  admin_token_file: '.omniplaylist_admin_token',
  allowed_media_dirs: [],
  schema_version: 5,
  recovery_command: 'python -m app.core.auth show-status --reveal',
};

describe('Sidebar', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('renders grouped navigation sections, marks active view, and handles admin login/error', async () => {
    const onNavigate = vi.fn();
    const onSecurityRefresh = vi.fn();
    vi.spyOn(apiClient, 'createAdminSession')
      .mockRejectedValueOnce(new Error('HTTP 401'))
      .mockResolvedValueOnce({
        authenticated: true,
        exposure_mode: 'LOCAL_ONLY',
        csrf_token: 'tok',
      });

    render(
      <Sidebar
        activeView="spectrum"
        onNavigate={onNavigate}
        collapsed={false}
        onToggleCollapse={vi.fn()}
        wsConnected={true}
        deckA={emptyDeck('A')}
        deckB={emptyDeck('B')}
        securityStatus={SEC_UNAUTHED}
        onSecurityRefresh={onSecurityRefresh}
      />,
    );

    expect(screen.getByText('Ferramentas de Áudio')).toBeTruthy();
    expect(screen.getByText('Spectrum Inspector').closest('button')?.getAttribute('aria-current')).toBe('page');

    fireEvent.click(screen.getByText('Playlists'));
    expect(onNavigate).toHaveBeenCalledWith('playlists');

    // Open admin auth box and test invalid token handling
    fireEvent.click(screen.getByText('ENTRAR'));
    const input = screen.getByPlaceholderText('Cole o token administrativo');
    fireEvent.change(input, { target: { value: 'wrong-token' } });
    fireEvent.click(screen.getByText('Autenticar'));
    await waitFor(() => expect(screen.getByText('Token inválido')).toBeTruthy());

    // Valid token authenticates and refreshes security status
    fireEvent.change(input, { target: { value: 'valid-token' } });
    fireEvent.click(screen.getByText('Autenticar'));
    await waitFor(() => expect(onSecurityRefresh).toHaveBeenCalledTimes(1));
  });
});
