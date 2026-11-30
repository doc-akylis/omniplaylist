import ipaddress
import logging
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app import APP_VERSION

logger = logging.getLogger("omniplaylist.config")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application configuration loaded from environment and .env file."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "OmniPlaylist"
    APP_VERSION: str = APP_VERSION
    APP_ENV: str = "local"
    DEBUG: bool = False
    HOST: str = "127.0.0.1"
    ALLOW_LAN: bool = False
    PORT: int = 8000

    ADMIN_TOKEN: str = ""
    ADMIN_TOKEN_FILE: Path = Path("./.omniplaylist_admin_token")
    ALLOWED_MEDIA_DIRS: str = ""
    TRUSTED_PROXIES: str = ""

    DATABASE_URL: str = "sqlite:///./omniplaylist.db"
    DOWNLOAD_DIR: Path = Path("./downloads")

    # Spotify credentials
    SPOTIFY_CLIENT_ID: str = ""
    SPOTIFY_CLIENT_SECRET: str = ""
    SPOTIFY_REDIRECT_URI: str = "http://127.0.0.1:8000/callback/spotify"

    # YouTube Music
    YTMUSIC_AUTH_FILE: str = "./ytmusic_auth.json"

    # Amazon Music
    AMAZON_MUSIC_COOKIES_FILE: str = "./amazon_cookies.json"

    # Metadata Enrichment & Discovery (All optional, degrade gracefully)
    ACOUSTID_API_KEY: str = ""
    LISTENBRAINZ_TOKEN: str = ""
    LASTFM_API_KEY: str = ""
    DISCOGS_TOKEN: str = ""

    # Multi-Source Authorized & Commercial Acquisition Providers (v2.2, all optional)
    JAMENDO_CLIENT_ID: str = ""
    SOUNDCLOUD_CLIENT_ID: str = ""
    FREESOUND_API_KEY: str = ""
    TIDAL_CLIENT_ID: str = ""
    TIDAL_CLIENT_SECRET: str = ""
    SEVENDIGITAL_API_KEY: str = ""
    SEVENDIGITAL_API_SECRET: str = ""
    RIGHTS_FOUNDRY_API_KEY: str = ""
    QOBUZ_APP_ID: str = ""
    QOBUZ_USER_TOKEN: str = ""

    def effective_bind_host(self) -> str:
        """Return safe bind host: 127.0.0.1 unless ALLOW_LAN=True is explicitly enabled."""
        host = (self.HOST or "127.0.0.1").strip()
        if self.ALLOW_LAN:
            return "0.0.0.0" if host in ("127.0.0.1", "localhost") else host
        if host not in ("127.0.0.1", "::1", "localhost"):
            return "127.0.0.1"
        return host

    def exposure_mode(self) -> str:
        """Explicit exposure mode reported in UI, logs, and /api/system/security."""
        bind_host = self.effective_bind_host()
        if self.ALLOW_LAN or bind_host not in ("127.0.0.1", "::1", "localhost"):
            return "LAN_EXPOSED"
        return "LOCAL_ONLY"

    def authorized_media_dirs(self) -> list[Path]:
        """Return canonical list of authorized local media directories for audio streaming/analysis."""
        dirs: list[Path] = [self.DOWNLOAD_DIR.resolve()]
        for raw in (self.ALLOWED_MEDIA_DIRS or "").split(","):
            clean = raw.strip()
            if clean:
                resolved = Path(clean).resolve()
                if resolved not in dirs:
                    dirs.append(resolved)
        return dirs

    def resolved_env_file(self) -> Path:
        """Return canonical path to the project .env file anchored at PROJECT_ROOT."""
        return (PROJECT_ROOT / ".env").resolve()

    def resolved_admin_token_file(self) -> Path:
        """Return canonical path to ADMIN_TOKEN_FILE, anchoring relative paths at PROJECT_ROOT."""
        candidate = Path(self.ADMIN_TOKEN_FILE)
        if candidate.is_absolute():
            return candidate
        return (PROJECT_ROOT / candidate).resolve()

    def trusted_proxy_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        """Parse explicit TRUSTED_PROXIES (comma-separated IPs/CIDRs); empty disables forwarded headers."""
        nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for raw in (self.TRUSTED_PROXIES or "").split(","):
            token = raw.strip()
            if not token:
                continue
            try:
                nets.append(ipaddress.ip_network(token, strict=False))
            except ValueError:
                logger.warning("Ignoring invalid TRUSTED_PROXIES entry: %r", token)
        return nets


@lru_cache
def get_settings() -> Settings:
    """Return cached singleton instance of Settings."""
    return Settings()
