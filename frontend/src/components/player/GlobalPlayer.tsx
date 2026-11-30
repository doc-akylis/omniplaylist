import React from 'react';
import { ExpandedPlayerPanel } from './ExpandedPlayerPanel';
import { PersistentPlayerBar } from './PersistentPlayerBar';
import { PlaybackQueuePanel } from './PlaybackQueuePanel';

export const GlobalPlayer: React.FC = () => (
  <>
    <PlaybackQueuePanel />
    <ExpandedPlayerPanel />
    <PersistentPlayerBar />
  </>
);

