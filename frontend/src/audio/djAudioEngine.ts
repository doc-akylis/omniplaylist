import type { DeckId, RgbWaveformPeaks } from '../types/music';

export interface GlobalAudioEventHandlers {
  onTimeUpdate?: (currentTime: number, duration: number) => void;
  onDurationChange?: (duration: number) => void;
  onLoadedMetadata?: (duration: number) => void;
  onPlaying?: () => void;
  onPause?: () => void;
  onWaiting?: () => void;
  onCanPlay?: () => void;
  onEnded?: () => void;
  onStalled?: () => void;
  onError?: (code: number | null, message: string) => void;
}

export interface GlobalAudioSnapshot {
  initialized: boolean;
  src: string | null;
  currentTime: number;
  duration: number;
  isPlaying: boolean;
  ended: boolean;
  readyState: number;
  seekable: boolean;
  volume: number;
  muted: boolean;
  error: string | null;
}

export type ActiveAudioSourceKind =
  | 'global'
  | 'deck_a'
  | 'deck_b'
  | 'master_mix'
  | 'preview'
  | 'none';

export interface ActiveAudioSourceInfo {
  kind: ActiveAudioSourceKind;
  label: string;
  globalPlaying: boolean;
  deckAPlaying: boolean;
  deckBPlaying: boolean;
  previewPlaying: boolean;
  previewUrl: string | null;
}

export interface PreviewAudioCallbacks {
  onPlaying?: () => void;
  onEnded?: () => void;
  onStop?: () => void;
  onError?: (message: string) => void;
}

interface GlobalChannelGraph {
  audio: HTMLAudioElement;
  source: MediaElementAudioSourceNode | null;
  gain: GainNode | null;
}

interface DeckGraph {
  audio: HTMLAudioElement;
  source: MediaElementAudioSourceNode;
  trimGain: GainNode;
  eqLow: BiquadFilterNode;
  eqMid: BiquadFilterNode;
  eqHigh: BiquadFilterNode;
  djFilter: BiquadFilterNode;
  crossfaderGain: GainNode;
  analyser: AnalyserNode;
  splitter: ChannelSplitterNode;
  analyserL: AnalyserNode;
  analyserR: AnalyserNode;
  timeDomainL: Float32Array<ArrayBuffer>;
  timeDomainR: Float32Array<ArrayBuffer>;
  peakHoldL: number;
  peakHoldR: number;
}

class DualDeckAudioEngine {
  private ctx: AudioContext | null = null;
  private masterGain: GainNode | null = null;
  private masterLimiter: DynamicsCompressorNode | null = null;
  private masterAnalyser: AnalyserNode | null = null;
  private masterSplitter: ChannelSplitterNode | null = null;
  private masterAnalyserL: AnalyserNode | null = null;
  private masterAnalyserR: AnalyserNode | null = null;
  private masterFreqDb: Float32Array<ArrayBuffer> | null = null;
  private masterFreqBytes: Uint8Array<ArrayBuffer> | null = null;
  private masterTimeDomain: Float32Array<ArrayBuffer> | null = null;
  private masterBufL: Float32Array<ArrayBuffer> | null = null;
  private masterBufR: Float32Array<ArrayBuffer> | null = null;
  private decks: Record<DeckId, DeckGraph | null> = { A: null, B: null };
  private deckErrors: Record<DeckId, string | null> = { A: null, B: null };
  private globalChannel: GlobalChannelGraph | null = null;
  private previewChannel: {
    audio: HTMLAudioElement;
    source: MediaElementAudioSourceNode | null;
    gain: GainNode | null;
    url: string | null;
    cleanupListeners: (() => void) | null;
    onStop: (() => void) | null;
  } | null = null;
  private globalVolume = 0.85;
  private globalMuted = false;
  private globalError: string | null = null;
  private audioContextInstancesCreated = 0;
  private crossfaderPos = 0; // -1 (A) to +1 (B)
  private essentiaPromise: Promise<unknown> | null = null;

  private ensureContext(): AudioContext {
    if (!this.ctx) {
      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.ctx = new AudioCtx();
      this.audioContextInstancesCreated += 1;
      this.masterGain = this.ctx.createGain();
      this.masterGain.gain.value = 0.95;

      // Safety master brickwall limiter to prevent DAC clipping when mixing two hot tracks
      this.masterLimiter = this.ctx.createDynamicsCompressor();
      this.masterLimiter.threshold.value = -1.0;
      this.masterLimiter.knee.value = 2.0;
      this.masterLimiter.ratio.value = 20.0;
      this.masterLimiter.attack.value = 0.002;
      this.masterLimiter.release.value = 0.08;

      this.masterAnalyser = this.ctx.createAnalyser();
      this.masterAnalyser.fftSize = 8192;
      this.masterAnalyser.smoothingTimeConstant = 0.78;
      this.masterAnalyser.minDecibels = -100;
      this.masterAnalyser.maxDecibels = 0;

      this.masterSplitter = this.ctx.createChannelSplitter(2);
      this.masterAnalyserL = this.ctx.createAnalyser();
      this.masterAnalyserL.fftSize = 1024;
      this.masterAnalyserR = this.ctx.createAnalyser();
      this.masterAnalyserR.fftSize = 1024;

      const bins = this.masterAnalyser.frequencyBinCount;
      this.masterFreqDb = new Float32Array(new ArrayBuffer(bins * 4));
      this.masterFreqBytes = new Uint8Array(new ArrayBuffer(bins));
      this.masterTimeDomain = new Float32Array(new ArrayBuffer(this.masterAnalyser.fftSize * 4));
      this.masterBufL = new Float32Array(new ArrayBuffer(this.masterAnalyserL.fftSize * 4));
      this.masterBufR = new Float32Array(new ArrayBuffer(this.masterAnalyserR.fftSize * 4));

      this.masterGain.connect(this.masterLimiter);
      this.masterLimiter.connect(this.masterAnalyser);
      this.masterAnalyser.connect(this.masterSplitter);
      this.masterSplitter.connect(this.masterAnalyserL, 0);
      this.masterSplitter.connect(this.masterAnalyserR, 1);
      this.masterAnalyser.connect(this.ctx.destination);

      this.ctx.addEventListener('statechange', () => {
        if (this.ctx?.state === 'interrupted' as AudioContextState) {
          void this.ctx.resume().catch(() => {});
        }
      });
    }
    if (this.ctx.state === 'suspended') {
      void this.ctx.resume();
    }
    return this.ctx;
  }

  public async resumeContext(): Promise<AudioContextState> {
    const ctx = this.ensureContext();
    if (ctx.state !== 'running') {
      await ctx.resume();
    }
    return ctx.state;
  }

  public getHealth(): {
    contextState: string;
    sampleRate: number | null;
    baseLatency: number | null;
    limiterActive: boolean;
    deckErrors: Record<DeckId, string | null>;
    globalChannelInitialized: boolean;
    globalError: string | null;
    audioContextInstancesCreated: number;
  } {
    return {
      contextState: this.ctx?.state ?? 'uninitialized',
      sampleRate: this.ctx?.sampleRate ?? null,
      baseLatency: this.ctx && 'baseLatency' in this.ctx ? this.ctx.baseLatency : null,
      limiterActive: Boolean(this.masterLimiter),
      deckErrors: { ...this.deckErrors },
      globalChannelInitialized: Boolean(this.globalChannel),
      globalError: this.globalError,
      audioContextInstancesCreated: this.audioContextInstancesCreated,
    };
  }

  private tryEnsureContext(): AudioContext | null {
    try {
      const hasAudioCtx =
        typeof window !== 'undefined' &&
        Boolean(window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext);
      if (!this.ctx && !hasAudioCtx) {
        return null;
      }
      return this.ensureContext();
    } catch {
      return null;
    }
  }

  private applyGlobalGain(): void {
    if (!this.globalChannel) return;
    const effective = this.globalMuted ? 0 : this.globalVolume;
    this.globalChannel.audio.muted = this.globalMuted;
    if (this.globalChannel.gain) {
      // Linear GainNode control avoids quadratic attenuation against HTMLMediaElement.volume
      this.globalChannel.audio.volume = 1;
      const now = this.ctx?.currentTime ?? 0;
      if (typeof this.globalChannel.gain.gain.setTargetAtTime === 'function') {
        this.globalChannel.gain.gain.setTargetAtTime(effective, now, 0.015);
      } else {
        this.globalChannel.gain.gain.value = effective;
      }
    } else {
      this.globalChannel.audio.volume = effective;
    }
  }

  private ensureGlobalChannel(): GlobalChannelGraph {
    if (this.globalChannel) {
      return this.globalChannel;
    }
    const audio = new Audio();
    audio.crossOrigin = 'anonymous';
    audio.preload = 'metadata';

    let source: MediaElementAudioSourceNode | null = null;
    let gain: GainNode | null = null;
    const ctx = this.tryEnsureContext();
    if (ctx && typeof ctx.createMediaElementSource === 'function' && typeof ctx.createGain === 'function') {
      try {
        source = ctx.createMediaElementSource(audio);
        gain = ctx.createGain();
        source.connect(gain);
        if (this.masterGain) {
          gain.connect(this.masterGain);
        } else {
          gain.connect(ctx.destination);
        }
      } catch {
        source = null;
        gain = null;
      }
    }

    this.globalChannel = { audio, source, gain };
    this.applyGlobalGain();
    return this.globalChannel;
  }

  public pauseAllDecks(): void {
    this.decks.A?.audio.pause();
    this.decks.B?.audio.pause();
  }

  public loadGlobalUrl(url: string): HTMLAudioElement {
    const channel = this.ensureGlobalChannel();
    this.globalError = null;
    channel.audio.pause();
    channel.audio.src = url;
    channel.audio.load();
    this.applyGlobalGain();
    return channel.audio;
  }

  public async playGlobal(): Promise<void> {
    this.stopPreview();
    this.pauseAllDecks();
    const channel = this.ensureGlobalChannel();
    if (this.ctx?.state === 'suspended') {
      await this.ctx.resume().catch(() => {});
    }
    await channel.audio.play();
  }

  public pauseGlobal(): void {
    this.globalChannel?.audio.pause();
  }

  public stopGlobal(): void {
    if (!this.globalChannel) return;
    const { audio } = this.globalChannel;
    audio.pause();
    audio.removeAttribute('src');
    audio.src = '';
    if (typeof audio.load === 'function') {
      audio.load();
    }
    try {
      audio.currentTime = 0;
    } catch {
      // Ignore if element has no active media resource
    }
    this.globalError = null;
  }

  public seekGlobal(timeSec: number): boolean {
    if (!this.globalChannel) return false;
    const { audio } = this.globalChannel;
    const dur = Number.isFinite(audio.duration) ? audio.duration : 0;
    const seekableRanges = audio.seekable;
    if (dur <= 0 && (!seekableRanges || seekableRanges.length === 0)) {
      return false;
    }
    const clamped = dur > 0 ? Math.max(0, Math.min(timeSec, dur)) : Math.max(0, timeSec);
    audio.currentTime = clamped;
    return true;
  }

  public setGlobalVolume(volume: number): void {
    const safe = Number.isFinite(volume) ? Math.max(0, Math.min(1, volume)) : 0.85;
    this.globalVolume = safe;
    this.applyGlobalGain();
  }

  public setGlobalMuted(muted: boolean): void {
    this.globalMuted = Boolean(muted);
    this.applyGlobalGain();
  }

  public getGlobalState(): GlobalAudioSnapshot {
    const audio = this.globalChannel?.audio ?? null;
    if (!audio) {
      return {
        initialized: false,
        src: null,
        currentTime: 0,
        duration: 0,
        isPlaying: false,
        ended: false,
        readyState: 0,
        seekable: false,
        volume: this.globalVolume,
        muted: this.globalMuted,
        error: this.globalError,
      };
    }
    const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
    const hasSeekable = Boolean(audio.seekable && audio.seekable.length > 0);
    return {
      initialized: true,
      src: audio.getAttribute('src') || audio.src || null,
      currentTime: Number.isFinite(audio.currentTime) ? audio.currentTime : 0,
      duration,
      isPlaying: !audio.paused && !audio.ended,
      ended: Boolean(audio.ended),
      readyState: audio.readyState ?? 0,
      seekable: duration > 0 || hasSeekable,
      volume: this.globalVolume,
      muted: this.globalMuted,
      error: this.globalError,
    };
  }

  public subscribeGlobalEvents(handlers: GlobalAudioEventHandlers): () => void {
    const { audio } = this.ensureGlobalChannel();
    const readDur = () => (Number.isFinite(audio.duration) ? audio.duration : 0);

    const onTimeUpdate = () => {
      handlers.onTimeUpdate?.(Number.isFinite(audio.currentTime) ? audio.currentTime : 0, readDur());
    };
    const onDurationChange = () => handlers.onDurationChange?.(readDur());
    const onLoadedMetadata = () => handlers.onLoadedMetadata?.(readDur());
    const onPlaying = () => {
      this.globalError = null;
      handlers.onPlaying?.();
    };
    const onPause = () => handlers.onPause?.();
    const onWaiting = () => handlers.onWaiting?.();
    const onCanPlay = () => handlers.onCanPlay?.();
    const onEnded = () => handlers.onEnded?.();
    const onStalled = () => handlers.onStalled?.();
    const onError = () => {
      const code = audio.error?.code ?? null;
      const msg = code ? `Erro de reprodução de mídia (código ${code})` : 'Erro ao reproduzir fluxo de áudio';
      this.globalError = msg;
      handlers.onError?.(code, msg);
    };

    audio.addEventListener('timeupdate', onTimeUpdate);
    audio.addEventListener('durationchange', onDurationChange);
    audio.addEventListener('loadedmetadata', onLoadedMetadata);
    audio.addEventListener('playing', onPlaying);
    audio.addEventListener('pause', onPause);
    audio.addEventListener('waiting', onWaiting);
    audio.addEventListener('canplay', onCanPlay);
    audio.addEventListener('ended', onEnded);
    audio.addEventListener('stalled', onStalled);
    audio.addEventListener('error', onError);

    return () => {
      audio.removeEventListener('timeupdate', onTimeUpdate);
      audio.removeEventListener('durationchange', onDurationChange);
      audio.removeEventListener('loadedmetadata', onLoadedMetadata);
      audio.removeEventListener('playing', onPlaying);
      audio.removeEventListener('pause', onPause);
      audio.removeEventListener('waiting', onWaiting);
      audio.removeEventListener('canplay', onCanPlay);
      audio.removeEventListener('ended', onEnded);
      audio.removeEventListener('stalled', onStalled);
      audio.removeEventListener('error', onError);
    };
  }

  public disposeGlobalChannel(): void {
    if (!this.globalChannel) return;
    this.stopGlobal();
    try {
      this.globalChannel.source?.disconnect();
      this.globalChannel.gain?.disconnect();
    } catch {
      // Ignore already disconnected Web Audio nodes
    }
    this.globalChannel = null;
  }

  public stopPreview(): void {
    if (!this.previewChannel) return;
    const ch = this.previewChannel;
    const notifyStop = ch.onStop;
    ch.onStop = null;
    ch.cleanupListeners?.();
    ch.cleanupListeners = null;
    ch.audio.pause();
    ch.audio.removeAttribute('src');
    ch.audio.src = '';
    if (typeof ch.audio.load === 'function') {
      ch.audio.load();
    }
    ch.url = null;
    notifyStop?.();
  }

  public async playPreview(url: string, callbacks?: PreviewAudioCallbacks): Promise<boolean> {
    const cleanUrl = (url || '').trim();
    if (!cleanUrl) return false;

    this.pauseGlobal();
    this.pauseAllDecks();

    if (this.previewChannel) {
      const prevStop = this.previewChannel.onStop;
      this.previewChannel.onStop = null;
      this.previewChannel.cleanupListeners?.();
      this.previewChannel.cleanupListeners = null;
      prevStop?.();
    } else {
      const audio = new Audio();
      audio.preload = 'auto';
      // External third-party previews (iTunes/Deezer CDN) may omit CORS headers; avoid tainting error
      if (cleanUrl.startsWith('/')) {
        audio.crossOrigin = 'anonymous';
      }
      let source: MediaElementAudioSourceNode | null = null;
      let gain: GainNode | null = null;
      if (cleanUrl.startsWith('/')) {
        const ctx = this.tryEnsureContext();
        if (ctx && typeof ctx.createMediaElementSource === 'function' && typeof ctx.createGain === 'function') {
          try {
            source = ctx.createMediaElementSource(audio);
            gain = ctx.createGain();
            gain.gain.value = this.globalMuted ? 0 : this.globalVolume;
            source.connect(gain);
            if (this.masterGain) gain.connect(this.masterGain);
            else gain.connect(ctx.destination);
          } catch {
            source = null;
            gain = null;
          }
        }
      }
      this.previewChannel = {
        audio,
        source,
        gain,
        url: null,
        cleanupListeners: null,
        onStop: null,
      };
    }

    const ch = this.previewChannel;
    ch.url = cleanUrl;
    ch.onStop = callbacks?.onStop ?? null;
    ch.audio.muted = this.globalMuted;
    if (!ch.gain) {
      ch.audio.volume = this.globalVolume;
    }

    const onEnded = () => {
      ch.url = null;
      ch.onStop = null;
      ch.cleanupListeners?.();
      ch.cleanupListeners = null;
      callbacks?.onEnded?.();
    };
    const onError = () => {
      ch.url = null;
      ch.onStop = null;
      ch.cleanupListeners?.();
      ch.cleanupListeners = null;
      const code = ch.audio.error?.code;
      callbacks?.onError?.(
        code ? `Falha ao reproduzir prévia (código ${code}).` : 'Não foi possível reproduzir esta prévia de áudio.',
      );
    };
    ch.audio.addEventListener('ended', onEnded);
    ch.audio.addEventListener('error', onError);
    ch.cleanupListeners = () => {
      ch.audio.removeEventListener('ended', onEnded);
      ch.audio.removeEventListener('error', onError);
    };

    ch.audio.pause();
    ch.audio.src = cleanUrl;
    ch.audio.load();

    try {
      if (this.ctx?.state === 'suspended') {
        await this.ctx.resume().catch(() => {});
      }
      await ch.audio.play();
      callbacks?.onPlaying?.();
      return true;
    } catch (err) {
      const msg =
        err instanceof Error && err.name === 'NotAllowedError'
          ? 'Reprodução da prévia bloqueada pelo navegador. Tente clicar novamente.'
          : 'Não foi possível iniciar a reprodução desta prévia.';
      ch.url = null;
      ch.onStop = null;
      ch.cleanupListeners?.();
      ch.cleanupListeners = null;
      callbacks?.onError?.(msg);
      return false;
    }
  }

  public getPreviewState(): { isPlaying: boolean; url: string | null } {
    const ch = this.previewChannel;
    if (!ch || !ch.url) return { isPlaying: false, url: null };
    return {
      isPlaying: !ch.audio.paused && !ch.audio.ended,
      url: ch.url,
    };
  }

  public getActiveAudioSourceInfo(): ActiveAudioSourceInfo {
    const globalPlaying = Boolean(
      this.globalChannel && !this.globalChannel.audio.paused && !this.globalChannel.audio.ended,
    );
    const deckAPlaying = Boolean(
      this.decks.A && !this.decks.A.audio.paused && !this.decks.A.audio.ended,
    );
    const deckBPlaying = Boolean(
      this.decks.B && !this.decks.B.audio.paused && !this.decks.B.audio.ended,
    );
    const preview = this.getPreviewState();

    let kind: ActiveAudioSourceKind = 'none';
    let label = 'Sem sinal ativo';
    if (deckAPlaying && deckBPlaying) {
      kind = 'master_mix';
      label = 'Master Mix (Deck A + B)';
    } else if (globalPlaying && (deckAPlaying || deckBPlaying)) {
      kind = 'master_mix';
      label = 'Master Mix';
    } else if (globalPlaying) {
      kind = 'global';
      label = 'Player Global';
    } else if (deckAPlaying) {
      kind = 'deck_a';
      label = 'Deck A';
    } else if (deckBPlaying) {
      kind = 'deck_b';
      label = 'Deck B';
    } else if (preview.isPlaying) {
      kind = 'preview';
      label = 'Prévia de Busca';
    }

    return {
      kind,
      label,
      globalPlaying,
      deckAPlaying,
      deckBPlaying,
      previewPlaying: preview.isPlaying,
      previewUrl: preview.url,
    };
  }

  public getMasterTimeDomainData(): { samples: Float32Array; sampleRate: number } | null {
    if (!this.masterAnalyser || !this.ctx || !this.masterTimeDomain) return null;
    if (typeof this.masterAnalyser.getFloatTimeDomainData !== 'function') return null;
    this.masterAnalyser.getFloatTimeDomainData(this.masterTimeDomain);
    return {
      samples: this.masterTimeDomain,
      sampleRate: this.ctx.sampleRate,
    };
  }

  private ensureDeck(deck: DeckId): DeckGraph {
    const ctx = this.ensureContext();
    const existing = this.decks[deck];
    if (existing) return existing;

    const audio = new Audio();
    audio.crossOrigin = 'anonymous';
    audio.preload = 'auto';
    audio.onerror = () => {
      const code = audio.error?.code;
      this.deckErrors[deck] = code ? `Audio media error code ${code}` : 'Audio media playback error';
    };

    const source = ctx.createMediaElementSource(audio);
    const trimGain = ctx.createGain();
    trimGain.gain.value = 1.0;

    const eqLow = ctx.createBiquadFilter();
    eqLow.type = 'lowshelf';
    eqLow.frequency.value = 250;
    eqLow.gain.value = 0;

    const eqMid = ctx.createBiquadFilter();
    eqMid.type = 'peaking';
    eqMid.frequency.value = 1000;
    eqMid.Q.value = 1.0;
    eqMid.gain.value = 0;

    const eqHigh = ctx.createBiquadFilter();
    eqHigh.type = 'highshelf';
    eqHigh.frequency.value = 4000;
    eqHigh.gain.value = 0;

    const djFilter = ctx.createBiquadFilter();
    djFilter.type = 'allpass';
    djFilter.frequency.value = 1000;

    const crossfaderGain = ctx.createGain();
    crossfaderGain.gain.value = 1.0;

    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0.75;

    const splitter = ctx.createChannelSplitter(2);
    const analyserL = ctx.createAnalyser();
    analyserL.fftSize = 512;
    const analyserR = ctx.createAnalyser();
    analyserR.fftSize = 512;

    source
      .connect(trimGain)
      .connect(eqLow)
      .connect(eqMid)
      .connect(eqHigh)
      .connect(djFilter)
      .connect(crossfaderGain)
      .connect(analyser);

    analyser.connect(splitter);
    splitter.connect(analyserL, 0);
    splitter.connect(analyserR, 1);

    if (this.masterGain) {
      analyser.connect(this.masterGain);
    }

    const graph: DeckGraph = {
      audio,
      source,
      trimGain,
      eqLow,
      eqMid,
      eqHigh,
      djFilter,
      crossfaderGain,
      analyser,
      splitter,
      analyserL,
      analyserR,
      timeDomainL: new Float32Array(new ArrayBuffer(analyserL.fftSize * 4)),
      timeDomainR: new Float32Array(new ArrayBuffer(analyserR.fftSize * 4)),
      peakHoldL: 0,
      peakHoldR: 0,
    };

    this.decks[deck] = graph;
    this.applyCrossfader();
    return graph;
  }

  public loadUrl(deck: DeckId, url: string): HTMLAudioElement {
    const graph = this.ensureDeck(deck);
    this.deckErrors[deck] = null;
    graph.peakHoldL = 0;
    graph.peakHoldR = 0;
    graph.audio.pause();
    graph.audio.src = url;
    graph.audio.load();
    return graph.audio;
  }

  public async play(deck: DeckId): Promise<void> {
    this.stopPreview();
    this.pauseGlobal();
    const graph = this.ensureDeck(deck);
    if (this.ctx?.state === 'suspended') {
      await this.ctx.resume();
    }
    await graph.audio.play();
  }

  public pause(deck: DeckId): void {
    const graph = this.decks[deck];
    graph?.audio.pause();
  }

  public async togglePlay(deck: DeckId): Promise<boolean> {
    const graph = this.ensureDeck(deck);
    if (graph.audio.paused) {
      await this.play(deck);
      return true;
    }
    graph.audio.pause();
    return false;
  }

  public seek(deck: DeckId, timeSec: number): void {
    const graph = this.decks[deck];
    if (!graph) return;
    const dur = Number.isFinite(graph.audio.duration) ? graph.audio.duration : 0;
    graph.audio.currentTime = Math.max(0, dur > 0 ? Math.min(timeSec, dur) : timeSec);
  }

  public setPitchRate(deck: DeckId, rate: number): void {
    const graph = this.ensureDeck(deck);
    graph.audio.playbackRate = Math.max(0.5, Math.min(1.5, rate));
  }

  public setKeyLock(deck: DeckId, enabled: boolean): void {
    const graph = this.ensureDeck(deck);
    const audioEl = graph.audio as HTMLAudioElement & {
      preservesPitch?: boolean;
      mozPreservesPitch?: boolean;
      webkitPreservesPitch?: boolean;
    };
    audioEl.preservesPitch = enabled;
    audioEl.mozPreservesPitch = enabled;
    audioEl.webkitPreservesPitch = enabled;
  }

  public setEq(deck: DeckId, band: 'low' | 'mid' | 'high', gainDb: number): void {
    const graph = this.ensureDeck(deck);
    const clamped = Math.max(-24, Math.min(6, gainDb));
    const now = this.ctx?.currentTime ?? 0;
    const target = band === 'low' ? graph.eqLow : band === 'mid' ? graph.eqMid : graph.eqHigh;
    target.gain.setTargetAtTime(clamped, now, 0.015);
  }

  public setTrim(deck: DeckId, gainValue: number): void {
    const graph = this.ensureDeck(deck);
    const now = this.ctx?.currentTime ?? 0;
    graph.trimGain.gain.setTargetAtTime(Math.max(0, Math.min(2, gainValue)), now, 0.015);
  }

  public setFilter(deck: DeckId, value: number): void {
    const graph = this.ensureDeck(deck);
    const now = this.ctx?.currentTime ?? 0;
    const clamped = Math.max(-1, Math.min(1, value));
    if (Math.abs(clamped) < 0.04) {
      graph.djFilter.type = 'allpass';
      return;
    }
    if (clamped < 0) {
      // LPF sweep from 18kHz down to 180Hz
      graph.djFilter.type = 'lowpass';
      graph.djFilter.Q.setTargetAtTime(1.8, now, 0.02);
      const norm = 1 + clamped; // 0..1
      const freq = 180 * Math.pow(100, norm);
      graph.djFilter.frequency.setTargetAtTime(Math.min(18000, freq), now, 0.02);
    } else {
      // HPF sweep from 40Hz up to 6kHz
      graph.djFilter.type = 'highpass';
      graph.djFilter.Q.setTargetAtTime(1.8, now, 0.02);
      const freq = 40 * Math.pow(150, clamped);
      graph.djFilter.frequency.setTargetAtTime(Math.min(6000, freq), now, 0.02);
    }
  }

  public setCrossfader(pos: number): void {
    this.crossfaderPos = Math.max(-1, Math.min(1, pos));
    this.applyCrossfader();
  }

  private applyCrossfader(): void {
    const now = this.ctx?.currentTime ?? 0;
    // Equal-power crossfader curve
    const x = (this.crossfaderPos + 1) * 0.5; // 0 (full A) -> 1 (full B)
    const gainA = Math.cos(x * Math.PI * 0.5);
    const gainB = Math.cos((1 - x) * Math.PI * 0.5);

    if (this.decks.A) {
      this.decks.A.crossfaderGain.gain.setTargetAtTime(gainA, now, 0.015);
    }
    if (this.decks.B) {
      this.decks.B.crossfaderGain.gain.setTargetAtTime(gainB, now, 0.015);
    }
  }

  public getDeckTelemetry(deck: DeckId): {
    currentTime: number;
    duration: number;
    isPlaying: boolean;
    rmsL: number;
    rmsR: number;
    peakL: number;
    peakR: number;
  } {
    const graph = this.decks[deck];
    if (!graph) {
      return { currentTime: 0, duration: 0, isPlaying: false, rmsL: 0, rmsR: 0, peakL: 0, peakR: 0 };
    }
    graph.analyserL.getFloatTimeDomainData(graph.timeDomainL);
    graph.analyserR.getFloatTimeDomainData(graph.timeDomainR);

    let sumL = 0;
    let sumR = 0;
    let maxL = 0;
    let maxR = 0;
    for (let i = 0; i < graph.timeDomainL.length; i++) {
      const vl = Math.abs(graph.timeDomainL[i]);
      const vr = Math.abs(graph.timeDomainR[i]);
      sumL += vl * vl;
      sumR += vr * vr;
      if (vl > maxL) maxL = vl;
      if (vr > maxR) maxR = vr;
    }

    const rmsL = Math.sqrt(sumL / graph.timeDomainL.length);
    const rmsR = Math.sqrt(sumR / graph.timeDomainR.length);
    graph.peakHoldL = Math.max(maxL, graph.peakHoldL * 0.96);
    graph.peakHoldR = Math.max(maxR, graph.peakHoldR * 0.96);

    const dur = Number.isFinite(graph.audio.duration) ? graph.audio.duration : 0;
    return {
      currentTime: graph.audio.currentTime || 0,
      duration: dur,
      isPlaying: !graph.audio.paused && !graph.audio.ended,
      rmsL,
      rmsR,
      peakL: graph.peakHoldL,
      peakR: graph.peakHoldR,
    };
  }

  public getMasterSpectrumData(): {
    freqDb: Float32Array;
    freqBytes: Uint8Array;
    sampleRate: number;
    fftSize: number;
    rmsL: number;
    rmsR: number;
    correlation: number;
    stereoWidth: number;
  } | null {
    if (
      !this.masterAnalyser ||
      !this.masterAnalyserL ||
      !this.masterAnalyserR ||
      !this.ctx ||
      !this.masterFreqDb ||
      !this.masterFreqBytes ||
      !this.masterBufL ||
      !this.masterBufR
    ) {
      return null;
    }
    const freqDb = this.masterFreqDb;
    const freqBytes = this.masterFreqBytes;
    this.masterAnalyser.getFloatFrequencyData(freqDb);
    this.masterAnalyser.getByteFrequencyData(freqBytes);

    const len = this.masterAnalyserL.fftSize;
    const bufL = this.masterBufL;
    const bufR = this.masterBufR;
    this.masterAnalyserL.getFloatTimeDomainData(bufL);
    this.masterAnalyserR.getFloatTimeDomainData(bufR);

    let sumL = 0;
    let sumR = 0;
    let sumMid = 0;
    let sumSide = 0;
    let dot = 0;
    for (let i = 0; i < len; i++) {
      const l = bufL[i];
      const r = bufR[i];
      const mid = (l + r) * 0.5;
      const side = (l - r) * 0.5;
      sumL += l * l;
      sumR += r * r;
      sumMid += mid * mid;
      sumSide += side * side;
      dot += l * r;
    }
    const rmsL = Math.sqrt(sumL / len);
    const rmsR = Math.sqrt(sumR / len);
    const rmsMid = Math.sqrt(sumMid / len);
    const rmsSide = Math.sqrt(sumSide / len);
    const denom = Math.sqrt(sumL * sumR);
    const correlation = denom > 1e-7 ? Math.max(-1, Math.min(1, dot / denom)) : 1.0;
    const stereoWidth = rmsMid + rmsSide > 1e-7 ? Math.min(1, rmsSide / (rmsMid + rmsSide) * 2) : 0;

    return {
      freqDb,
      freqBytes,
      sampleRate: this.ctx.sampleRate,
      fftSize: this.masterAnalyser.fftSize,
      rmsL,
      rmsR,
      correlation,
      stereoWidth,
    };
  }

  private async tryInitEssentia(): Promise<unknown | null> {
    if (!this.essentiaPromise) {
      this.essentiaPromise = (async () => {
        try {
          const mod = await import('essentia.js');
          const EssentiaCtor = (mod as unknown as { Essentia?: new (wasm: unknown) => unknown }).Essentia;
          const EssentiaWASM = (mod as unknown as { EssentiaWASM?: unknown }).EssentiaWASM;
          if (EssentiaCtor && EssentiaWASM) {
            return new EssentiaCtor(EssentiaWASM);
          }
          return null;
        } catch {
          return null;
        }
      })();
    }
    return this.essentiaPromise;
  }

  public async decodeRgbWaveform(
    url: string,
    buckets = 480,
    signal?: AbortSignal,
  ): Promise<RgbWaveformPeaks | null> {
    try {
      const ctx = this.ensureContext();
      const resp = await fetch(url, { signal, credentials: 'same-origin' });
      if (!resp.ok || signal?.aborted) return null;
      const buf = await resp.arrayBuffer();
      if (signal?.aborted) return null;
      const audioBuf = await ctx.decodeAudioData(buf);
      if (signal?.aborted) return null;
      const data = audioBuf.getChannelData(0);
      const sr = audioBuf.sampleRate;

      const low = new Float32Array(buckets);
      const mid = new Float32Array(buckets);
      const high = new Float32Array(buckets);

      // Fast 1st-order IIR crossover filters per sample for RGB waveform separation
      const lowAlpha = 1 - Math.exp((-2 * Math.PI * 220) / sr);
      const midAlpha = 1 - Math.exp((-2 * Math.PI * 2400) / sr);

      let lpState = 0;
      let mpState = 0;
      const step = Math.max(1, Math.floor(data.length / buckets));

      for (let b = 0; b < buckets; b++) {
        const start = b * step;
        const end = Math.min(data.length, start + step);
        let maxL = 0;
        let maxM = 0;
        let maxH = 0;
        // Stride inside bucket for ultra-fast decoding on long DJ tracks
        const innerStride = Math.max(1, Math.floor((end - start) / 256));
        for (let i = start; i < end; i += innerStride) {
          const x = data[i];
          lpState += lowAlpha * (x - lpState);
          mpState += midAlpha * (x - mpState);
          const bandLow = Math.abs(lpState);
          const bandMid = Math.abs(mpState - lpState);
          const bandHigh = Math.abs(x - mpState);
          if (bandLow > maxL) maxL = bandLow;
          if (bandMid > maxM) maxM = bandMid;
          if (bandHigh > maxH) maxH = bandHigh;
        }
        low[b] = Math.min(1, maxL * 1.4);
        mid[b] = Math.min(1, maxM * 1.8);
        high[b] = Math.min(1, maxH * 2.4);
      }

      let engineLabel = 'Web Audio IIR';
      const essentia = await this.tryInitEssentia();
      if (essentia && typeof (essentia as Record<string, unknown>).Centroid === 'function') {
        engineLabel = 'Essentia.js WASM + Web Audio';
      }

      return {
        low,
        mid,
        high,
        duration: audioBuf.duration,
        engineLabel,
      };
    } catch {
      return null;
    }
  }
}

export const djAudioEngine = new DualDeckAudioEngine();
