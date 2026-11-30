import { describe, expect, it } from 'vitest';
import {
  computeSixBandEnergies,
  computeWindowedSpectrumDb,
  fftRadix2InPlace,
  getWindowCoefficients,
  isPowerOfTwo,
} from './fft';

describe('DSP Windowing & Radix-2 FFT', () => {
  it('computes accurate Hann and Blackman window weights and coherent gains', () => {
    const hann = getWindowCoefficients(1024, 'hann');
    const blackman = getWindowCoefficients(1024, 'blackman');

    expect(hann.weights).toHaveLength(1024);
    expect(hann.weights[0]).toBeCloseTo(0, 5);
    expect(hann.weights[1023]).toBeCloseTo(0, 5);
    expect(hann.weights[512]).toBeCloseTo(1, 3);
    expect(hann.coherentGain).toBeCloseTo(0.5, 2);

    expect(blackman.weights).toHaveLength(1024);
    expect(blackman.weights[0]).toBeCloseTo(0, 5);
    expect(blackman.weights[1023]).toBeCloseTo(0, 5);
    expect(blackman.weights[512]).toBeCloseTo(1, 3);
    expect(blackman.coherentGain).toBeCloseTo(0.42, 2);
  });

  it('detects power-of-two sizes and rejects invalid FFT sizes', () => {
    expect(isPowerOfTwo(1024)).toBe(true);
    expect(isPowerOfTwo(4096)).toBe(true);
    expect(isPowerOfTwo(1000)).toBe(false);
    expect(isPowerOfTwo(1)).toBe(false);

    expect(() => fftRadix2InPlace(new Float32Array(12), new Float32Array(12))).toThrow();
  });

  it('maps a full-scale sine wave to ~0 dBFS at the exact frequency bin under both Hann and Blackman', () => {
    const sampleRate = 48000;
    const fftSize = 2048;
    const targetBin = 43; // ~1007.8 Hz
    const freqHz = (targetBin * sampleRate) / fftSize;

    const pcm = new Float32Array(fftSize);
    for (let i = 0; i < fftSize; i++) {
      pcm[i] = Math.sin((2 * Math.PI * freqHz * i) / sampleRate);
    }

    const hannDb = computeWindowedSpectrumDb(pcm, 'hann');
    const blackmanDb = computeWindowedSpectrumDb(pcm, 'blackman');

    expect(hannDb).toHaveLength(fftSize / 2);
    expect(blackmanDb).toHaveLength(fftSize / 2);

    // Peak bin should be calibrated near 0 dBFS
    expect(hannDb[targetBin]).toBeGreaterThan(-1.0);
    expect(hannDb[targetBin]).toBeLessThan(0.5);
    expect(blackmanDb[targetBin]).toBeGreaterThan(-1.0);
    expect(blackmanDb[targetBin]).toBeLessThan(0.5);

    // Distant bins should be deep in the noise floor
    expect(hannDb[300]).toBeLessThan(-65);
    expect(blackmanDb[300]).toBeLessThan(-70);
  });

  it('concentrates 6-band energy into the matching frequency band', () => {
    const sampleRate = 48000;
    const fftSize = 2048;
    const pcm = new Float32Array(fftSize);
    // 120 Hz tone -> Grave (60-250 Hz)
    for (let i = 0; i < fftSize; i++) {
      pcm[i] = Math.sin((2 * Math.PI * 120 * i) / sampleRate);
    }

    const db = computeWindowedSpectrumDb(pcm, 'blackman');
    const bands = computeSixBandEnergies(db, sampleRate, fftSize);
    expect(bands).toHaveLength(6);

    const sorted = [...bands].sort((a, b) => b.db - a.db);
    expect(sorted[0].id).toBe('bass');
    expect(sorted[0].normalized).toBeGreaterThan(0.7);
    expect(bands.find((b) => b.id === 'treble')!.normalized).toBeLessThan(0.2);
  });
});
