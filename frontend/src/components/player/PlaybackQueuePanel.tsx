import React from 'react';
import {
  ArrowDown,
  ArrowUp,
  ListMusic,
  Play,
  Repeat,
  Repeat1,
  Shuffle,
  Trash2,
  X,
} from 'lucide-react';
import { usePlayer } from '../../context/playerContextValue';

export const PlaybackQueuePanel: React.FC = () => {
  const {
    queue,
    previousTracks,
    upcomingTracks,
    currentTrack,
    queueOpen,
    setQueueOpen,
    playNowInQueue,
    removeFromQueue,
    reorderQueue,
    toggleShuffle,
    cycleRepeatMode,
    clearQueue,
  } = usePlayer();

  if (!queueOpen) return null;

  const findIndexByItemId = (itemId: string) =>
    queue.items.findIndex((item) => item.item_id === itemId);

  return (
    <aside
      aria-label="Fila de reprodução global"
      className="fixed right-3 bottom-24 z-50 w-[360px] max-w-[calc(100vw-1.5rem)] max-h-[70vh] studio-panel-elevated shadow-2xl flex flex-col overflow-hidden"
    >
      <div className="px-3.5 py-2.5 border-b border-[#242C3D] bg-[#0E1118] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <ListMusic className="w-4 h-4 text-cyan-400 shrink-0" />
          <div className="truncate">
            <div className="text-xs font-bold text-white uppercase tracking-wide">Fila Global</div>
            <div className="text-[10px] font-mono-tech text-slate-400">
              {queue.total_items} {queue.total_items === 1 ? 'faixa' : 'faixas'} • backend
            </div>
          </div>
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => void toggleShuffle()}
            aria-label="Alternar aleatório na fila"
            className={`p-1.5 rounded border text-xs ${
              queue.shuffle_enabled
                ? 'bg-cyan-500/20 border-cyan-500/40 text-cyan-300'
                : 'bg-[#0B0D12] border-[#1E2634] text-slate-400 hover:text-white'
            }`}
          >
            <Shuffle className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => void cycleRepeatMode()}
            aria-label="Alternar repetição na fila"
            className={`p-1.5 rounded border text-xs ${
              queue.repeat_mode !== 'off'
                ? 'bg-cyan-500/20 border-cyan-500/40 text-cyan-300'
                : 'bg-[#0B0D12] border-[#1E2634] text-slate-400 hover:text-white'
            }`}
          >
            {queue.repeat_mode === 'one' ? (
              <Repeat1 className="w-3.5 h-3.5" />
            ) : (
              <Repeat className="w-3.5 h-3.5" />
            )}
          </button>
          <button
            type="button"
            onClick={() => void clearQueue()}
            disabled={queue.total_items === 0}
            aria-label="Limpar fila"
            title="Limpar fila"
            className="p-1.5 rounded bg-[#0B0D12] border border-[#1E2634] text-slate-400 hover:text-rose-300 disabled:opacity-40"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setQueueOpen(false)}
            aria-label="Fechar painel da fila"
            className="p-1.5 rounded hover:bg-[#1A202C] text-slate-400 hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      <div className="p-3 overflow-y-auto space-y-3 text-xs flex-1">
        {queue.total_items === 0 ? (
          <div className="py-8 text-center text-slate-500">
            A fila do backend está vazia. Adicione faixas da Biblioteca, Playlists ou Busca.
          </div>
        ) : (
          <>
            {queue.current_item && (
              <div className="space-y-1">
                <div className="text-[10px] font-mono-tech uppercase text-cyan-400">Tocando Agora</div>
                <div className="p-2 rounded bg-cyan-500/10 border border-cyan-500/35 flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-semibold text-white truncate">
                      {currentTrack?.title || `Faixa #${queue.current_item.track_id}`}
                    </div>
                    <div className="text-[11px] text-slate-400 truncate">
                      {currentTrack?.artist || 'Biblioteca OmniPlaylist'}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void removeFromQueue(queue.current_item!.item_id)}
                    aria-label="Remover item atual da fila"
                    className="p-1 text-slate-400 hover:text-rose-300"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            )}

            {upcomingTracks.length > 0 && (
              <div className="space-y-1">
                <div className="text-[10px] font-mono-tech uppercase text-slate-400">
                  Próximas ({upcomingTracks.length})
                </div>
                <div className="space-y-1">
                  {upcomingTracks.map((item) => {
                    const globalIdx = findIndexByItemId(item.item_id);
                    return (
                      <div
                        key={item.item_id}
                        className="p-2 rounded bg-[#0B0D12] border border-[#1A202C] flex items-center justify-between gap-2 hover:border-[#2B354A]"
                      >
                        <button
                          type="button"
                          onClick={() => void playNowInQueue(item.track_id)}
                          className="flex items-center gap-2 min-w-0 flex-1 text-left group"
                        >
                          <Play className="w-3 h-3 text-slate-500 group-hover:text-cyan-400 shrink-0" />
                          <div className="min-w-0">
                            <div className="font-medium text-slate-200 group-hover:text-white truncate">
                              {item.track?.title || `Faixa #${item.track_id}`}
                            </div>
                            <div className="text-[10px] text-slate-500 truncate">
                              {item.track?.artist || (item.priority ? 'Prioridade' : 'Na fila')}
                            </div>
                          </div>
                        </button>
                        <div className="flex items-center gap-0.5 shrink-0">
                          <button
                            type="button"
                            disabled={globalIdx <= 0}
                            onClick={() => void reorderQueue(globalIdx, globalIdx - 1)}
                            aria-label="Mover faixa para cima"
                            className="p-1 text-slate-400 hover:text-white disabled:opacity-30"
                          >
                            <ArrowUp className="w-3 h-3" />
                          </button>
                          <button
                            type="button"
                            disabled={globalIdx < 0 || globalIdx >= queue.items.length - 1}
                            onClick={() => void reorderQueue(globalIdx, globalIdx + 1)}
                            aria-label="Mover faixa para baixo"
                            className="p-1 text-slate-400 hover:text-white disabled:opacity-30"
                          >
                            <ArrowDown className="w-3 h-3" />
                          </button>
                          <button
                            type="button"
                            onClick={() => void removeFromQueue(item.item_id)}
                            aria-label="Remover item da fila"
                            className="p-1 text-slate-400 hover:text-rose-300"
                          >
                            <Trash2 className="w-3 h-3" />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {previousTracks.length > 0 && (
              <div className="space-y-1">
                <div className="text-[10px] font-mono-tech uppercase text-slate-500">
                  Anteriores na Fila ({previousTracks.length})
                </div>
                <div className="space-y-1">
                  {previousTracks.map((item) => (
                    <div
                      key={item.item_id}
                      className="p-2 rounded bg-[#0B0D12]/70 border border-[#151A24] flex items-center justify-between gap-2 opacity-80"
                    >
                      <button
                        type="button"
                        onClick={() => void playNowInQueue(item.track_id)}
                        className="min-w-0 flex-1 text-left"
                      >
                        <div className="text-slate-300 truncate">
                          {item.track?.title || `Faixa #${item.track_id}`}
                        </div>
                        <div className="text-[10px] text-slate-500 truncate">
                          {item.track?.artist || 'Anterior'}
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={() => void removeFromQueue(item.item_id)}
                        aria-label="Remover faixa anterior da fila"
                        className="p-1 text-slate-500 hover:text-rose-300"
                      >
                        <Trash2 className="w-3 h-3" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
};

