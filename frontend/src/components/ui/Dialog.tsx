import React, { useEffect } from 'react';
import { X } from 'lucide-react';
import { IconButton } from './Button';

interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  ariaLabel?: string;
  closeLabel?: string;
  icon?: React.ReactNode;
  maxWidthClass?: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
}

export const Dialog: React.FC<DialogProps> = ({
  open,
  onClose,
  title,
  subtitle,
  ariaLabel,
  closeLabel,
  icon,
  maxWidthClass = 'max-w-2xl',
  children,
  footer,
}) => {
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={ariaLabel || title}
      onClick={onClose}
      className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className={`w-full ${maxWidthClass} max-h-[88vh] studio-panel-elevated flex flex-col overflow-hidden shadow-2xl`}
      >
        <div className="px-4 py-3 border-b border-[#252B37] bg-[#16191F] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            {icon && <span className="text-[#22A8D8] shrink-0">{icon}</span>}
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-[#EEF1F6] truncate">{title}</h2>
              {subtitle && <p className="text-[11px] text-[#707B8F] truncate">{subtitle}</p>}
            </div>
          </div>
          <IconButton label={closeLabel || `Fechar ${title}`} onClick={onClose}>
            <X className="w-4 h-4" />
          </IconButton>
        </div>

        <div className="p-4 overflow-y-auto flex-1">{children}</div>

        {footer && (
          <div className="px-4 py-2.5 border-t border-[#252B37] bg-[#16191F] flex items-center justify-end gap-2">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
};
