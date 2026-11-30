import React from 'react';
import { Pause, Play, RotateCcw, ShieldAlert, XCircle } from 'lucide-react';
import type { AcquisitionRecordItem, DownloadJob } from '../../types/music';
import { Badge } from '../ui/Badge';
import { Button } from '../ui/Button';
import { JOB_STATUS_TONE } from './downloadConstants';

interface DownloadJobsPanelProps {
  jobs: DownloadJob[];
  records: AcquisitionRecordItem[];
  busy: boolean;
  onApproveJob: (jobId: number) => void;
  onJobAction: (id: number, action: 'cancel' | 'pause' | 'resume' | 'retry') => void;
}

export const DownloadJobsPanel: React.FC<DownloadJobsPanelProps> = ({
  jobs,
  records,
  busy,
  onApproveJob,
  onJobAction,
}) => (
  <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
    <div className="xl:col-span-8 studio-panel p-4 flex flex-col gap-3">
      <div className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
        Fila Persistente & Controle de Aquisições ({jobs.length})
      </div>
      {jobs.length === 0 ? (
        <div className="text-xs text-[#6E798C] py-6 text-center">
          Nenhum job na fila ainda. Pesquise uma música acima para iniciar a descoberta e aquisição automática.
        </div>
      ) : (
        <div className="space-y-2.5 max-h-[460px] overflow-y-auto pr-1">
          {jobs.map((job) => {
            let logs: string[] = [];
            try {
              logs = JSON.parse(job.logs_json || '[]');
            } catch {
              logs = [];
            }
            const pct = Math.round((job.progress || 0) * 100);
            return (
              <div key={job.id} className="studio-inset p-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="text-xs font-semibold text-[#EEF1F6]">
                      #{job.id} • {job.source_label || `Track #${job.track_id}`}
                    </div>
                    <div className="text-[10px] font-mono-tech text-[#9BA6B8]">
                      Fonte: {job.provider} • Perfil: {job.profile} • Etapa: {job.current_stage}
                      {job.license_info ? ` • Licença: ${job.license_info}` : ''}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <Badge tone={JOB_STATUS_TONE[job.status] || 'neutral'}>{job.status}</Badge>
                    {job.status === 'AWAITING_APPROVAL' && (
                      <Button
                        variant="primary"
                        size="xs"
                        disabled={busy}
                        onClick={() => onApproveJob(job.id)}
                        leftIcon={<ShieldAlert className="w-3.5 h-3.5" />}
                      >
                        Aprovar Comercial
                        {job.estimated_cost_label ? ` (${job.estimated_cost_label})` : ''}
                      </Button>
                    )}
                    {job.status === 'DOWNLOADING' && (
                      <button
                        type="button"
                        onClick={() => onJobAction(job.id, 'pause')}
                        aria-label={`Pausar job #${job.id}`}
                        className="p-1 rounded bg-[#1C2028] border border-[#282E3A] text-[#FBBF24]"
                        title="Pausar"
                      >
                        <Pause className="w-3.5 h-3.5" />
                      </button>
                    )}
                    {job.status === 'PAUSED' && (
                      <button
                        type="button"
                        onClick={() => onJobAction(job.id, 'resume')}
                        aria-label={`Retomar job #${job.id}`}
                        className="p-1 rounded bg-[#1C2028] border border-[#282E3A] text-[#4ADE80]"
                        title="Retomar"
                      >
                        <Play className="w-3.5 h-3.5" />
                      </button>
                    )}
                    {['QUEUED', 'DOWNLOADING', 'PAUSED', 'CONVERTING'].includes(job.status) && (
                      <button
                        type="button"
                        onClick={() => onJobAction(job.id, 'cancel')}
                        aria-label={`Cancelar job #${job.id}`}
                        className="p-1 rounded bg-[#1C2028] border border-[#282E3A] text-[#F87171]"
                        title="Cancelar"
                      >
                        <XCircle className="w-3.5 h-3.5" />
                      </button>
                    )}
                    {['FAILED', 'CANCELLED'].includes(job.status) && (
                      <button
                        type="button"
                        onClick={() => onJobAction(job.id, 'retry')}
                        aria-label={`Repetir job #${job.id}`}
                        className="p-1 rounded bg-[#1C2028] border border-[#282E3A] text-[#58C4EA]"
                        title="Retry"
                      >
                        <RotateCcw className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                </div>

                <div className="space-y-1">
                  <div className="h-1.5 bg-[#1C2028] rounded overflow-hidden">
                    <div
                      className={`h-full transition-all ${
                        job.status === 'FAILED' ? 'bg-[#EF4444]' : 'bg-[#22A8D8]'
                      }`}
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                  <div className="flex justify-between text-[10px] font-mono-tech text-[#6E798C]">
                    <span>{pct}%</span>
                    <span>
                      {job.file_sha256 ? `SHA-256: ${job.file_sha256.slice(0, 12)}...` : ''}
                      {job.speed_bps ? ` • ${(job.speed_bps / 1024).toFixed(1)} KB/s` : ''}
                    </span>
                  </div>
                </div>

                {job.error_message && (
                  <div className="text-[11px] text-[#FCA5A5] bg-[#EF4444]/10 border border-[#EF4444]/30 rounded px-2 py-1">
                    {job.error_message}
                  </div>
                )}

                {logs.length > 0 && (
                  <details className="text-[10px] font-mono-tech text-[#9BA6B8]">
                    <summary className="cursor-pointer hover:text-[#EEF1F6]">
                      Logs ({logs.length})
                    </summary>
                    <div className="mt-1 space-y-0.5 pl-2 border-l border-[#282E3A]">
                      {logs.slice(-6).map((l, idx) => (
                        <div key={idx}>{l}</div>
                      ))}
                    </div>
                  </details>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>

    <div className="xl:col-span-4 studio-panel p-4 flex flex-col gap-2.5">
      <div className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
        Histórico de Decisão & Proveniência ({records.length})
      </div>
      {records.length === 0 ? (
        <div className="text-xs text-[#6E798C] py-6 text-center">
          Nenhuma decisão registrada ainda.
        </div>
      ) : (
        <div className="space-y-2 max-h-[460px] overflow-y-auto pr-1 text-[11px]">
          {records.map((rec) => {
            let summary: { query?: string; reason?: string } = {};
            if (rec.comparison_summary_json) {
              try {
                summary = JSON.parse(rec.comparison_summary_json);
              } catch {
                summary = {};
              }
            }
            return (
              <div key={rec.id} className="studio-inset p-2.5 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-[#EEF1F6] truncate">
                    {summary.query || `Job #${rec.download_job_id ?? rec.id}`}
                  </span>
                  <span className="font-mono-tech text-[10px] text-[#58C4EA]">{rec.status}</span>
                </div>
                <div className="text-[10px] font-mono-tech text-[#9BA6B8]">
                  {rec.provider_id} • {rec.acquisition_mode}
                  {rec.was_paid ? ' • Pago' : ''}
                  {rec.file_sha256 ? ` • ${rec.file_sha256.slice(0, 10)}...` : ''}
                </div>
                {(summary.reason || rec.error_message) && (
                  <div className="text-[#C5CDD9]">{summary.reason || rec.error_message}</div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  </div>
);
