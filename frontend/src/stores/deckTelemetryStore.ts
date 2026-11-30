import { useSyncExternalStore } from 'react';
import { djAudioEngine } from '../audio/djAudioEngine';
import type { DeckId } from '../types/music';

export interface LiveDeckTelemetry {
  currentTime: number;
  duration: number;
  isPlaying: boolean;
  rmsL: number;
  rmsR: number;
  peakL: number;
  peakR: number;
}

const ZERO_TELEMETRY: LiveDeckTelemetry = {
  currentTime: 0,
  duration: 0,
  isPlaying: false,
  rmsL: 0,
  rmsR: 0,
  peakL: 0,
  peakR: 0,
};

class DeckTelemetryStore {
  private snapshots: Record<DeckId, LiveDeckTelemetry> = {
    A: ZERO_TELEMETRY,
    B: ZERO_TELEMETRY,
  };
  private listeners: Record<DeckId, Set<() => void>> = {
    A: new Set(),
    B: new Set(),
  };
  private rafId: number | null = null;
  private lastEmitMs = 0;

  private ensureRunning(): void {
    if (this.rafId !== null) return;
    if (typeof window === 'undefined' || typeof requestAnimationFrame !== 'function') return;

    const tick = (now: number) => {
      // ~20 Hz React store emission prevents 60 FPS full-tree churn while keeping VU/timecodes smooth
      if (now - this.lastEmitMs >= 50) {
        this.lastEmitMs = now;
        this.sampleDeck('A');
        this.sampleDeck('B');
      }
      if (this.listeners.A.size > 0 || this.listeners.B.size > 0) {
        this.rafId = requestAnimationFrame(tick);
      } else {
        this.rafId = null;
      }
    };
    this.rafId = requestAnimationFrame(tick);
  }

  private sampleDeck(deck: DeckId): void {
    if (this.listeners[deck].size === 0) return;
    const next = djAudioEngine.getDeckTelemetry(deck);
    const prev = this.snapshots[deck];
    const changed =
      prev.isPlaying !== next.isPlaying ||
      Math.abs(prev.currentTime - next.currentTime) >= 0.04 ||
      Math.abs(prev.duration - next.duration) >= 0.05 ||
      Math.abs(prev.rmsL - next.rmsL) >= 0.005 ||
      Math.abs(prev.rmsR - next.rmsR) >= 0.005 ||
      Math.abs(prev.peakL - next.peakL) >= 0.005 ||
      Math.abs(prev.peakR - next.peakR) >= 0.005;

    if (changed) {
      this.snapshots[deck] = next;
      for (const cb of this.listeners[deck]) cb();
    }
  }

  public forceRefresh(deck: DeckId): void {
    const next = djAudioEngine.getDeckTelemetry(deck);
    this.snapshots[deck] = next;
    for (const cb of this.listeners[deck]) cb();
  }

  public subscribe(deck: DeckId, listener: () => void): () => void {
    this.listeners[deck].add(listener);
    this.ensureRunning();
    return () => {
      this.listeners[deck].delete(listener);
      if (this.listeners.A.size === 0 && this.listeners.B.size === 0 && this.rafId !== null) {
        cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
    };
  }

  public getSnapshot(deck: DeckId): LiveDeckTelemetry {
    return this.snapshots[deck];
  }
}

export const deckTelemetryStore = new DeckTelemetryStore();

export function useDeckTelemetry(deck: DeckId): LiveDeckTelemetry {
  return useSyncExternalStore(
    (cb) => deckTelemetryStore.subscribe(deck, cb),
    () => deckTelemetryStore.getSnapshot(deck),
  );
}
