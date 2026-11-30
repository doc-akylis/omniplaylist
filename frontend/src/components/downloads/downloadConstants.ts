import type { Tone } from '../ui/Badge';

export const JOB_STATUS_TONE: Record<string, Tone> = {
  COMPLETED: 'success',
  DOWNLOADING: 'accent',
  CONVERTING: 'info',
  ANALYZING: 'accent',
  PAUSED: 'warning',
  AWAITING_APPROVAL: 'warning',
  FAILED: 'danger',
  CANCELLED: 'neutral',
  QUEUED: 'neutral',
};

export const PERMISSION_TONE: Record<string, Tone> = {
  ALLOWED_FREE: 'success',
  ALLOWED_COMMERCIAL_REQUIRES_APPROVAL: 'warning',
  PREVIEW_ONLY: 'accent',
  STREAMING_ONLY: 'neutral',
  REQUIRES_CREDENTIALS: 'info',
  NOT_DOWNLOADABLE: 'neutral',
  UNAVAILABLE: 'danger',
};

export const CATEGORY_LABEL: Record<string, string> = {
  AUTHORIZED_DOWNLOAD: 'Download Autorizado',
  COMMERCIAL_DELIVERY: 'Entrega Comercial B2B',
  PREVIEW_STREAMING: 'Catálogo & Prévia 30s',
  DISCOVERY: 'Descoberta & Metadados',
};
