/**
 * Real-time DSP Windowing (Hann / Blackman) and in-place Radix-2 Cooley-Tukey FFT.
 * Produces calibrated dBFS magnitude bins with exact coherent-gain normalization.
 */

export type DspWindowType = 'hann' | 'blackman';

export interface WindowCoefficients {
  weights: Float32Array;
  coherentGain: number;
}

export interface SixBandSpec {
  id: string;
  label: string;
  range: string;
  minHz: number;
  maxHz: number;
  color: string;
}

export const SIX_BAND_SPECS: readonly SixBandSpec[] = [
  { id: 'sub', label: 'Subgrave', range: '20–60 Hz', minHz: 20, maxHz: 60, color: '#2EB872' },
  { id: 'bass', label: 'Grave', range: '60–250 Hz', minHz: 60, maxHz: 250, color: '#22A8D8' },
  { id: 'lowmid', label: 'Médio-Grave', range: '250–500 Hz', minHz: 250, maxHz: 500, color: '#38BDF8' },
  { id: 'mid', label: 'Médio', range: '500–2k Hz', minHz: 500, maxHz: 2000, color: '#818CF8' },
  { id: 'highmid', label: 'Médio-Agudo', range: '2–6 kHz', minHz: 2000, maxHz: 6000, color: '#D99B26' },
  { id: 'treble', label: 'Agudo', range: '6–20 kHz', minHz: 6000, maxHz: 20000, color: '#E05263' },
];

const WINDOW_CACHE = new Map<string, WindowCoefficients>();

export function getWindowCoefficients(size: number, type: DspWindowType): WindowCoefficients {
  const key = `${type}:${size}`;
  const cached = WINDOW_CACHE.get(key);
  if (cached) return cached;

  const weights = new Float32Array(size);
  const denom = Math.max(1, size - 1);
  let sum = 0;

  if (type === 'hann') {
    for (let n = 0; n < size; n++) {
      const w = 0.5 * (1 - Math.cos((2 * Math.PI * n) / denom));
      weights[n] = w;
      sum += w;
    }
  } else {
    // Exact 3-term Blackman window (a0=0.42, a1=0.5, a2=0.08)
    for (let n = 0; n < size; n++) {
      const phase = (2 * Math.PI * n) / denom;
      const w = 0.42 - 0.5 * Math.cos(phase) + 0.08 * Math.cos(2 * phase);
      weights[n] = w;
      sum += w;
    }
  }

  const coeff: WindowCoefficients = {
    weights,
    coherentGain: sum / size,
  };
  WINDOW_CACHE.set(key, coeff);
  return coeff;
}

export function isPowerOfTwo(n: number): boolean {
  return n >= 2 && (n & (n - 1)) === 0;
}

/**
 * In-place iterative Radix-2 Cooley-Tukey FFT on real/imag Float32Arrays.
 */
export function fftRadix2InPlace(real: Float32Array, imag: Float32Array): void {
  const n = real.length;
  if (!isPowerOfTwo(n) || imag.length !== n) {
    throw new Error(`FFT size must be a power of 2 (got ${n})`);
  }

  // Bit-reversal permutation
  let j = 0;
  for (let i = 1; i < n; i++) {
    let bit = n >> 1;
    while (j & bit) {
      j ^= bit;
      bit >>= 1;
    }
    j ^= bit;
    if (i < j) {
      const tr = real[i];
      real[i] = real[j];
      real[j] = tr;
      const ti = imag[i];
      imag[i] = imag[j];
      imag[j] = ti;
    }
  }

  // Cooley-Tukey butterflies
  for (let len = 2; len <= n; len <<= 1) {
    const half = len >> 1;
    const angleStep = (-2 * Math.PI) / len;
    const wStepR = Math.cos(angleStep);
    const wStepI = Math.sin(angleStep);

    for (let start = 0; start < n; start += len) {
      let wr = 1;
      let wi = 0;
      for (let k = 0; k < half; k++) {
        const evenIdx = start + k;
        const oddIdx = evenIdx + half;
        const or = real[oddIdx] * wr - imag[oddIdx] * wi;
        const oi = real[oddIdx] * wi + imag[oddIdx] * wr;

        real[oddIdx] = real[evenIdx] - or;
        imag[oddIdx] = imag[evenIdx] - oi;
        real[evenIdx] += or;
        imag[evenIdx] += oi;

        const nextWr = wr * wStepR - wi * wStepI;
        wi = wr * wStepI + wi * wStepR;
        wr = nextWr;
      }
    }
  }
}

/**
 * Apply real Hann or Blackman window to time-domain PCM samples and compute one-sided dBFS spectrum.
 * Uses exact coherent-gain amplitude compensation: a full-scale sine wave maps to ~0 dBFS.
 */
export function computeWindowedSpectrumDb(
  samples: Float32Array,
  windowType: DspWindowType,
  outDb?: Float32Array,
  minDb = -100,
): Float32Array {
  // Clamp to largest power of 2 <= samples.length (up to 4096 for crisp 60fps performance)
  let n = 1;
  while (n * 2 <= samples.length && n * 2 <= 4096) {
    n *= 2;
  }
  const offset = samples.length - n;
  const { weights, coherentGain } = getWindowCoefficients(n, windowType);

  const real = new Float32Array(n);
  const imag = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    real[i] = samples[offset + i] * weights[i];
  }

  fftRadix2InPlace(real, imag);

  const bins = n >> 1;
  const db = outDb && outDb.length === bins ? outDb : new Float32Array(bins);
  // One-sided peak magnitude normalization: (2 / (N * coherentGain)) * |X[k]|
  const scale = 2 / (n * Math.max(1e-6, coherentGain));
  const dcScale = 1 / (n * Math.max(1e-6, coherentGain));

  for (let k = 0; k < bins; k++) {
    const mag = Math.hypot(real[k], imag[k]) * (k === 0 ? dcScale : scale);
    const valDb = mag > 1e-9 ? 20 * Math.log10(mag) : minDb;
    db[k] = Math.max(minDb, Math.min(0, valDb));
  }

  return db;
}

export interface SixBandEnergy {
  id: string;
  label: string;
  range: string;
  color: string;
  db: number;
  normalized: number; // 0..1 relative to [-96, 0] dBFS
}

export function computeSixBandEnergies(
  freqDb: Float32Array,
  sampleRate: number,
  fftSize: number,
  minDb = -96,
): SixBandEnergy[] {
  const binHz = sampleRate / Math.max(2, fftSize);
  return SIX_BAND_SPECS.map((band) => {
    const startBin = Math.max(1, Math.floor(band.minHz / binHz));
    const endBin = Math.min(freqDb.length - 1, Math.ceil(band.maxHz / binHz));
    if (endBin < startBin) {
      return { ...band, db: minDb, normalized: 0 };
    }
    // Power-average linear energy across bins inside the band
    let powerSum = 0;
    const count = endBin - startBin + 1;
    for (let k = startBin; k <= endBin; k++) {
      const linear = Math.pow(10, Math.max(minDb, freqDb[k]) / 10);
      powerSum += linear;
    }
    const avgPower = powerSum / count;
    const db = avgPower > 1e-12 ? Math.max(minDb, Math.min(0, 10 * Math.log10(avgPower))) : minDb;
    const normalized = Math.max(0, Math.min(1, (db - minDb) / (0 - minDb)));
    return {
      id: band.id,
      label: band.label,
      range: band.range,
      color: band.color,
      db,
      normalized,
    };
  });
}
