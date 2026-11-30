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
      className="fixed right-3 bottom-[84px] z-50 w-[360px] max-w-[calc(100vw-1.5rem)] max-h-[70vh] studio-panel-elevated shadow-2xl flex flex-col overflow-hidden"
    >
      <div className="px-3.5 py-2.5 border-b border-[#282E3A] bg-[#14171D] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <ListMusic className="w-4 h-4 text-[#22A8D8] shrink-0" />
          <div className="truncate">
            <div className="text-xs font-semibold text-[#EEF1F6] uppercase tracking-wide">
              Fila Global
            </div>
            <div className="text-[10px] font-mono-tech text-[#9BA6B8]">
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
                ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#58C4EA]'
                : 'bg-[#1C2028] border-[#282E3A] text-[#9BA6B8] hover:text-[#EEF1F6]'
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
                ? 'bg-[#22A8D8]/16 border-[#22A8D8]/45 text-[#58C4EA]'
                : 'bg-[#1C2028] border-[#282E3A] text-[#9BA6B8] hover:text-[#EEF1F6]'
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
            className="p-1.5 rounded bg-[#1C2028] border border-[#282E3A] text-[#9BA6B8] hover:text-[#FCA5A5] disabled:opacity-40"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setQueueOpen(false)}
            aria-label="Fechar painel da fila"
            className="p-1.5 rounded hover:bg-[#232833] text-[#9BA6B8] hover:text-[#EEF1F6]"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      <div className="p-3 overflow-y-auto space-y-3 text-xs flex-1">
        {queue.total_items === 0 ? (
          <div className="py-8 text-center text-[#6E798C]">
            A fila do backend está vazia. Adicione faixas da Biblioteca, Playlists ou Busca.
          </div>
        ) : (
          <>
            {queue.current_item && (
              <div className="space-y-1">
                <div className="text-[10px] font-mono-tech uppercase text-[#58C4EA]">
                  Tocando Agora
                </div>
                <div className="p-2 rounded bg-[#22A8D8]/10 border border-[#22A8D8]/35 flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-semibold text-[#EEF1F6] truncate">
                      {currentTrack?.title || `Faixa #${queue.current_item.track_id}`}
                    </div>
                    <div className="text-[11px] text-[#9BA6B8] truncate">
                      {currentTrack?.artist || 'Biblioteca OmniPlaylist'}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void removeFromQueue(queue.current_item!.item_id)}
                    aria-label="Remover item atual da fila"
                    className="p-1 text-[#9BA6B8] hover:text-[#FCA5A5]"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            )}

            {upcomingTracks.length > 0 && (
              <div className="space-y-1">
                <div className="text-[10px] font-mono-tech uppercase text-[#9BA6B8]">
                  Próximas ({upcomingTracks.length})
                </div>
                <div className="space-y-1">
                  {upcomingTracks.map((item) => {
                    const globalIdx = findIndexByItemId(item.item_id);
                    return (
                      <div
                        key={item.item_id}
                        className="p-2 rounded bg-[#0D0F13] border border-[#242A36] flex items-center justify-between gap-2 hover:border-[#343C4C]"
                      >
                        <button
                          type="button"
                          onClick={() => void playNowInQueue(item.track_id)}
                          className="flex items-center gap-2 min-w-0 flex-1 text-left group"
                        >
                          <Play className="w-3 h-3 text-[#6E798C] group-hover:text-[#22A8D8] shrink-0" />
                          <div className="min-w-0">
                            <div className="font-medium text-[#C5CDD9] group-hover:text-[#EEF1F6] truncate">
                              {item.track?.title || `Faixa #${item.track_id}`}
                            </div>
                            <div className="text-[10px] text-[#6E798C] truncate">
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
                            className="p-1 text-[#9BA6B8] hover:text-[#EEF1F6] disabled:opacity-30"
                          >
                            <ArrowUp className="w-3 h-3" />
                          </button>
                          <button
                            type="button"
                            disabled={globalIdx < 0 || globalIdx >= queue.items.length - 1}
                            onClick={() => void reorderQueue(globalIdx, globalIdx + 1)}
                            aria-label="Mover faixa para baixo"
                            className="p-1 text-[#9BA6B8] hover:text-[#EEF1F6] disabled:opacity-30"
                          >
                            <ArrowDown className="w-3 h-3" />
                          </button>
                          <button
                            type="button"
                            onClick={() => void removeFromQueue(item.item_id)}
                            aria-label="Remover item da fila"
                            className="p-1 text-[#9BA6B8] hover:text-[#FCA5A5]"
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
                <div className="text-[10px] font-mono-tech uppercase text-[#6E798C]">
                  Anteriores na Fila ({previousTracks.length})
                </div>
                <div className="space-y-1">
                  {previousTracks.map((item) => (
                    <div
                      key={item.item_id}
                      className="p-2 rounded bg-[#0D0F13]/70 border border-[#1E232E] flex items-center justify-between gap-2 opacity-80"
                    >
                      <button
                        type="button"
                        onClick={() => void playNowInQueue(item.track_id)}
                        className="min-w-0 flex-1 text-left"
                      >
                        <div className="text-[#C5CDD9] truncate">
                          {item.track?.title || `Faixa #${item.track_id}`}
                        </div>
                        <div className="text-[10px] text-[#6E798C] truncate">
                          {item.track?.artist || 'Anterior'}
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={() => void removeFromQueue(item.item_id)}
                        aria-label="Remover faixa anterior da fila"
                        className="p-1 text-[#6E798C] hover:text-[#FCA5A5]"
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
