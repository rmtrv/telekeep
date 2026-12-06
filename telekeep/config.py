from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CATEGORIES = ["Inbox", "Nature", "Health"]
CATEGORY_RE = re.compile(r"[^A-Za-z0-9 _-]+")


def sanitize_category_name(name: str) -> str:
    """Normalize a category/folder name into a safe single directory component."""
    raw = name.strip()
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("Category name cannot contain path separators or '..'.")
    cleaned = CATEGORY_RE.sub("", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    if not cleaned:
        raise ValueError("Category name must contain letters or numbers.")
    if cleaned in {".", ".."} or cleaned.startswith("."):
        raise ValueError("Invalid category name.")
    return cleaned[:48]


def default_media_dir() -> Path:
    videos_dir = Path.home() / "Videos"
    if videos_dir.exists():
        return videos_dir / "TeleKeep"
    return Path.home() / "TeleKeepVideos"


def mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 12:
        return "*" * len(token)
    return f"{token[:6]}...{token[-4:]}"


@dataclass
class AppConfig:
    bot_token: str = ""
    allowed_user_ids: list[int] = field(default_factory=list)
    media_dir: Path = field(default_factory=default_media_dir)
    host: str = "127.0.0.1"
    port: int = 8765
    telegram_api_base_url: str = "https://api.telegram.org"
    default_category: str = "Inbox"
    categories: list[str] = field(default_factory=lambda: list(DEFAULT_CATEGORIES))
    config_file: Path = field(
        default_factory=lambda: Path.home() / ".config" / "telekeep" / "config.json"
    )

    @property
    def internal_dir(self) -> Path:
        return self.media_dir / ".telekeep"

    @property
    def db_path(self) -> Path:
        return self.internal_dir / "telekeep.db"

    @property
    def thumbnails_dir(self) -> Path:
        return self.internal_dir / "thumbnails"

    def ensure_directories(self) -> None:
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.internal_dir.mkdir(parents=True, exist_ok=True)
        self.thumbnails_dir.mkdir(parents=True, exist_ok=True)
        for cat in self.categories:
            (self.media_dir / cat).mkdir(parents=True, exist_ok=True)

    def to_public_dict(self) -> dict:
        return {
            "bot_token_configured": bool(self.bot_token),
            "bot_token_masked": mask_token(self.bot_token),
            "allowed_user_ids": self.allowed_user_ids,
            "media_dir": str(self.media_dir),
            "host": self.host,
            "port": self.port,
            "telegram_api_base_url": self.telegram_api_base_url,
            "default_category": self.default_category,
            "categories": self.categories,
        }

    def save(self) -> None:
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "bot_token": self.bot_token,
            "allowed_user_ids": self.allowed_user_ids,
            "media_dir": str(self.media_dir),
            "host": self.host,
            "port": self.port,
            "telegram_api_base_url": self.telegram_api_base_url,
            "default_category": self.default_category,
            "categories": self.categories,
        }
        tmp_path = self.config_file.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp_path, 0o600)
        tmp_path.replace(self.config_file)
        os.chmod(self.config_file, 0o600)


def _parse_user_ids(raw: str | list[int] | None) -> list[int]:
    if not raw:
        return []
    if isinstance(raw, list):
        return sorted({int(x) for x in raw})
    ids: list[int] = []
    for part in str(raw).split(","):
        part = part.strip()
        if part and part.lstrip("-").isdigit():
            ids.append(int(part))
    return sorted(set(ids))


def load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def load_config(
    config_file: Path | None = None,
    env_file: Path | None = None,
) -> AppConfig:
    if env_file is not None:
        load_dotenv(env_file)

    cfg_path = config_file or Path(
        os.environ.get(
            "TELEKEEP_CONFIG_FILE",
            str(Path.home() / ".config" / "telekeep" / "config.json"),
        )
    )

    data: dict = {}
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN") or data.get("bot_token", "")
    allowed_raw = os.environ.get("TELEGRAM_ALLOWED_USERS")
    allowed_ids = (
        _parse_user_ids(allowed_raw)
        if allowed_raw is not None
        else _parse_user_ids(data.get("allowed_user_ids"))
    )
    media_raw = os.environ.get("TELEKEEP_MEDIA_DIR") or data.get("media_dir")
    media_dir = Path(media_raw).expanduser() if media_raw else default_media_dir()

    host = os.environ.get("TELEKEEP_HOST") or data.get("host", "127.0.0.1")
    port = int(os.environ.get("TELEKEEP_PORT") or data.get("port", 8765))
    api_base = (
        os.environ.get("TELEGRAM_API_BASE_URL")
        or data.get("telegram_api_base_url", "https://api.telegram.org")
    ).rstrip("/")

    raw_cats = data.get("categories")
    if raw_cats is None:
        raw_cats = list(DEFAULT_CATEGORIES)
    categories: list[str] = []
    for c in raw_cats:
        try:
            clean = sanitize_category_name(str(c))
            if clean not in categories:
                categories.append(clean)
        except ValueError:
            continue
    if "Inbox" not in categories:
        categories.insert(0, "Inbox")

    default_cat = data.get("default_category", "Inbox")
    if default_cat not in categories:
        default_cat = "Inbox"

    cfg = AppConfig(
        bot_token=bot_token.strip(),
        allowed_user_ids=allowed_ids,
        media_dir=media_dir,
        host=host,
        port=port,
        telegram_api_base_url=api_base,
        default_category=default_cat,
        categories=categories,
        config_file=cfg_path,
    )
    cfg.ensure_directories()
    return cfg
