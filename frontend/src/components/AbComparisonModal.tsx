import React from 'react';
import { GitCompare } from 'lucide-react';
import type { AbComparisonResponse } from '../types/music';
import { Dialog } from './ui/Dialog';

interface AbComparisonModalProps {
  data: AbComparisonResponse | null;
  onClose: () => void;
}

export const AbComparisonModal: React.FC<AbComparisonModalProps> = ({ data, onClose }) => {
  const fields: Array<[string, string]> = [
    ['Codec', 'codec'],
    ['Bitrate (kbps)', 'bitrate_kbps'],
    ['Sample Rate (Hz)', 'sample_rate_hz'],
    ['Bit Depth', 'bit_depth'],
    ['LUFS Integrado', 'integrated_lufs'],
    ['True Peak (dBFS)', 'true_peak_dbfs'],
    ['Dynamic Range (dB)', 'dynamic_range_db'],
    ['Corte Espectral (Hz)', 'spectral_cutoff_hz'],
    ['Clipping', 'clipping_count'],
    ['Proveniência', 'source_classification'],
    ['Upscale Status', 'upscale_status'],
    ['Car Audio Score', 'car_audio_score'],
  ];

  return (
    <Dialog
      open={Boolean(data)}
      onClose={onClose}
      title="Comparação Técnica A/B de Versões"
      icon={<GitCompare className="w-4 h-4 text-[#22A8D8]" />}
      maxWidthClass="max-w-3xl"
    >
      {data && (
        <div className="space-y-3 text-xs">
          <div className="bg-[#22A8D8]/10 border border-[#22A8D8]/30 rounded px-3 py-2 text-[#8BD9F4]">
            {data.summary}
          </div>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="border-b border-[#282E3A] text-[10px] font-mono-tech text-[#9BA6B8] uppercase">
                  <th className="py-2 px-2">Métrica</th>
                  <th className="py-2 px-2 text-[#58C4EA]">
                    Versão A: {String(data.version_a.title)}
                    {data.recommended_track_id === data.version_a.track_id ? ' ★' : ''}
                  </th>
                  <th className="py-2 px-2 text-[#FBBF24]">
                    Versão B: {String(data.version_b.title)}
                    {data.recommended_track_id === data.version_b.track_id ? ' ★' : ''}
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1D222D] font-mono-tech">
                {fields.map(([label, key]) => (
                  <tr key={key}>
                    <td className="py-1.5 px-2 text-[#9BA6B8] font-sans">{label}</td>
                    <td className="py-1.5 px-2 text-[#EEF1F6]">
                      {String(data.version_a[key] ?? '—')}
                    </td>
                    <td className="py-1.5 px-2 text-[#EEF1F6]">
                      {String(data.version_b[key] ?? '—')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {data.differences.length > 0 && (
            <div className="studio-inset p-3 space-y-1">
              <div className="text-[10px] font-mono-tech text-[#6E798C] uppercase">
                Diferenças Detectadas
              </div>
              {data.differences.map((d, idx) => (
                <div key={idx} className="text-[11px] text-[#C5CDD9]">
                  • {d}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </Dialog>
  );
};
