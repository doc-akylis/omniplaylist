import { afterEach, describe, expect, it, vi } from 'vitest';
import { djAudioEngine } from './djAudioEngine';

class MockAudioElement {
  private listeners = new Map<string, Set<EventListenerOrEventListenerObject>>();
  private attrSrc: string | null = null;
  public crossOrigin: string | null = null;
  public preload = '';
  public paused = true;
  public ended = false;
  public readyState = 4;
  public currentTime = 0;
  public duration = 180;
  public volume = 1;
  public muted = false;
  public playbackRate = 1;
  public seekable = { length: 1, start: () => 0, end: () => 180 };
  public error: { code: number } | null = null;
  public loadCalls = 0;
  public playCalls = 0;
  public pauseCalls = 0;

  get src(): string {
    return this.attrSrc || '';
  }

  set src(value: string) {
    this.attrSrc = value;
  }

  getAttribute(name: string): string | null {
    return name === 'src' ? this.attrSrc : null;
  }

  removeAttribute(name: string): void {
    if (name === 'src') this.attrSrc = null;
  }

  load(): void {
    this.loadCalls += 1;
  }

  async play(): Promise<void> {
    this.playCalls += 1;
    this.paused = false;
    this.ended = false;
  }

  pause(): void {
    this.pauseCalls += 1;
    this.paused = true;
  }

  addEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(listener);
  }

  removeEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    this.listeners.get(type)?.delete(listener);
  }

  emit(type: string): void {
    for (const listener of this.listeners.get(type) || []) {
      if (typeof listener === 'function') {
        listener(new Event(type));
      } else {
        listener.handleEvent(new Event(type));
      }
    }
  }

  totalListenerCount(): number {
    let count = 0;
    for (const set of this.listeners.values()) {
      count += set.size;
    }
    return count;
  }
}

describe('DualDeckAudioEngine + Global Player Bus', () => {
  afterEach(() => {
    djAudioEngine.disposeGlobalChannel();
    vi.unstubAllGlobals();
  });

  it('shares a single AudioContext between DJ decks and global channel and avoids double attenuation', async () => {
    const createdAudios: MockAudioElement[] = [];
    let audioContextInstantiations = 0;
    const gainNodes: Array<{ gain: { value: number; setTargetAtTime: (v: number) => void } }> = [];

    class MockAudioContext {
      public state: AudioContextState = 'running';
      public sampleRate = 48000;
      public currentTime = 0;
      public destination = { connect: vi.fn() };

      constructor() {
        audioContextInstantiations += 1;
      }

      resume = vi.fn(async () => {
        this.state = 'running';
      });
      addEventListener = vi.fn();

      private makeNode() {
        const node = {
          connect: vi.fn(() => node),
          disconnect: vi.fn(),
          gain: {
            value: 1,
            setTargetAtTime: vi.fn((v: number) => {
              node.gain.value = v;
            }),
          },
          threshold: { value: 0 },
          knee: { value: 0 },
          ratio: { value: 0 },
          attack: { value: 0 },
          release: { value: 0 },
          fftSize: 1024,
          frequencyBinCount: 512,
          smoothingTimeConstant: 0.75,
          minDecibels: -100,
          maxDecibels: 0,
          type: 'allpass',
          frequency: { value: 1000, setTargetAtTime: vi.fn() },
          Q: { value: 1, setTargetAtTime: vi.fn() },
          getFloatTimeDomainData: vi.fn(),
        };
        return node;
      }

      createGain() {
        const g = this.makeNode();
        gainNodes.push(g);
        return g;
      }
      createDynamicsCompressor() {
        return this.makeNode();
      }
      createAnalyser() {
        return this.makeNode();
      }
      createChannelSplitter() {
        return this.makeNode();
      }
      createBiquadFilter() {
        return this.makeNode();
      }
      createMediaElementSource() {
        return this.makeNode();
      }
    }

    vi.stubGlobal('AudioContext', MockAudioContext);
    vi.stubGlobal(
      'Audio',
      class {
        constructor() {
          const el = new MockAudioElement();
          createdAudios.push(el);
          return el as unknown as HTMLAudioElement;
        }
      },
    );

    const globalEl = djAudioEngine.loadGlobalUrl('/api/audio/stream/10') as unknown as MockAudioElement;
    djAudioEngine.setGlobalVolume(0.5);
    await djAudioEngine.playGlobal();

    // Linear gain node carries the volume; underlying <audio> stays at 1.0 (no quadratic attenuation)
    expect(globalEl.volume).toBe(1);
    const lastGain = gainNodes[gainNodes.length - 1];
    expect(lastGain.gain.value).toBeCloseTo(0.5, 4);

    // Loading/playing Deck A reuses the exact same AudioContext and pauses global playback
    djAudioEngine.loadUrl('A', '/api/audio/stream/11');
    await djAudioEngine.play('A');
    expect(globalEl.paused).toBe(true);
    expect(audioContextInstantiations).toBe(1);
    expect(djAudioEngine.getHealth().audioContextInstancesCreated).toBe(1);
    expect(djAudioEngine.getHealth().globalChannelInitialized).toBe(true);
  });

  it('bounds seeking, supports mute/stop, and cleans up every DOM event listener', async () => {
    const createdAudios: MockAudioElement[] = [];
    vi.stubGlobal(
      'Audio',
      class {
        constructor() {
          const el = new MockAudioElement();
          createdAudios.push(el);
          return el as unknown as HTMLAudioElement;
        }
      },
    );

    const el = djAudioEngine.loadGlobalUrl('/api/audio/stream/25') as unknown as MockAudioElement;
    const onTimeUpdate = vi.fn();
    const onEnded = vi.fn();
    const onError = vi.fn();

    const unsub = djAudioEngine.subscribeGlobalEvents({ onTimeUpdate, onEnded, onError });
    expect(el.totalListenerCount()).toBe(10);

    el.currentTime = 42;
    el.emit('timeupdate');
    expect(onTimeUpdate).toHaveBeenCalledWith(42, 180);

    expect(djAudioEngine.seekGlobal(999)).toBe(true);
    expect(el.currentTime).toBe(180);

    djAudioEngine.setGlobalMuted(true);
    expect(djAudioEngine.getGlobalState().muted).toBe(true);
    expect(el.muted).toBe(true);

    el.error = { code: 2 };
    el.emit('error');
    expect(onError).toHaveBeenCalledWith(2, 'Erro de reprodução de mídia (código 2)');

    el.emit('ended');
    expect(onEnded).toHaveBeenCalledTimes(1);

    djAudioEngine.stopGlobal();
    expect(el.src).toBe('');
    expect(el.paused).toBe(true);

    unsub();
    expect(el.totalListenerCount()).toBe(0);
  });

  it('coordinates managed preview playback with global player and reports active audio source', async () => {
    const createdAudios: MockAudioElement[] = [];
    vi.stubGlobal(
      'Audio',
      class {
        constructor() {
          const el = new MockAudioElement();
          createdAudios.push(el);
          return el as unknown as HTMLAudioElement;
        }
      },
    );

    const globalEl = djAudioEngine.loadGlobalUrl('/api/audio/stream/30') as unknown as MockAudioElement;
    await djAudioEngine.playGlobal();
    expect(djAudioEngine.getActiveAudioSourceInfo().kind).toBe('global');

    const onPlaying = vi.fn();
    const onStop = vi.fn();
    const started = await djAudioEngine.playPreview('https://cdn.example/preview.mp3', {
      onPlaying,
      onStop,
    });

    expect(started).toBe(true);
    expect(onPlaying).toHaveBeenCalledTimes(1);
    expect(globalEl.paused).toBe(true);
    expect(djAudioEngine.getPreviewState().isPlaying).toBe(true);
    expect(djAudioEngine.getActiveAudioSourceInfo().kind).toBe('preview');

    // Resuming global playback automatically stops the preview channel
    await djAudioEngine.playGlobal();
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(djAudioEngine.getPreviewState().isPlaying).toBe(false);
    expect(djAudioEngine.getActiveAudioSourceInfo().kind).toBe('global');
  });
});

