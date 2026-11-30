import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import {
  buildRouteUrl,
  normalizePathname,
  parseLocation,
  useAppRouter,
  VIEW_TO_PATH,
} from './appRouter';

describe('appRouter History API routing', () => {
  beforeEach(() => {
    window.history.replaceState({}, '', '/');
  });

  it('normalizes paths, parses canonical routes, aliases, query params, and unknown paths', () => {
    expect(normalizePathname('/Library/')).toBe('/library');
    expect(normalizePathname('/')).toBe('/');

    const root = parseLocation('/', '');
    expect(root.view).toBe('library');
    expect(root.unknownPath).toBeNull();

    const alias = parseLocation('/audio-inspector', '?track=42');
    expect(alias.view).toBe('spectrum');
    expect(alias.path).toBe('/spectrum');
    expect(alias.params.track).toBe('42');
    expect(alias.unknownPath).toBeNull();

    const quality = parseLocation('/quality', '');
    expect(quality.view).toBe('quality-dashboard');

    const unknown = parseLocation('/nao-existe/abc', '?foo=bar');
    expect(unknown.view).toBe('library');
    expect(unknown.unknownPath).toBe('/nao-existe/abc');
    expect(unknown.params.foo).toBe('bar');
  });

  it('builds clean URLs omitting null/empty query params', () => {
    expect(buildRouteUrl('library', { filter: 'FAKE_UPSCALE', empty: '' })).toBe(
      '/library?filter=FAKE_UPSCALE',
    );
    expect(buildRouteUrl('spectrum', { track: 19 })).toBe('/spectrum?track=19');
    expect(buildRouteUrl('dj-mode')).toBe(VIEW_TO_PATH['dj-mode']);
  });

  it('updates browser URL with pushState and reacts to popstate navigation', () => {
    const { result } = renderHook(() => useAppRouter());
    expect(result.current.activeView).toBe('library');

    act(() => {
      result.current.navigate('spectrum', { params: { track: 77 } });
    });

    expect(window.location.pathname).toBe('/spectrum');
    expect(window.location.search).toBe('?track=77');
    expect(result.current.activeView).toBe('spectrum');
    expect(result.current.params.track).toBe('77');

    act(() => {
      window.history.pushState({}, '', '/playlists');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });

    expect(result.current.activeView).toBe('playlists');
    expect(result.current.unknownPath).toBeNull();
  });
});
