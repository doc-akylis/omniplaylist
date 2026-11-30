import { useCallback, useEffect, useState } from 'react';
import type { AppView } from '../types/music';

export interface RouteMatch {
  view: AppView;
  path: string;
  params: Record<string, string>;
  unknownPath: string | null;
}

export const VIEW_TO_PATH: Record<AppView, string> = {
  library: '/library',
  playlists: '/playlists',
  search: '/search',
  spectrum: '/spectrum',
  'quality-dashboard': '/quality',
  'dj-mode': '/dj-mode',
  downloads: '/downloads',
  providers: '/settings',
};

const PATH_TO_VIEW: Record<string, AppView> = {
  '/': 'library',
  '/library': 'library',
  '/metadata-editor': 'library',
  '/playlists': 'playlists',
  '/search': 'search',
  '/discovery': 'search',
  '/spectrum': 'spectrum',
  '/audio-inspector': 'spectrum',
  '/quality': 'quality-dashboard',
  '/quality-dashboard': 'quality-dashboard',
  '/dj-mode': 'dj-mode',
  '/downloads': 'downloads',
  '/download-studio': 'downloads',
  '/settings': 'providers',
  '/providers': 'providers',
  '/system': 'providers',
};

export function normalizePathname(rawPath: string): string {
  const clean = (rawPath || '/').split('?')[0].split('#')[0].trim() || '/';
  if (clean.length > 1 && clean.endsWith('/')) {
    return clean.slice(0, -1).toLowerCase();
  }
  return clean.toLowerCase();
}

export function parseLocation(pathname: string, search: string): RouteMatch {
  const norm = normalizePathname(pathname);
  const searchParams = new URLSearchParams(search || '');
  const params: Record<string, string> = {};
  searchParams.forEach((value, key) => {
    params[key] = value;
  });

  const matched = PATH_TO_VIEW[norm];
  if (matched) {
    return {
      view: matched,
      path: VIEW_TO_PATH[matched],
      params,
      unknownPath: null,
    };
  }

  return {
    view: 'library',
    path: norm,
    params,
    unknownPath: pathname || norm,
  };
}

export function buildRouteUrl(view: AppView, params?: Record<string, string | number | null | undefined>): string {
  const base = VIEW_TO_PATH[view];
  if (!params) return base;
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== null && v !== undefined && String(v).trim() !== '') {
      sp.set(k, String(v));
    }
  }
  const qs = sp.toString();
  return qs ? `${base}?${qs}` : base;
}

export function useAppRouter() {
  const [route, setRoute] = useState<RouteMatch>(() =>
    parseLocation(window.location.pathname, window.location.search),
  );

  useEffect(() => {
    const onPopState = () => {
      setRoute(parseLocation(window.location.pathname, window.location.search));
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const navigate = useCallback(
    (
      view: AppView,
      options?: {
        params?: Record<string, string | number | null | undefined>;
        replace?: boolean;
      },
    ) => {
      const targetUrl = buildRouteUrl(view, options?.params);
      const currentFull = `${window.location.pathname}${window.location.search}`;
      if (currentFull !== targetUrl) {
        if (options?.replace) {
          window.history.replaceState({ view }, '', targetUrl);
        } else {
          window.history.pushState({ view }, '', targetUrl);
        }
      }
      const urlObj = new URL(targetUrl, window.location.origin);
      setRoute(parseLocation(urlObj.pathname, urlObj.search));
    },
    [],
  );

  return {
    route,
    activeView: route.view,
    unknownPath: route.unknownPath,
    params: route.params,
    navigate,
  };
}
