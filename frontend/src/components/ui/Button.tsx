import React from 'react';
import { Loader2 } from 'lucide-react';

type ButtonVariant = 'primary' | 'secondary' | 'subtle' | 'ghost' | 'danger' | 'success';
type ButtonSize = 'xs' | 'sm' | 'md';

const VARIANT_CLASS: Record<ButtonVariant, string> = {
  primary:
    'bg-[#22A8D8] text-[#0E1014] border-[#22A8D8] hover:bg-[#38BDF8] hover:border-[#38BDF8] font-semibold',
  secondary:
    'bg-[#1C2028] text-[#EEF1F6] border-[#343D4E] hover:bg-[#232833] hover:border-[#475369]',
  subtle:
    'bg-[#16191F] text-[#A8B2C3] border-[#252B37] hover:bg-[#1C2028] hover:text-[#EEF1F6]',
  ghost:
    'bg-transparent text-[#A8B2C3] border-transparent hover:bg-[#232833] hover:text-[#EEF1F6]',
  danger:
    'bg-[#E05263]/14 text-[#F38A96] border-[#E05263]/35 hover:bg-[#E05263]/22 hover:text-white',
  success:
    'bg-[#2EB872]/14 text-[#6CE0A3] border-[#2EB872]/35 hover:bg-[#2EB872]/22 hover:text-white',
};

const SIZE_CLASS: Record<ButtonSize, string> = {
  xs: 'px-2 py-1 text-[11px] gap-1',
  sm: 'px-2.5 py-1.5 text-xs gap-1.5',
  md: 'px-3.5 py-2 text-xs gap-2',
};

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  leftIcon?: React.ReactNode;
}

export const Button: React.FC<ButtonProps> = ({
  variant = 'secondary',
  size = 'sm',
  loading = false,
  leftIcon,
  disabled,
  className = '',
  children,
  type = 'button',
  ...rest
}) => (
  <button
    type={type}
    disabled={disabled || loading}
    className={`inline-flex items-center justify-center rounded border font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed ${VARIANT_CLASS[variant]} ${SIZE_CLASS[size]} ${className}`}
    {...rest}
  >
    {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" /> : leftIcon}
    {children}
  </button>
);

export interface IconButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'ghost' | 'secondary';
  active?: boolean;
  danger?: boolean;
  size?: 'xs' | 'sm' | 'md';
  label: string;
}

export const IconButton: React.FC<IconButtonProps> = ({
  variant = 'ghost',
  active = false,
  danger = false,
  size = 'sm',
  label,
  className = '',
  children,
  type = 'button',
  ...rest
}) => {
  const pad = size === 'xs' ? 'p-1' : size === 'md' ? 'p-2' : 'p-1.5';
  const tone = active
    ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#38BDF8]'
    : danger
      ? 'bg-transparent border-transparent text-[#A8B2C3] hover:bg-[#E05263]/14 hover:text-[#F38A96]'
      : variant === 'secondary'
        ? 'bg-[#1C2028] border-[#343D4E] text-[#EEF1F6] hover:bg-[#232833] hover:border-[#475369]'
        : 'bg-transparent border-transparent text-[#A8B2C3] hover:bg-[#232833] hover:text-[#EEF1F6]';
  return (
    <button
      type={type}
      aria-label={label}
      title={rest.title || label}
      className={`inline-flex items-center justify-center rounded border transition-colors disabled:opacity-35 disabled:cursor-not-allowed ${pad} ${tone} ${className}`}
      {...rest}
    >
      {children}
    </button>
  );
};
