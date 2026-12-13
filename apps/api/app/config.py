import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


@dataclass(frozen=True)
class Settings:
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    cors_origins: tuple[str, ...] = ("http://localhost:3000", "http://127.0.0.1:3000")
    trust_proxy_headers: bool = False
    rate_limit_enabled: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        repo = Path(__file__).resolve().parent.parent.parent.parent
        if (repo / ".env.example").is_file():
            load_dotenv(repo / ".env", encoding="utf-8-sig")
        defaults = cls()
        origins = tuple(
            origin.strip()
            for origin in os.getenv("CORS_ORIGINS", ",".join(defaults.cors_origins)).split(",")
            if origin.strip()
        )
        for origin in origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or "*" in origin
                or parsed.username is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("CORS_ORIGINS must contain explicit HTTP(S) origins")
        url = os.getenv("SUPABASE_URL", "").rstrip("/")
        key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "")
        if url:
            parsed_url = urlsplit(url)
            local = parsed_url.hostname in {"localhost", "127.0.0.1", "::1"}
            if (
                not parsed_url.hostname
                or (parsed_url.scheme != "https" and not (local and parsed_url.scheme == "http"))
                or parsed_url.username is not None
                or parsed_url.path
                or parsed_url.query
                or parsed_url.fragment
            ):
                raise ValueError("SUPABASE_URL must be an HTTPS origin or a local Supabase URL")
        if key and not key.startswith("sb_publishable_"):
            raise ValueError("SUPABASE_PUBLISHABLE_KEY must be a public Supabase publishable key")
        render_default = _bool_env("RENDER", False)
        trust_proxy = _bool_env("TRUST_PROXY_HEADERS", render_default)
        rate_limit_enabled = _bool_env("RATE_LIMIT_ENABLED", True)
        return cls(
            supabase_url=url,
            supabase_publishable_key=key,
            cors_origins=origins,
            trust_proxy_headers=trust_proxy,
            rate_limit_enabled=rate_limit_enabled,
        )
