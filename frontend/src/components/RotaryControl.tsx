import React, { useRef } from 'react';

interface RotaryControlProps {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  defaultValue?: number;
  unit?: string;
  accent?: string;
  onChange: (val: number) => void;
}

export const RotaryControl: React.FC<RotaryControlProps> = ({
  label,
  value,
  min,
  max,
  step = 0.5,
  defaultValue = 0,
  unit = '',
  accent = '#22A8D8',
  onChange,
}) => {
  const dragRef = useRef<{ pointerId: number; y: number; val: number } | null>(null);

  const range = Math.max(0.0001, max - min);
  const norm = Math.max(0, Math.min(1, (value - min) / range));
  const angleDeg = -135 + norm * 270;

  const clampAndEmit = (nextRaw: number) => {
    const clamped = Math.max(min, Math.min(max, nextRaw));
    onChange(Number(clamped.toFixed(2)));
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    dragRef.current = { pointerId: e.pointerId, y: e.clientY, val: value };
    if (typeof e.currentTarget.setPointerCapture === 'function') {
      try {
        e.currentTarget.setPointerCapture(e.pointerId);
      } catch {
        // Ignore in synthetic environments
      }
    }
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragRef.current || dragRef.current.pointerId !== e.pointerId) return;
    const dy = dragRef.current.y - e.clientY;
    clampAndEmit(dragRef.current.val + (dy / 120) * range);
  };

  const handlePointerEnd = (e: React.PointerEvent<HTMLDivElement>) => {
    if (dragRef.current && dragRef.current.pointerId === e.pointerId) {
      dragRef.current = null;
      if (typeof e.currentTarget.releasePointerCapture === 'function') {
        try {
          e.currentTarget.releasePointerCapture(e.pointerId);
        } catch {
          // Ignore
        }
      }
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const delta = e.shiftKey ? step * 4 : step;
    if (e.key === 'ArrowUp' || e.key === 'ArrowRight') {
      e.preventDefault();
      clampAndEmit(value + delta);
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') {
      e.preventDefault();
      clampAndEmit(value - delta);
    } else if (e.key === 'Home') {
      e.preventDefault();
      clampAndEmit(min);
    } else if (e.key === 'End') {
      e.preventDefault();
      clampAndEmit(max);
    } else if (e.key === 'Backspace' || e.key === 'Delete') {
      e.preventDefault();
      clampAndEmit(defaultValue);
    }
  };

  return (
    <div className="flex flex-col items-center gap-1 select-none">
      <div
        role="slider"
        tabIndex={0}
        aria-label={label}
        aria-valuemin={min}
        aria-valuemax={max}
        aria-valuenow={value}
        aria-valuetext={`${value.toFixed(1)}${unit}`}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerEnd}
        onPointerCancel={handlePointerEnd}
        onKeyDown={handleKeyDown}
        onDoubleClick={() => clampAndEmit(defaultValue)}
        title="Arraste verticalmente ou use as setas • Duplo clique para resetar"
        className="relative w-10 h-10 rounded-full bg-[#0D0F13] border border-[#2D3443] flex items-center justify-center cursor-ns-resize touch-none hover:border-[#49556B] transition-colors"
      >
        <div
          className="w-7 h-7 rounded-full bg-[#1C2028] border border-[#343C4C] relative"
          style={{ transform: `rotate(${angleDeg}deg)` }}
        >
          <span
            className="absolute left-1/2 top-0.5 -translate-x-1/2 w-1 h-2.5 rounded-full"
            style={{ backgroundColor: accent }}
          />
        </div>
      </div>
      <span className="text-[10px] font-semibold tracking-wider text-[#9BA6B8] uppercase">
        {label}
      </span>
      <span className="text-[10px] font-mono-tech text-[#EEF1F6]">
        {value > 0 && unit === 'dB' ? `+${value.toFixed(1)}` : value.toFixed(1)}
        {unit}
      </span>
    </div>
  );
};
