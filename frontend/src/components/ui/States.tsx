import React from 'react';
import { AlertTriangle, CheckCircle2, Info, Loader2, X } from 'lucide-react';
import { Button } from './Button';

export const LoadingState: React.FC<{ label?: string; className?: string }> = ({
  label = 'Carregando...',
  className = '',
}) => (
  <div className={`flex items-center justify-center gap-2 py-8 text-xs text-[#A8B2C3] ${className}`}>
    <Loader2 className="w-4 h-4 animate-spin text-[#22A8D8]" />
    <span>{label}</span>
  </div>
);

export const EmptyState: React.FC<{
  icon?: React.ReactNode;
  title: string;
  description?: string;
  action?: React.ReactNode;
  className?: string;
}> = ({ icon, title, description, action, className = '' }) => (
  <div className={`flex flex-col items-center justify-center text-center py-10 px-4 gap-2 ${className}`}>
    {icon && <div className="text-[#707B8F]">{icon}</div>}
    <div className="text-xs font-semibold text-[#EEF1F6]">{title}</div>
    {description && <p className="text-xs text-[#707B8F] max-w-md">{description}</p>}
    {action && <div className="pt-1">{action}</div>}
  </div>
);

export const ErrorState: React.FC<{
  message: string;
  onRetry?: () => void;
  className?: string;
}> = ({ message, onRetry, className = '' }) => (
  <div
    role="alert"
    className={`rounded-md border border-[#E05263]/35 bg-[#E05263]/10 px-3 py-2.5 text-xs text-[#F38A96] flex items-center justify-between gap-3 ${className}`}
  >
    <div className="flex items-center gap-2 min-w-0">
      <AlertTriangle className="w-4 h-4 shrink-0 text-[#E05263]" />
      <span className="break-words">{message}</span>
    </div>
    {onRetry && (
      <Button variant="danger" size="xs" onClick={onRetry}>
        Tentar novamente
      </Button>
    )}
  </div>
);

export const ToastBanner: React.FC<{
  tone?: 'info' | 'success' | 'warning' | 'danger';
  message: string;
  onDismiss?: () => void;
}> = ({ tone = 'info', message, onDismiss }) => {
  const styles = {
    info: 'border-l-[#22A8D8] text-[#B7E6F7] bg-[#16191F] border-[#252B37]',
    success: 'border-l-[#2EB872] text-[#A2EDC5] bg-[#16191F] border-[#252B37]',
    warning: 'border-l-[#D99B26] text-[#F5D692] bg-[#16191F] border-[#252B37]',
    danger: 'border-l-[#E05263] text-[#F38A96] bg-[#1F1519] border-[#E05263]/35',
  }[tone];

  const Icon = tone === 'success' ? CheckCircle2 : tone === 'danger' || tone === 'warning' ? AlertTriangle : Info;

  return (
    <div
      role={tone === 'danger' ? 'alert' : 'status'}
      className={`rounded border border-l-2 px-3 py-2 text-xs flex items-center justify-between gap-2 ${styles}`}
    >
      <div className="flex items-center gap-2 min-w-0">
        <Icon className="w-3.5 h-3.5 shrink-0" />
        <span className="break-words">{message}</span>
      </div>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dispensar aviso"
          className="text-[#707B8F] hover:text-[#EEF1F6] shrink-0"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      )}
    </div>
  );
};
