from pathlib import Path

from app.config import get_settings
from app.core.models import UnifiedTrack
from app.providers.base import BaseMusicProvider


class AmazonMusicProvider(BaseMusicProvider):
    """Amazon Music integration placeholder — never fabricates mock catalog tracks."""

    provider_name: str = "amazon"

    def __init__(self):
        self.settings = get_settings()
        self.cookies_file = Path(self.settings.AMAZON_MUSIC_COOKIES_FILE)
        self.is_authenticated = False

    async def authenticate(self) -> bool:
        """Check presence of stored session cookies."""
        if self.cookies_file.exists():
            self.is_authenticated = True
            return True
        self.is_authenticated = False
        return False

    async def search_tracks(self, query: str, limit: int = 20) -> list[UnifiedTrack]:
        """Return empty list until an authorized Amazon Music integration is configured."""
        return []

    async def get_playlist(self, playlist_id: str) -> list[UnifiedTrack]:
        """Return empty list until an authorized Amazon Music integration is configured."""
        return []

    async def create_playlist(self, name: str, tracks: list[UnifiedTrack], description: str = "") -> str:
        """Raise explicit NotImplementedError instead of returning a fake playlist ID."""
        raise NotImplementedError("Amazon Music playlist creation is not implemented; no remote playlist was created.")

    async def get_track(self, track_id: str) -> UnifiedTrack | None:
        """Return None when Amazon Music integration is unavailable."""
        return None
