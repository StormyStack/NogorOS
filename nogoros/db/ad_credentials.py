from __future__ import annotations

import secrets
import string
from typing import Dict, Iterable

from cryptography.fernet import Fernet, InvalidToken

from nogoros.config import settings
from nogoros.db.pool import get_db_backend, get_pool

_memory_passwords: Dict[str, str] = {}
_AGENT_PASSWORD_CHARS = string.ascii_letters + string.digits + "-_!@#$%"


def _new_password() -> str:
    required = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice("-_!@#$%"),
    ]
    required.extend(secrets.choice(_AGENT_PASSWORD_CHARS) for _ in range(28))
    secrets.SystemRandom().shuffle(required)
    return "".join(required)


def _get_fernet() -> Fernet:
    key = settings.agent_ad_credential_key
    if not key:
        raise RuntimeError(
            "AGENT_AD_CREDENTIAL_KEY is required to store or use Windows agent passwords."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (UnicodeEncodeError, ValueError) as exc:
        raise RuntimeError("AGENT_AD_CREDENTIAL_KEY must be a valid Fernet key.") from exc


def _decrypt_password(fernet: Fernet, token: str) -> str:
    try:
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as exc:
        raise RuntimeError(
            "Stored Windows agent credentials cannot be decrypted; check the stable AGENT_AD_CREDENTIAL_KEY."
        ) from exc


async def ensure_agent_ad_credentials(
    agent_ids: Iterable[str],
) -> Dict[str, Dict[str, str]]:
    ids = sorted({str(agent_id).strip().lower() for agent_id in agent_ids if str(agent_id).strip()})
    for agent_id in ids:
        if not all(char.isascii() and (char.isalnum() or char == "_") for char in agent_id):
            raise ValueError(f"Invalid AD agent id: {agent_id}")

    if get_db_backend() != "postgresql_19":
        result: Dict[str, Dict[str, str]] = {}
        for agent_id in ids:
            password = _memory_passwords.get(agent_id)
            if password is None:
                password = _new_password()
                _memory_passwords[agent_id] = password
            result[agent_id] = {"username": agent_id, "password": password}
        return result

    fernet = _get_fernet()
    pool = get_pool()
    if pool is None:
        raise RuntimeError("PostgreSQL pool is not initialized for Windows agent credentials.")

    credentials: Dict[str, Dict[str, str]] = {}
    async with pool.acquire() as conn:
        async with conn.transaction():
            for agent_id in ids:
                row = await conn.fetchrow(
                    """
                    SELECT ad_username, encrypted_password
                    FROM agent_ad_credentials
                    WHERE agent_id = $1
                    """,
                    agent_id,
                )
                if row is None:
                    password = _new_password()
                    encrypted = fernet.encrypt(password.encode("utf-8")).decode("ascii")
                    inserted = await conn.fetchrow(
                        """
                        INSERT INTO agent_ad_credentials (agent_id, ad_username, encrypted_password)
                        VALUES ($1, $2, $3)
                        ON CONFLICT (agent_id) DO NOTHING
                        RETURNING ad_username, encrypted_password
                        """,
                        agent_id,
                        agent_id,
                        encrypted,
                    )
                    row = inserted or await conn.fetchrow(
                        """
                        SELECT ad_username, encrypted_password
                        FROM agent_ad_credentials
                        WHERE agent_id = $1
                        """,
                        agent_id,
                    )
                if row is None:
                    raise RuntimeError(f"Unable to initialize AD credential for agent {agent_id}.")
                credentials[agent_id] = {
                    "username": str(row["ad_username"]),
                    "password": _decrypt_password(fernet, str(row["encrypted_password"])),
                }
    return credentials


async def get_agent_ad_credential(agent_id: str) -> Dict[str, str]:
    credentials = await ensure_agent_ad_credentials((agent_id,))
    return credentials[agent_id.strip().lower()]
