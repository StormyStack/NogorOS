from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"

load_dotenv(dotenv_path=ENV_FILE, override=False)


def _split_csv(value: str | None, default: List[str]) -> List[str]:
    raw = (value or "").strip()
    if not raw:
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _collect_api_keys(*env_names: str, csv_env: str | None = None) -> List[str]:
    keys: List[str] = []
    for env_name in env_names:
        raw = os.getenv(env_name, "").strip()
        if raw:
            for item in raw.split(","):
                clean = item.strip()
                if clean and clean not in keys:
                    keys.append(clean)
    if csv_env:
        for item in _split_csv(os.getenv(csv_env), []):
            if item not in keys:
                keys.append(item)
    return keys


@dataclass(slots=True)
class ProviderSetting:
    name: str
    api_key: str = ""
    api_keys: List[str] = field(default_factory=list)
    account_id: str = ""
    base_url: str = ""
    models: List[str] = field(default_factory=list)
    embedding_model: str = ""
    daily_budget: int = 500

    def __post_init__(self) -> None:
        if self.api_key and self.api_key not in self.api_keys:
            self.api_keys.insert(0, self.api_key)
        elif not self.api_key and self.api_keys:
            self.api_key = self.api_keys[0]

    @property
    def active_keys(self) -> List[str]:
        if self.api_keys:
            return [k for k in self.api_keys if k]
        return [self.api_key] if self.api_key else []

    @property
    def key_count(self) -> int:
        return len(self.active_keys)

    @property
    def is_configured(self) -> bool:
        if self.name == "cloudflare":
            return bool(self.account_id and self.active_keys)
        return bool(self.active_keys)


@dataclass(slots=True)
class AppConfig:
    root_dir: Path = ROOT_DIR
    deployment_mode: str = os.getenv("DEPLOYMENT_MODE", "way3_azure_cloud_pool")
    host: str = os.getenv("HOST", "0.0.0.0")
    port: int = int(os.getenv("PORT", "3456"))
    timezone_name: str = os.getenv("TZ", "Asia/Dhaka")
    timezone_offset_hours: float = float(os.getenv("TIMEZONE_OFFSET_HOURS", "6"))

    @property
    def local_tz(self) -> timezone:
        return timezone(timedelta(hours=self.timezone_offset_hours))

    def now_local(self) -> datetime:
        return datetime.now(self.local_tz)
    admin_token: str = os.getenv("ADMIN_DASHBOARD_TOKEN", "").strip()
    auto_start_loop: bool = os.getenv("AUTO_START_LOOP", "true").lower() != "false"

    pg_user: str = os.getenv("POSTGRES_USER", "babel_admin")
    pg_password: str = os.getenv("POSTGRES_PASSWORD", "change_me_pg19_strong_password")
    pg_db: str = os.getenv("POSTGRES_DB", "babel_colony")
    database_url: str = os.getenv(
        "DATABASE_URL",
        f"postgresql://{os.getenv('POSTGRES_USER', 'babel_admin')}:"
        f"{os.getenv('POSTGRES_PASSWORD', 'change_me_pg19_strong_password')}"
        f"@127.0.0.1:5432/{os.getenv('POSTGRES_DB', 'babel_colony')}",
    )
    pg_pool_max: int = int(os.getenv("PG_POOL_MAX", "12"))

    pregen_buffer: bool = os.getenv("PREGEN_LOOKAHEAD_BUFFER", "true").lower() != "false"
    tick_active_ms: int = int(os.getenv("TICK_INTERVAL_ACTIVE_MS", "15000"))
    tick_idle_ms: int = int(os.getenv("TICK_INTERVAL_IDLE_MS", "15000"))
    sse_heartbeat_sec: int = max(5, int(os.getenv("SSE_HEARTBEAT_MS", "20000")) // 1000)
    hamza_sweep_every_ticks: int = int(os.getenv("HAMZA_SWEEP_EVERY_TICKS", "10"))
    hamza_report_lang: str = os.getenv("HAMZA_REPORT_LANG", "en")

    habitat_mode: str = os.getenv("HABITAT_EXECUTION_MODE", "local_sandbox")
    habitat_storage_root: Path = (
        ROOT_DIR / os.getenv("HABITAT_STORAGE_ROOT", "./storage/habitat")
    ).resolve()
    agent_storage_quota_gb: int = int(os.getenv("AGENT_STORAGE_QUOTA_GB", "2"))
    shared_storage_quota_gb: int = int(os.getenv("SHARED_STORAGE_QUOTA_GB", "5"))
    linux_gateway_mode: str = os.getenv("LINUX_GATEWAY_MODE", "docker_exec")

    # Shared Windows Server 2025 Datacenter Desktop Experience (Free 180-day Eval)
    win_server_enabled: bool = os.getenv("WIN_SERVER_ENABLED", "true").lower() != "false"
    win_server_host: str = os.getenv("WIN_SERVER_HOST", "winserver").strip()
    win_server_ssh_port: int = int(os.getenv("WIN_SERVER_SSH_PORT", "22"))
    win_server_winrm_port: int = int(os.getenv("WIN_SERVER_WINRM_PORT", "5985"))
    win_server_ad_domain: str = os.getenv("WIN_SERVER_AD_DOMAIN", "nogoros.local").strip()
    win_server_admin_user: str = os.getenv("WIN_SERVER_ADMIN_USER", "nogoros-admin").strip()
    win_server_admin_password: str = os.getenv("WIN_SERVER_ADMIN_PASSWORD", "").strip() or os.getenv("PASSWORD", "").strip()
    win_server_ssh_key_path: str = os.getenv("WIN_SERVER_SSH_KEY_PATH", "").strip()
    agent_ad_credential_key: str = os.getenv("AGENT_AD_CREDENTIAL_KEY", "").strip()
    win_server_cpus: int = int(os.getenv("WIN_SERVER_CPUS", "3"))
    win_server_ram_gb: int = int(os.getenv("WIN_SERVER_RAM_GB", "6"))
    win_server_disk_gb: int = int(os.getenv("WIN_SERVER_DISK_GB", "80"))
    win_server_agent_quota_gb: int = int(os.getenv("WIN_SERVER_AGENT_QUOTA_GB", "2"))
    win_server_edition: str = os.getenv(
        "WIN_SERVER_EDITION",
        "Windows Server 2025 Datacenter Desktop Experience (Evaluation)",
    )
    win_server_backup_enabled: bool = os.getenv("WIN_SERVER_BACKUP_ENABLED", "true").lower() != "false"

    # Privileged Platform Guardian / Guardian Gateway (:8642 + ask-guardian) on Windows Server 2025
    guardian_enabled: bool = os.getenv("GUARDIAN_ENABLED", "true").lower() != "false"
    guardian_provider: str = os.getenv("GUARDIAN_PROVIDER", "gemini").strip().lower()
    guardian_model: str = os.getenv("GUARDIAN_MODEL", "gemini-2.5-flash").strip()
    guardian_gateway_port: int = int(os.getenv("GUARDIAN_GATEWAY_PORT", "8642"))
    guardian_api_key_override: str = os.getenv("GUARDIAN_API_KEY", "").strip()

    @property
    def win_server_storage_dir(self) -> Path:
        return self.habitat_storage_root / "windows_server"

    @property
    def win_server_backup_dir(self) -> Path:
        return self.backup_local_dir / "windows_server"

    # 6-Hour Differential Backup & Cloudflare R2 Settings
    backup_enabled: bool = os.getenv("BACKUP_ENABLED", "true").lower() != "false"
    backup_local_dir: Path = (
        ROOT_DIR / os.getenv("BACKUP_LOCAL_DIR", "./storage/backups")
    ).resolve()
    backup_diff_interval_hours: int = max(1, int(os.getenv("BACKUP_DIFF_INTERVAL_HOURS", "6")))
    backup_full_day_of_week: str = os.getenv("BACKUP_FULL_DAY_OF_WEEK", "sun").strip().lower()
    backup_retention_full_cycles: int = max(1, int(os.getenv("BACKUP_RETENTION_FULL_CYCLES", "2")))
    r2_bucket_name: str = os.getenv("R2_BUCKET_NAME", "").strip()
    r2_access_key_id: str = os.getenv("R2_ACCESS_KEY_ID", "").strip()
    r2_secret_access_key: str = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    r2_endpoint_url: str = os.getenv(
        "R2_ENDPOINT_URL",
        f"https://{os.getenv('CF_ACCOUNT_ID', '').strip()}.r2.cloudflarestorage.com"
        if os.getenv("CF_ACCOUNT_ID", "").strip()
        else "",
    ).rstrip("/")
    r2_max_total_size_gb: float = float(os.getenv("R2_MAX_TOTAL_SIZE_GB", "8"))

    providers: Dict[str, ProviderSetting] = field(default_factory=dict)


def load_config() -> AppConfig:
    cfg = AppConfig()
    gemini_keys = _collect_api_keys(
        "GEMINI_API_KEY",
        "GEMINI_API_KEY_1",
        "GEMINI_API_KEY_2",
        "GEMINI_API_KEY_3",
        "GEMINI_API_KEY_4",
        "GEMINI_API_KEY_5",
        csv_env="GEMINI_API_KEYS",
    )
    cfg.providers = {
        "gemini": ProviderSetting(
            name="gemini",
            api_key=gemini_keys[0] if gemini_keys else "",
            api_keys=gemini_keys,
            models=_split_csv(
                os.getenv("GEMINI_MODELS"),
                ["gemini-3.5-flash-lite", "gemma-4-31b-it", "gemma-4-26b-a4b-it"],
            ),
            embedding_model=os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"),
            daily_budget=750 * max(1, len(gemini_keys)),
        ),
        "cloudflare": ProviderSetting(
            name="cloudflare",
            account_id=os.getenv("CF_ACCOUNT_ID", "").strip(),
            api_key=os.getenv("CF_API_TOKEN", "").strip(),
            models=_split_csv(
                os.getenv("CF_MODELS"),
                [
                    "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
                    "@cf/meta/llama-3.1-8b-instruct-fast",
                ],
            ),
            embedding_model=os.getenv("CF_EMBEDDING_MODEL", "@cf/baai/bge-base-en-v1.5"),
            daily_budget=600,
        ),
        "zai": ProviderSetting(
            name="zai",
            api_key=os.getenv("ZAI_API_KEY", "").strip(),
            base_url=os.getenv("ZAI_BASE_URL", "https://api.z.ai/api/paas/v4").rstrip("/"),
            models=_split_csv(os.getenv("ZAI_MODELS"), ["glm-4.5-flash"]),
            daily_budget=550,
        ),
        "groq": ProviderSetting(
            name="groq",
            api_key=os.getenv("GROQ_API_KEY", "").strip(),
            models=_split_csv(
                os.getenv("GROQ_MODELS"),
                ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"],
            ),
            daily_budget=350,
        ),
        "cohere": ProviderSetting(
            name="cohere",
            api_key=os.getenv("COHERE_API_KEY", "").strip(),
            models=_split_csv(
                os.getenv("COHERE_MODELS"),
                ["command-a-plus-05-2026", "c4ai-aya-expanse-32b"],
            ),
            daily_budget=100,
        ),
        "openrouter": ProviderSetting(
            name="openrouter",
            api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
            models=_split_csv(
                os.getenv("OPENROUTER_MODELS"),
                ["recursive/flint-v1.1:free"],
            ),
            daily_budget=50,
        ),
    }
    return cfg


settings = load_config()
