import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { Button } from '../components/ui/Button';
import { ErrorState, LoadingState } from '../components/ui/States';
import type { QualityDashboardData } from '../types/music';

interface QualityDashboardViewProps {
  onNavigateToFilteredLibrary: (filterKey: string) => void;
}

export const QualityDashboardView: React.FC<QualityDashboardViewProps> = ({
  onNavigateToFilteredLibrary,
}) => {
  const [data, setData] = useState<QualityDashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [batchMsg, setBatchMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadDashboard = async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.getQualityDashboard();
      setData(res);
    } catch (err) {
      setErrorMsg((err as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    void apiClient
      .getQualityDashboard()
      .then((res) => {
        if (!cancelled) {
          setData(res);
          setErrorMsg(null);
        }
      })
      .catch((err) => {
        if (!cancelled) setErrorMsg((err as Error).message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const runBatchQuality = async () => {
    setBatchMsg('Iniciando análise de qualidade em lote...');
    try {
      const res = await apiClient.analyzeLibraryQuality(false);
      setBatchMsg(res.message);
    } catch (err) {
      setBatchMsg(`Erro: ${(err as Error).message}`);
    }
  };

  const renderDistBars = (title: string, dist: Record<string, number>, barColor: string) => {
    const entries = Object.entries(dist);
    const maxVal = Math.max(1, ...entries.map(([, v]) => v));
    return (
      <div className="studio-panel p-3.5 flex flex-col gap-2.5">
        <div className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide inline-flex items-center gap-1.5">
          <BarChart3 className="w-3.5 h-3.5 text-[#22A8D8]" /> {title}
        </div>
        {entries.length === 0 ? (
          <div className="text-xs text-[#6E798C]">Sem dados analisados.</div>
        ) : (
          <div className="space-y-1.5">
            {entries.map(([k, v]) => (
              <div key={k} className="space-y-0.5 text-xs">
                <div className="flex justify-between font-mono-tech text-[11px]">
                  <span className="text-[#C5CDD9]">{k}</span>
                  <span className="text-[#EEF1F6]">{v}</span>
                </div>
                <div className="h-2 bg-[#0D0F13] rounded overflow-hidden border border-[#242A36]">
                  <div
                    className="h-full rounded"
                    style={{
                      width: `${Math.round((v / maxVal) * 100)}%`,
                      backgroundColor: barColor,
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="studio-panel p-3.5 flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-[#9BA6B8]">
          Visão agregada real do acervo. Clique em qualquer indicador para abrir as faixas filtradas na Biblioteca.
        </p>

        <div className="flex items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            leftIcon={<ShieldCheck className="w-3.5 h-3.5" />}
            onClick={() => void runBatchQuality()}
          >
            Analisar Acervo
          </Button>
          <Button
            variant="secondary"
            size="sm"
            leftIcon={<RefreshCw className="w-3.5 h-3.5" />}
            onClick={() => void loadDashboard()}
          >
            Atualizar
          </Button>
        </div>
      </div>

      {batchMsg && (
        <div className="studio-panel px-3 py-2 text-xs font-mono-tech text-[#8BD9F4] border-l-2 border-l-[#22A8D8]">
          {batchMsg}
        </div>
      )}

      {errorMsg && <ErrorState message={errorMsg} onRetry={() => void loadDashboard()} />}

      {loading && !data ? (
        <LoadingState label="Carregando métricas reais do acervo..." />
      ) : data ? (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5">
            {[
              { label: 'Total de Músicas', val: data.total_tracks, filter: 'ALL', color: 'text-[#EEF1F6]' },
              { label: 'Arquivos Completos', val: data.complete_files, filter: 'COMPLETE', color: 'text-[#4ADE80]' },
              { label: 'Previews (30s)', val: data.previews, filter: 'PREVIEW', color: 'text-[#FBBF24]' },
              { label: 'Lossless Source', val: data.lossless_source, filter: 'LOSSLESS_SOURCE', color: 'text-[#58C4EA]' },
              { label: 'Lossy Source', val: data.lossy_source, filter: 'LOSSY_SOURCE', color: 'text-[#9BA6B8]' },
              { label: 'Origem Desconhecida', val: data.unknown_source, filter: 'UNKNOWN_SOURCE', color: 'text-[#9BA6B8]' },
              { label: 'Fake Upscale Suspeito', val: data.suspected_fake_upscale, filter: 'FAKE_UPSCALE', color: 'text-[#F87171]' },
              { label: 'Corrompidos', val: data.corrupted, filter: 'CORRUPTED', color: 'text-[#F87171]' },
              { label: 'Com Clipping', val: data.clipping, filter: 'CLIPPING', color: 'text-[#FBBF24]' },
              { label: 'True Peak Crítico', val: data.critical_true_peak, filter: 'CRITICAL_PEAK', color: 'text-[#FB923C]' },
              { label: 'Sem Análise', val: data.unanalyzed, filter: 'UNANALYZED', color: 'text-[#C5CDD9]' },
              { label: 'Upgrades Disponíveis', val: data.upgrades_available, filter: 'UPGRADE_AVAILABLE', color: 'text-[#8B9CF4]' },
            ].map((card) => (
              <button
                key={card.label}
                type="button"
                onClick={() => onNavigateToFilteredLibrary(card.filter)}
                className="studio-panel p-3 text-left hover:border-[#22A8D8]/50 transition-colors flex flex-col justify-between gap-1.5"
              >
                <span className="text-[10px] font-mono-tech text-[#9BA6B8] uppercase">
                  {card.label}
                </span>
                <span className={`text-xl font-mono-tech font-bold ${card.color}`}>{card.val}</span>
              </button>
            ))}
          </div>

          <div className="studio-panel p-3.5 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              {data.suspected_fake_upscale > 0 || data.corrupted > 0 ? (
                <ShieldAlert className="w-5 h-5 text-[#F59E0B]" />
              ) : (
                <CheckCircle2 className="w-5 h-5 text-[#22C55E]" />
              )}
              <div className="text-xs">
                <span className="text-[#9BA6B8]">Score Médio Car Audio Intelligence: </span>
                <span className="font-mono-tech font-bold text-[#EEF1F6] text-sm">
                  {data.avg_car_audio_score !== null
                    ? `${data.avg_car_audio_score} / 100`
                    : 'Aguardando análise'}
                </span>
              </div>
            </div>
            <div className="text-[11px] text-[#9BA6B8] inline-flex items-center gap-1.5">
              <AlertTriangle className="w-3.5 h-3.5 text-[#6E798C]" />
              Ausentes no disco:{' '}
              <strong className="font-mono-tech text-[#EEF1F6]">{data.missing_files}</strong>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
            {renderDistBars('Distribuição de Codecs', data.codec_distribution, '#22A8D8')}
            {renderDistBars('Distribuição de Bitrate', data.bitrate_distribution, '#22C55E')}
            {renderDistBars('Sample Rates', data.sample_rate_distribution, '#8B9CF4')}
            {renderDistBars('Status Car Audio', data.car_audio_status_distribution, '#F59E0B')}
          </div>
        </>
      ) : null}
    </div>
  );
};
