from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from nogoros.config import settings
from nogoros.db.ad_credentials import ensure_agent_ad_credentials


class _AsyncContext:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _CredentialConnection:
    def __init__(self):
        self.row = None

    def transaction(self):
        return _AsyncContext(None)

    async def fetchrow(self, query, *args):
        if query.lstrip().startswith("SELECT"):
            return self.row
        if query.lstrip().startswith("INSERT"):
            self.row = {
                "ad_username": args[1],
                "encrypted_password": args[2],
            }
            return self.row
        raise AssertionError(f"Unexpected query: {query}")


class _CredentialPool:
    def __init__(self):
        self.connection = _CredentialConnection()

    def acquire(self):
        return _AsyncContext(self.connection)


class AgentCredentialTests(unittest.TestCase):
    def test_password_is_encrypted_and_stable_across_reads(self) -> None:
        key = Fernet.generate_key()
        pool = _CredentialPool()

        async def _read_twice():
            with patch.object(settings, "agent_ad_credential_key", key.decode("ascii")), \
                 patch("nogoros.db.ad_credentials.get_db_backend", return_value="postgresql_19"), \
                 patch("nogoros.db.ad_credentials.get_pool", return_value=pool):
                first = await ensure_agent_ad_credentials(["diya"])
                second = await ensure_agent_ad_credentials(["diya"])
                return first, second

        first, second = asyncio.run(_read_twice())
        encrypted = pool.connection.row["encrypted_password"]
        self.assertNotEqual(encrypted, first["diya"]["password"])
        self.assertEqual(
            Fernet(key).decrypt(encrypted.encode("ascii")).decode("utf-8"),
            first["diya"]["password"],
        )
        self.assertEqual(first, second)
