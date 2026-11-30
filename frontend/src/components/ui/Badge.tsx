import React from 'react';

export type Tone = 'neutral' | 'accent' | 'info' | 'success' | 'warning' | 'danger';

const TONE_CLASSES: Record<Tone, string> = {
  neutral: 'bg-[#16191F] text-[#A8B2C3] border-[#2C3342]',
  accent: 'bg-[#22A8D8]/12 text-[#63D2F5] border-[#22A8D8]/35',
  info: 'bg-[#8B9CF4]/12 text-[#B4BFF8] border-[#8B9CF4]/35',
  success: 'bg-[#2EB872]/12 text-[#6CE0A3] border-[#2EB872]/35',
  warning: 'bg-[#D99B26]/14 text-[#F2C464] border-[#D99B26]/35',
  danger: 'bg-[#E05263]/14 text-[#F38A96] border-[#E05263]/35',
};

const DOT_CLASSES: Record<Tone, string> = {
  neutral: 'bg-[#707B8F]',
  accent: 'bg-[#22A8D8]',
  info: 'bg-[#8B9CF4]',
  success: 'bg-[#2EB872]',
  warning: 'bg-[#D99B26]',
  danger: 'bg-[#E05263]',
};

export const Badge: React.FC<{
  tone?: Tone;
  mono?: boolean;
  title?: string;
  className?: string;
  children: React.ReactNode;
}> = ({ tone = 'neutral', mono = true, title, className = '', children }) => (
  <span
    title={title}
    className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] border leading-tight ${
      mono ? 'font-mono-tech' : ''
    } ${TONE_CLASSES[tone]} ${className}`}
  >
    {children}
  </span>
);

export const StatusIndicator: React.FC<{
  tone: Tone;
  label: string;
  pulse?: boolean;
  className?: string;
}> = ({ tone, label, pulse = false, className = '' }) => (
  <span className={`inline-flex items-center gap-1.5 text-[11px] font-mono-tech text-[#A8B2C3] ${className}`}>
    <span className={`w-2 h-2 rounded-full shrink-0 ${DOT_CLASSES[tone]} ${pulse ? 'animate-pulse' : ''}`} />
    <span>{label}</span>
  </span>
);
