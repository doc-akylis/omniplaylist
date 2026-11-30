import React, { useEffect, useState } from 'react';
import { Compass, DownloadCloud, RefreshCw, Settings2, X } from 'lucide-react';
import { apiClient } from '../api/client';
import { djAudioEngine } from '../audio/djAudioEngine';
import { DownloadDiscoveryTab } from '../components/downloads/DownloadDiscoveryTab';
import { DownloadJobsPanel } from '../components/downloads/DownloadJobsPanel';
import { DownloadManualTab } from '../components/downloads/DownloadManualTab';
import { DownloadProvidersTab } from '../components/downloads/DownloadProvidersTab';
import { Button } from '../components/ui/Button';
import { Tabs } from '../components/ui/Tabs';
import { useOptionalPlayer } from '../context/playerContextValue';
import type {
  AcquisitionRecordItem,
  AudioProfile,
  CandidateSourcePayload,
  DiscoverySearchResponse,
  DownloadJob,
  GroupedRecording,
  MusicSourceInfo,
  UnifiedTrack,
  UpgradeCheckResult,
} from '../types/music';

interface DownloadStudioViewProps {
  tracks: UnifiedTrack[];
  wsLastEvent: Record<string, unknown> | null;
  onRefreshTracks: () => void;
}

type DownloadTab = 'discovery' | 'providers' | 'manual';

export const DownloadStudioView: React.FC<DownloadStudioViewProps> = ({
  tracks,
  wsLastEvent,
  onRefreshTracks,
}) => {
  const [activeTab, setActiveTab] = useState<DownloadTab>('discovery');
  const player = useOptionalPlayer();

  // Shared Studio State
  const [profiles, setProfiles] = useState<AudioProfile[]>([]);
  const [jobs, setJobs] = useState<DownloadJob[]>([]);
  const [records, setRecords] = useState<AcquisitionRecordItem[]>([]);
  const [sources, setSources] = useState<MusicSourceInfo[]>([]);
  const [credentialKeys, setCredentialKeys] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  // Discovery Tab
  const [searchQuery, setSearchQuery] = useState('');
  const [searchType, setSearchType] = useState('track');
  const [onlyDownloadable, setOnlyDownloadable] = useState(false);
  const [acqMode, setAcqMode] = useState<string>('ASK_BEFORE_PAID');
  const [acqProfile, setAcqProfile] = useState<string>('ORIGINAL');
  const [discoveryRes, setDiscoveryRes] = useState<DiscoverySearchResponse | null>(null);
  const [searching, setSearching] = useState(false);
  const [activePreviewUrl, setActivePreviewUrl] = useState<string | null>(null);
  const [activePreviewLabel, setActivePreviewLabel] = useState<string | null>(null);

  // Providers Tab
  const [credInputs, setCredInputs] = useState<Record<string, string>>({});
  const [healthResults, setHealthResults] = useState<Record<string, string>>({});

  // Manual Conversion Tab
  const [selectedTrackId, setSelectedTrackId] = useState<string>('');
  const [profile, setProfile] = useState<string>('FLAC_ARCHIVE');
  const [targetSr, setTargetSr] = useState<string>('');
  const [sourceUrl, setSourceUrl] = useState<string>('');
  const [localSourcePath, setLocalSourcePath] = useState<string>('');
  const [title, setTitle] = useState<string>('');
  const [artist, setArtist] = useState<string>('');
  const [codec, setCodec] = useState<string>('flac');
  const [bitrateKbps, setBitrateKbps] = useState<string>('');
  const [originCls, setOriginCls] = useState<string>('LOSSLESS_SOURCE');
  const [isPreview, setIsPreview] = useState<boolean>(false);
  const [allowOverride, setAllowOverride] = useState<boolean>(false);
  const [upgradeCheck, setUpgradeCheck] = useState<UpgradeCheckResult | null>(null);

  const loadData = async () => {
    const [pRes, jRes, sRes, rRes] = await Promise.all([
      apiClient.getAudioProfiles(),
      apiClient.getDownloadJobs(),
      apiClient.getMusicSources(),
      apiClient.getAcquisitionRecords(25),
    ]);
    setProfiles(pRes.profiles || []);
    setJobs(jRes.jobs || []);
    setSources(sRes.providers || []);
    setCredentialKeys(sRes.credential_keys || []);
    setRecords(rRes.records || []);
  };

  useEffect(() => {
    void loadData();
    return () => {
      djAudioEngine.stopPreview();
    };
  }, []);

  useEffect(() => {
    if (wsLastEvent?.type === 'download_job_update') {
      void apiClient.getDownloadJobs().then((res) => setJobs(res.jobs || []));
      void apiClient.getAcquisitionRecords(25).then((res) => setRecords(res.records || []));
      const jobObj = wsLastEvent.job as { status?: string } | undefined;
      if (jobObj?.status === 'COMPLETED') {
        onRefreshTracks();
      }
    }
  }, [wsLastEvent, onRefreshTracks]);

  const handleTogglePreview = async (url: string, label: string) => {
    if (activePreviewUrl === url) {
      djAudioEngine.stopPreview();
      setActivePreviewUrl(null);
      setActivePreviewLabel(null);
      return;
    }

    if (player?.isPlaying) {
      await player.pause();
    }

    setActivePreviewUrl(url);
    setActivePreviewLabel(label);
    try {
      await djAudioEngine.playPreview(url, {
        onEnded: () => {
          setActivePreviewUrl((cur) => (cur === url ? null : cur));
          setActivePreviewLabel(null);
        },
        onStop: () => {
          setActivePreviewUrl((cur) => (cur === url ? null : cur));
          setActivePreviewLabel(null);
        },
        onError: () => {
          setActivePreviewUrl((cur) => (cur === url ? null : cur));
          setActivePreviewLabel(null);
          setFeedback(`Não foi possível reproduzir a prévia "${label}".`);
        },
      });
    } catch {
      setActivePreviewUrl(null);
      setActivePreviewLabel(null);
      setFeedback(`Não foi possível reproduzir a prévia "${label}".`);
    }
  };

  const handleStopPreview = () => {
    djAudioEngine.stopPreview();
    setActivePreviewUrl(null);
    setActivePreviewLabel(null);
  };

  const runDiscoverySearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    setSearching(true);
    setFeedback(null);
    try {
      const res = await apiClient.discoverySearch({
        query: searchQuery.trim(),
        search_type: searchType,
        only_downloadable: onlyDownloadable,
        limit_per_provider: 8,
      });
      setDiscoveryRes(res);
    } catch (err) {
      setFeedback(`Erro na pesquisa multi-fonte: ${(err as Error).message}`);
    } finally {
      setSearching(false);
    }
  };

  const triggerGroupAcquisition = async (
    group: GroupedRecording,
    preferredProviderId?: string,
    preferredSourceItemId?: string,
  ) => {
    setBusy(true);
    setFeedback(null);
    try {
      const res = await apiClient.acquireAuto({
        query: `${group.artist} ${group.title}`,
        mode: preferredProviderId ? 'MANUAL_SOURCE_SELECTION' : acqMode,
        profile: acqProfile,
        preferred_provider_id: preferredProviderId || null,
        preferred_source_item_id: preferredSourceItemId || null,
        group_payload: group as unknown as Record<string, unknown>,
      });
      setFeedback(
        res.job
          ? `Job #${res.job.id}: ${res.status} — ${res.reason}`
          : `${res.status}: ${res.reason}`,
      );
      await loadData();
    } catch (err) {
      setFeedback(`Erro ao adquirir faixa: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const approveCommercialJob = async (jobId: number) => {
    setBusy(true);
    setFeedback(null);
    try {
      const res = await apiClient.approveAcquisitionJob(jobId);
      setFeedback(`Job comercial #${res.job.id} aprovado e iniciado.`);
      await loadData();
    } catch (err) {
      setFeedback(`Erro ao aprovar job: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const toggleSource = async (providerId: string, enabled: boolean) => {
    await apiClient.updateMusicSource(providerId, { enabled });
    await loadData();
  };

  const testSourceConnection = async (providerId: string) => {
    setHealthResults((prev) => ({ ...prev, [providerId]: 'Testando...' }));
    try {
      const res = await apiClient.healthCheckMusicSource(providerId);
      setHealthResults((prev) => ({
        ...prev,
        [providerId]: `${res.status.toUpperCase()} (${res.latency_ms ?? 0}ms): ${res.detail}`,
      }));
      await loadData();
    } catch (err) {
      setHealthResults((prev) => ({
        ...prev,
        [providerId]: `ERRO: ${(err as Error).message}`,
      }));
    }
  };

  const handleSaveCredentials = async (e: React.FormEvent) => {
    e.preventDefault();
    const nonEmpty: Record<string, string> = {};
    for (const [k, v] of Object.entries(credInputs)) {
      if (v.trim()) nonEmpty[k] = v.trim();
    }
    if (Object.keys(nonEmpty).length === 0) {
      setFeedback('Preencha ao menos uma chave para salvar no arquivo .env.');
      return;
    }
    setBusy(true);
    try {
      const res = await apiClient.saveSourceCredentials(nonEmpty);
      setSources(res.providers || []);
      setCredInputs({});
      setFeedback(`Credenciais atualizadas com segurança no .env: ${res.updated_keys.join(', ')}`);
    } catch (err) {
      setFeedback(`Erro ao salvar credenciais: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleSelectTrack = (tidStr: string) => {
    setSelectedTrackId(tidStr);
    const t = tracks.find((x) => String(x.id) === tidStr);
    if (t) {
      setTitle(t.title);
      setArtist(t.artist);
      if (t.local_path && !localSourcePath) {
        setLocalSourcePath(t.local_path);
      }
    }
  };

  const buildManualCandidate = (): CandidateSourcePayload => ({
    provider: localSourcePath ? 'local_conversion' : 'authorized_url',
    source_url: sourceUrl.trim() || null,
    local_source_path: localSourcePath.trim() || null,
    title: title.trim() || 'Faixa Sem Título',
    artist: artist.trim() || 'Artista Desconhecido',
    codec: codec.trim() || null,
    bitrate_kbps: bitrateKbps ? Number(bitrateKbps) : null,
    is_preview: isPreview,
    origin_classification: originCls,
    verified_source: true,
  });

  const runUpgradeCheck = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const res = await apiClient.checkUpgrade(
        selectedTrackId ? Number(selectedTrackId) : null,
        buildManualCandidate(),
        profile,
      );
      setUpgradeCheck(res);
    } catch (err) {
      setFeedback(`Erro ao avaliar upgrade: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const handleManualEnqueue = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setFeedback(null);
    try {
      const job = await apiClient.enqueueDownloadJob({
        track_id: selectedTrackId ? Number(selectedTrackId) : null,
        candidate: buildManualCandidate(),
        profile,
        target_sample_rate_hz: targetSr ? Number(targetSr) : null,
        allow_downgrade_or_same: allowOverride,
      });
      setFeedback(`Job manual #${job.id} criado (${job.status} • ${job.upgrade_decision || ''})`);
      await loadData();
    } catch (err) {
      setFeedback(`Erro ao enfileirar: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const jobAction = async (id: number, action: 'cancel' | 'pause' | 'resume' | 'retry') => {
    if (action === 'cancel') await apiClient.cancelDownloadJob(id);
    else if (action === 'pause') await apiClient.pauseDownloadJob(id);
    else if (action === 'resume') await apiClient.resumeDownloadJob(id);
    else await apiClient.retryDownloadJob(id);
    await loadData();
  };

  return (
    <div className="flex flex-col gap-3">
      {/* Tabs & Refresh Bar */}
      <div className="studio-panel p-3 flex flex-wrap items-center justify-between gap-2">
        <Tabs<DownloadTab>
          value={activeTab}
          onChange={setActiveTab}
          items={[
            {
              id: 'discovery',
              label: 'Descoberta & Aquisição',
              icon: <Compass className="w-3.5 h-3.5" />,
            },
            {
              id: 'providers',
              label: 'Fontes & Credenciais',
              count: sources.length,
              icon: <Settings2 className="w-3.5 h-3.5" />,
            },
            {
              id: 'manual',
              label: 'URL / Local Manual',
              icon: <DownloadCloud className="w-3.5 h-3.5" />,
            },
          ]}
        />

        <Button
          variant="secondary"
          size="xs"
          onClick={() => void loadData()}
          leftIcon={<RefreshCw className="w-3.5 h-3.5" />}
        >
          Atualizar
        </Button>
      </div>

      {feedback && (
        <div className="studio-panel px-3 py-2 text-xs font-mono-tech text-[#8BD9F4] border-l-2 border-l-[#22A8D8] flex items-center justify-between gap-2">
          <span>{feedback}</span>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            aria-label="Fechar aviso"
            className="text-[#9BA6B8] hover:text-[#EEF1F6]"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {activeTab === 'discovery' && (
        <DownloadDiscoveryTab
          searchQuery={searchQuery}
          onSearchQueryChange={setSearchQuery}
          searchType={searchType}
          onSearchTypeChange={setSearchType}
          onlyDownloadable={onlyDownloadable}
          onOnlyDownloadableChange={setOnlyDownloadable}
          acqMode={acqMode}
          onAcqModeChange={setAcqMode}
          acqProfile={acqProfile}
          onAcqProfileChange={setAcqProfile}
          profiles={profiles}
          searching={searching}
          busy={busy}
          discoveryRes={discoveryRes}
          activePreviewUrl={activePreviewUrl}
          activePreviewLabel={activePreviewLabel}
          onSearchSubmit={(e) => void runDiscoverySearch(e)}
          onTogglePreview={(url, label) => void handleTogglePreview(url, label)}
          onStopPreview={handleStopPreview}
          onAcquireGroup={(g, pid, sid) => void triggerGroupAcquisition(g, pid, sid)}
        />
      )}

      {activeTab === 'providers' && (
        <DownloadProvidersTab
          sources={sources}
          credentialKeys={credentialKeys}
          credInputs={credInputs}
          healthResults={healthResults}
          busy={busy}
          onToggleSource={(pid, en) => void toggleSource(pid, en)}
          onTestConnection={(pid) => void testSourceConnection(pid)}
          onCredInputChange={(k, v) => setCredInputs((prev) => ({ ...prev, [k]: v }))}
          onSaveCredentials={(e) => void handleSaveCredentials(e)}
        />
      )}

      {activeTab === 'manual' && (
        <DownloadManualTab
          tracks={tracks}
          profiles={profiles}
          selectedTrackId={selectedTrackId}
          onSelectTrack={handleSelectTrack}
          title={title}
          onTitleChange={setTitle}
          artist={artist}
          onArtistChange={setArtist}
          sourceUrl={sourceUrl}
          onSourceUrlChange={setSourceUrl}
          localSourcePath={localSourcePath}
          onLocalSourcePathChange={setLocalSourcePath}
          profile={profile}
          onProfileChange={setProfile}
          targetSr={targetSr}
          onTargetSrChange={setTargetSr}
          codec={codec}
          onCodecChange={setCodec}
          bitrateKbps={bitrateKbps}
          onBitrateKbpsChange={setBitrateKbps}
          originCls={originCls}
          onOriginClsChange={setOriginCls}
          isPreview={isPreview}
          onIsPreviewChange={setIsPreview}
          allowOverride={allowOverride}
          onAllowOverrideChange={setAllowOverride}
          upgradeCheck={upgradeCheck}
          busy={busy}
          onRunUpgradeCheck={() => void runUpgradeCheck()}
          onManualEnqueue={(e) => void handleManualEnqueue(e)}
        />
      )}

      <DownloadJobsPanel
        jobs={jobs}
        records={records}
        busy={busy}
        onApproveJob={(id) => void approveCommercialJob(id)}
        onJobAction={(id, action) => void jobAction(id, action)}
      />
    </div>
  );
};
