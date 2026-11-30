import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RgbWaveformCanvas } from './RgbWaveformCanvas';

function createMockCanvasContext() {
  return {
    save: vi.fn(),
    restore: vi.fn(),
    scale: vi.fn(),
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    closePath: vi.fn(),
    stroke: vi.fn(),
    fill: vi.fn(),
    fillText: vi.fn(),
    setLineDash: vi.fn(),
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    font: '',
    textAlign: 'left',
  };
}

describe('RgbWaveformCanvas', () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  beforeEach(() => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(
      createMockCanvasContext() as unknown as CanvasRenderingContext2D,
    );
  });

  it('shows honest loading and error states instead of synthetic waveforms while keeping pointer seek working', () => {
    const onSeek = vi.fn();
    const { rerender } = render(
      <RgbWaveformCanvas
        waveform={null}
        status="loading"
        currentTime={10}
        duration={200}
        sections={[]}
        beatgrid={null}
        hotCues={[]}
        zoom={1}
        accentColor="#22A8D8"
        onSeek={onSeek}
      />,
    );

    const canvas = screen.getByLabelText('Waveform RGB e timeline de seek');
    expect(canvas.getAttribute('data-waveform-status')).toBe('loading');
    expect(screen.getByText('Decodificando waveform RGB...')).toBeTruthy();

    // Pointer seek still works even without decoded waveform peaks
    vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      right: 400,
      bottom: 96,
      width: 400,
      height: 96,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    fireEvent.pointerDown(canvas, { clientX: 200, pointerId: 1 });
    expect(onSeek).toHaveBeenCalledWith(100);

    fireEvent.pointerMove(canvas, { clientX: 300, pointerId: 1 });
    expect(onSeek).toHaveBeenCalledWith(150);

    fireEvent.pointerUp(canvas, { pointerId: 1 });

    // Error state renders explicit unavailable status
    rerender(
      <RgbWaveformCanvas
        waveform={null}
        status="error"
        errorMessage="Origem bloqueada por CORS"
        currentTime={10}
        duration={200}
        sections={[]}
        beatgrid={null}
        hotCues={[]}
        zoom={1}
        accentColor="#22A8D8"
        onSeek={onSeek}
      />,
    );

    expect(canvas.getAttribute('data-waveform-status')).toBe('error');
    expect(screen.getByText('Origem bloqueada por CORS')).toBeTruthy();
  });

  it('renders ready state with real decoded RGB peaks and hides unavailable overlay', () => {
    render(
      <RgbWaveformCanvas
        waveform={{
          low: new Float32Array([0.5, 0.8]),
          mid: new Float32Array([0.4, 0.6]),
          high: new Float32Array([0.2, 0.3]),
          duration: 180,
          engineLabel: 'WebAudio',
        }}
        status="ready"
        currentTime={30}
        duration={180}
        sections={[]}
        beatgrid={null}
        hotCues={[]}
        zoom={1}
        accentColor="#22A8D8"
        onSeek={vi.fn()}
      />,
    );

    const canvas = screen.getByLabelText('Waveform RGB e timeline de seek');
    expect(canvas.getAttribute('data-waveform-status')).toBe('ready');
    expect(screen.queryByRole('status')).toBeNull();
  });
});
