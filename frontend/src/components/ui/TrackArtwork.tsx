import React, { useState } from 'react';
import { Music2 } from 'lucide-react';

interface TrackArtworkProps {
  src?: string | null;
  alt: string;
  size?: 'xs' | 'sm' | 'md' | 'lg' | 'xl';
  className?: string;
}

const SIZE_MAP = {
  xs: { box: 'w-7 h-7', icon: 'w-3.5 h-3.5' },
  sm: { box: 'w-9 h-9', icon: 'w-4 h-4' },
  md: { box: 'w-11 h-11', icon: 'w-4 h-4' },
  lg: { box: 'w-16 h-16', icon: 'w-6 h-6' },
  xl: { box: 'w-28 h-28', icon: 'w-9 h-9' },
};

export const TrackArtwork: React.FC<TrackArtworkProps> = ({
  src,
  alt,
  size = 'md',
  className = '',
}) => {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const { box, icon } = SIZE_MAP[size];
  const validSrc = src && src !== failedSrc ? src : null;

  if (!validSrc) {
    return (
      <div
        aria-label={alt}
        className={`${box} rounded border border-[#252B37] bg-[#16191F] flex items-center justify-center shrink-0 text-[#707B8F] ${className}`}
      >
        <Music2 className={icon} />
      </div>
    );
  }

  return (
    <img
      src={validSrc}
      alt={alt}
      loading="lazy"
      onError={() => setFailedSrc(validSrc)}
      className={`${box} rounded object-cover border border-[#252B37] bg-[#16191F] shrink-0 ${className}`}
    />
  );
};
