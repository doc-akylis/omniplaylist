"""Independent in-memory playback queue engine (never mutates persisted library playlists)."""

from __future__ import annotations

import random
import threading
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.core.models import Playlist, PlaylistTrackLink


class RepeatMode(StrEnum):
    """Supported queue repeat policies."""

    OFF = "off"
    ONE = "one"
    ALL = "all"


class DuplicatePolicy(StrEnum):
    """Explicit duplicate handling when inserting track IDs into the queue."""

    ALLOW = "allow"
    DEDUPLICATE = "deduplicate"
    MOVE_TO_POSITION = "move_to_position"


class QueueItem(BaseModel):
    """Unique queue entry decoupling playback order from library track/playlist models."""

    item_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    track_id: int
    added_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    priority: bool = False
    origin: str = "manual"


class QueueSnapshot(BaseModel):
    """Consistent thread-safe snapshot of the playback queue."""

    items: list[QueueItem] = Field(default_factory=list)
    current_index: int | None = None
    current_item: QueueItem | None = None
    shuffle_enabled: bool = False
    repeat_mode: RepeatMode = RepeatMode.OFF
    duplicate_policy: DuplicatePolicy = DuplicatePolicy.ALLOW
    source_playlist_id: int | None = None
    total_items: int = 0


class PlaybackQueue:
    """Thread-safe playback queue isolated from SQLite Playlist / PlaylistTrackLink tables."""

    def __init__(self, duplicate_policy: DuplicatePolicy = DuplicatePolicy.ALLOW):
        self._lock = threading.RLock()
        self._items: list[QueueItem] = []
        self._current_item_id: str | None = None
        self._shuffle_enabled = False
        self._base_order: list[QueueItem] | None = None
        self._repeat_mode = RepeatMode.OFF
        self._duplicate_policy = duplicate_policy
        self._source_playlist_id: int | None = None

    def _current_index_unlocked(self) -> int | None:
        if not self._items or self._current_item_id is None:
            return None
        for idx, item in enumerate(self._items):
            if item.item_id == self._current_item_id:
                return idx
        return None

    def _snapshot_unlocked(self) -> QueueSnapshot:
        cur_idx = self._current_index_unlocked()
        cur_item = self._items[cur_idx].model_copy(deep=True) if cur_idx is not None else None
        return QueueSnapshot(
            items=[it.model_copy(deep=True) for it in self._items],
            current_index=cur_idx,
            current_item=cur_item,
            shuffle_enabled=self._shuffle_enabled,
            repeat_mode=self._repeat_mode,
            duplicate_policy=self._duplicate_policy,
            source_playlist_id=self._source_playlist_id,
            total_items=len(self._items),
        )

    def snapshot(self) -> QueueSnapshot:
        with self._lock:
            return self._snapshot_unlocked()

    def set_duplicate_policy(self, policy: DuplicatePolicy) -> QueueSnapshot:
        with self._lock:
            self._duplicate_policy = policy
            return self._snapshot_unlocked()

    def set_repeat_mode(self, mode: RepeatMode) -> QueueSnapshot:
        with self._lock:
            self._repeat_mode = mode
            return self._snapshot_unlocked()

    def _insert_at_unlocked(
        self,
        track_id: int,
        index: int,
        *,
        priority: bool = False,
        origin: str = "manual",
        duplicate_policy: DuplicatePolicy | None = None,
    ) -> tuple[QueueItem | None, int]:
        policy = duplicate_policy or self._duplicate_policy
        existing_idx = next((i for i, it in enumerate(self._items) if it.track_id == track_id), None)

        if existing_idx is not None:
            if policy == DuplicatePolicy.DEDUPLICATE:
                return None, existing_idx
            if policy == DuplicatePolicy.MOVE_TO_POSITION:
                moved = self._items.pop(existing_idx)
                moved.priority = moved.priority or priority
                clamped = max(0, min(len(self._items), index if index <= existing_idx else index - 1))
                self._items.insert(clamped, moved)
                if self._base_order is not None:
                    self._base_order = [it for it in self._base_order if it.item_id != moved.item_id]
                    self._base_order.insert(min(clamped, len(self._base_order)), moved)
                return moved, clamped

        item = QueueItem(track_id=track_id, priority=priority, origin=origin)
        clamped = max(0, min(len(self._items), index))
        self._items.insert(clamped, item)
        if self._base_order is not None:
            self._base_order.append(item)
        return item, clamped

    def add(
        self,
        track_ids: Iterable[int],
        *,
        origin: str = "manual",
        duplicate_policy: DuplicatePolicy | None = None,
    ) -> QueueSnapshot:
        """Append tracks at the end of the queue while preserving current playing item."""
        with self._lock:
            for tid in track_ids:
                self._insert_at_unlocked(
                    int(tid),
                    len(self._items),
                    priority=False,
                    origin=origin,
                    duplicate_policy=duplicate_policy,
                )
            return self._snapshot_unlocked()

    def play_next(
        self,
        track_id: int,
        *,
        origin: str = "play_next",
        duplicate_policy: DuplicatePolicy | None = None,
    ) -> QueueSnapshot:
        """Insert a track immediately after the current item (or at index 0 if idle/empty)."""
        with self._lock:
            cur_idx = self._current_index_unlocked()
            insert_idx = 0 if cur_idx is None else cur_idx + 1
            self._insert_at_unlocked(
                int(track_id),
                insert_idx,
                priority=False,
                origin=origin,
                duplicate_policy=duplicate_policy,
            )
            return self._snapshot_unlocked()

    def insert_priority(
        self,
        track_id: int,
        *,
        origin: str = "priority",
        duplicate_policy: DuplicatePolicy | None = None,
    ) -> QueueSnapshot:
        """Insert a priority track ahead of normal queued items immediately after current + prior priority items."""
        with self._lock:
            cur_idx = self._current_index_unlocked()
            start = 0 if cur_idx is None else cur_idx + 1
            idx = start
            while idx < len(self._items) and self._items[idx].priority:
                idx += 1
            self._insert_at_unlocked(
                int(track_id),
                idx,
                priority=True,
                origin=origin,
                duplicate_policy=duplicate_policy,
            )
            return self._snapshot_unlocked()

    def play_now(
        self,
        track_id: int,
        *,
        origin: str = "play_now",
    ) -> tuple[QueueItem, QueueSnapshot]:
        """Insert/locate track at current position and mark it active without dropping existing queue items."""
        with self._lock:
            cur_idx = self._current_index_unlocked()
            existing_idx = next((i for i, it in enumerate(self._items) if it.track_id == int(track_id)), None)
            if existing_idx is not None and self._duplicate_policy != DuplicatePolicy.ALLOW:
                item = self._items[existing_idx]
                self._current_item_id = item.item_id
                return item.model_copy(deep=True), self._snapshot_unlocked()

            target_idx = 0 if cur_idx is None else cur_idx + 1
            item = QueueItem(track_id=int(track_id), priority=False, origin=origin)
            self._items.insert(target_idx, item)
            if self._base_order is not None:
                self._base_order.append(item)
            self._current_item_id = item.item_id
            return item.model_copy(deep=True), self._snapshot_unlocked()

    def select_item(self, item_id: str) -> QueueItem | None:
        with self._lock:
            for item in self._items:
                if item.item_id == item_id:
                    self._current_item_id = item_id
                    return item.model_copy(deep=True)
            return None

    def sync_current_track(self, track_id: int) -> QueueItem | None:
        """Align current_item pointer to track_id if present in queue; otherwise insert non-destructively."""
        with self._lock:
            cur_idx = self._current_index_unlocked()
            if cur_idx is not None and self._items[cur_idx].track_id == track_id:
                return self._items[cur_idx].model_copy(deep=True)
            for item in self._items:
                if item.track_id == track_id:
                    self._current_item_id = item.item_id
                    return item.model_copy(deep=True)
            item, _ = self.play_now(track_id, origin="sync")
            return item

    def remove(
        self,
        *,
        item_id: str | None = None,
        track_id: int | None = None,
    ) -> tuple[bool, QueueSnapshot]:
        """Remove an entry by item_id or first matching track_id while keeping current pointer valid."""
        with self._lock:
            target_idx: int | None = None
            for idx, item in enumerate(self._items):
                if item_id is not None and item.item_id == item_id:
                    target_idx = idx
                    break
                if item_id is None and track_id is not None and item.track_id == track_id:
                    target_idx = idx
                    break
            if target_idx is None:
                return False, self._snapshot_unlocked()

            removed = self._items.pop(target_idx)
            if self._base_order is not None:
                self._base_order = [it for it in self._base_order if it.item_id != removed.item_id]

            if removed.item_id == self._current_item_id:
                if not self._items:
                    self._current_item_id = None
                elif target_idx < len(self._items):
                    self._current_item_id = self._items[target_idx].item_id
                else:
                    self._current_item_id = self._items[-1].item_id

            return True, self._snapshot_unlocked()

    def reorder(self, from_index: int, to_index: int) -> QueueSnapshot:
        """Move item from from_index to to_index preserving current_item_id by ID."""
        with self._lock:
            n = len(self._items)
            if n == 0:
                raise IndexError("Fila de reprodução está vazia.")
            if not (0 <= from_index < n) or not (0 <= to_index < n):
                raise IndexError(f"Índices de reordenação fora do intervalo [0, {n - 1}].")
            if from_index == to_index:
                return self._snapshot_unlocked()
            item = self._items.pop(from_index)
            self._items.insert(to_index, item)
            if not self._shuffle_enabled:
                self._base_order = None
            return self._snapshot_unlocked()

    def apply_ordered_track_ids(self, ordered_track_ids: list[int]) -> QueueSnapshot:
        """Reorder existing queue items to follow ordered_track_ids while keeping every item safely."""
        with self._lock:
            if not self._items:
                return self._snapshot_unlocked()
            pools: dict[int, list[QueueItem]] = {}
            for item in self._items:
                pools.setdefault(item.track_id, []).append(item)

            reordered: list[QueueItem] = []
            for tid in ordered_track_ids:
                bucket = pools.get(tid)
                if bucket:
                    reordered.append(bucket.pop(0))
            # Preserve any remaining items so nothing is ever silently dropped
            for item in self._items:
                bucket = pools.get(item.track_id)
                if bucket and item in bucket:
                    bucket.remove(item)
                    reordered.append(item)

            self._items = reordered
            return self._snapshot_unlocked()

    def clear(self) -> QueueSnapshot:
        with self._lock:
            self._items.clear()
            self._base_order = None
            self._current_item_id = None
            self._source_playlist_id = None
            return self._snapshot_unlocked()

    def set_shuffle(self, enabled: bool, *, seed: int | None = None) -> QueueSnapshot:
        """Toggle shuffle while keeping current item anchored first; restores base order when disabled."""
        with self._lock:
            if enabled == self._shuffle_enabled:
                return self._snapshot_unlocked()
            if enabled:
                self._base_order = list(self._items)
                cur_idx = self._current_index_unlocked()
                rng = random.Random(seed)
                if cur_idx is not None:
                    cur = self._items[cur_idx]
                    others = [it for i, it in enumerate(self._items) if i != cur_idx]
                    rng.shuffle(others)
                    self._items = [cur, *others]
                else:
                    shuffled = list(self._items)
                    rng.shuffle(shuffled)
                    self._items = shuffled
                self._shuffle_enabled = True
            else:
                if self._base_order is not None:
                    existing_ids = {it.item_id: it for it in self._items}
                    restored = [existing_ids[it.item_id] for it in self._base_order if it.item_id in existing_ids]
                    restored_ids = {it.item_id for it in restored}
                    for it in self._items:
                        if it.item_id not in restored_ids:
                            restored.append(it)
                    self._items = restored
                    self._base_order = None
                self._shuffle_enabled = False
            return self._snapshot_unlocked()

    def next_item(self, *, force_advance: bool = False) -> QueueItem | None:
        """Advance according to RepeatMode; repeat=one stays on current unless force_advance=True."""
        with self._lock:
            if not self._items:
                return None
            cur_idx = self._current_index_unlocked()
            if cur_idx is None:
                self._current_item_id = self._items[0].item_id
                return self._items[0].model_copy(deep=True)

            if self._repeat_mode == RepeatMode.ONE and not force_advance:
                return self._items[cur_idx].model_copy(deep=True)

            next_idx = cur_idx + 1
            if next_idx < len(self._items):
                self._current_item_id = self._items[next_idx].item_id
                return self._items[next_idx].model_copy(deep=True)

            if self._repeat_mode == RepeatMode.ALL:
                self._current_item_id = self._items[0].item_id
                return self._items[0].model_copy(deep=True)

            return None

    def previous_item(self, *, force_retreat: bool = False) -> QueueItem | None:
        """Step backward according to RepeatMode; repeat=one stays unless force_retreat=True."""
        with self._lock:
            if not self._items:
                return None
            cur_idx = self._current_index_unlocked()
            if cur_idx is None:
                self._current_item_id = self._items[0].item_id
                return self._items[0].model_copy(deep=True)

            if self._repeat_mode == RepeatMode.ONE and not force_retreat:
                return self._items[cur_idx].model_copy(deep=True)

            prev_idx = cur_idx - 1
            if prev_idx >= 0:
                self._current_item_id = self._items[prev_idx].item_id
                return self._items[prev_idx].model_copy(deep=True)

            if self._repeat_mode == RepeatMode.ALL:
                self._current_item_id = self._items[-1].item_id
                return self._items[-1].model_copy(deep=True)

            self._current_item_id = self._items[0].item_id
            return self._items[0].model_copy(deep=True)

    def load_from_playlist(
        self,
        session: Session,
        playlist_id: int,
        *,
        replace: bool = True,
    ) -> QueueSnapshot:
        """Copy tracks from a library Playlist into the independent queue without mutating the playlist."""
        pl = session.get(Playlist, playlist_id)
        if pl is None:
            raise LookupError(f"Playlist '{playlist_id}' não encontrada.")

        links = session.exec(
            select(PlaylistTrackLink)
            .where(PlaylistTrackLink.playlist_id == playlist_id)
            .order_by(PlaylistTrackLink.position.asc())
        ).all()
        track_ids = [int(lnk.track_id) for lnk in links if lnk.track_id is not None]

        with self._lock:
            if replace:
                self._items.clear()
                self._base_order = None
                self._current_item_id = None
                self._shuffle_enabled = False
            self._source_playlist_id = playlist_id
            for tid in track_ids:
                self._insert_at_unlocked(tid, len(self._items), origin=f"playlist:{playlist_id}")
            if replace and self._items:
                self._current_item_id = self._items[0].item_id
            return self._snapshot_unlocked()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "total_items": len(self._items),
                "current_index": self._current_index_unlocked(),
                "shuffle_enabled": self._shuffle_enabled,
                "repeat_mode": self._repeat_mode.value,
                "source_playlist_id": self._source_playlist_id,
            }

