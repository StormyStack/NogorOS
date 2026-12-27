from __future__ import annotations

import datetime
import hashlib
import hmac
import xml.etree.ElementTree as ET
from typing import Any, Dict, List
from urllib.parse import quote, urlparse

import httpx

from nogoros.config import settings


class CloudflareR2Client:
    """Zero-dependency async AWS Signature V4 client for Cloudflare R2 Object Storage."""

    def __init__(self) -> None:
        self.endpoint = settings.r2_endpoint_url.rstrip("/")
        self.bucket = settings.r2_bucket_name
        self.access_key = settings.r2_access_key_id
        self.secret_key = settings.r2_secret_access_key

    @property
    def is_configured(self) -> bool:
        return bool(self.endpoint and self.bucket and self.access_key and self.secret_key)

    def _sign_headers(
        self,
        method: str,
        url: str,
        payload: bytes = b"",
        content_type: str = "",
    ) -> Dict[str, str]:
        parsed = urlparse(url)
        host = parsed.netloc
        uri = parsed.path or "/"
        query = parsed.query or ""

        now = datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        region = "auto"
        service = "s3"

        payload_hash = hashlib.sha256(payload).hexdigest()
        canon_map = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type:
            canon_map["content-type"] = content_type

        signed_keys = sorted(canon_map.keys())
        canonical_headers = "".join(f"{k}:{canon_map[k]}\n" for k in signed_keys)
        signed_headers = ";".join(signed_keys)

        canonical_req = "\n".join(
            [method, uri, query, canonical_headers, signed_headers, payload_hash]
        )
        cred_scope = f"{date_stamp}/{region}/{service}/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                cred_scope,
                hashlib.sha256(canonical_req.encode("utf-8")).hexdigest(),
            ]
        )

        def _hmac(key: bytes, msg: str) -> bytes:
            return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

        k_date = _hmac(("AWS4" + self.secret_key).encode("utf-8"), date_stamp)
        k_region = _hmac(k_date, region)
        k_service = _hmac(k_region, service)
        k_signing = _hmac(k_service, "aws4_request")
        signature = hmac.new(
            k_signing, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()

        headers = {
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={self.access_key}/{cred_scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            ),
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def _object_url(self, key: str) -> str:
        clean_key = "/".join(quote(seg, safe="-_.") for seg in key.lstrip("/").split("/"))
        return f"{self.endpoint}/{self.bucket}/{clean_key}"

    async def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        if not self.is_configured:
            raise RuntimeError("Cloudflare R2 credentials not configured in .env")
        url = self._object_url(key)
        headers = self._sign_headers("PUT", url, data, content_type)
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.put(url, content=data, headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(f"R2 PUT {key} failed ({resp.status_code}): {resp.text[:220]}")

    async def get_bytes(self, key: str) -> bytes:
        if not self.is_configured:
            raise RuntimeError("Cloudflare R2 credentials not configured in .env")
        url = self._object_url(key)
        headers = self._sign_headers("GET", url)
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(f"R2 GET {key} failed ({resp.status_code}): {resp.text[:220]}")
            return resp.content

    async def delete_object(self, key: str) -> None:
        if not self.is_configured:
            return
        url = self._object_url(key)
        headers = self._sign_headers("DELETE", url)
        async with httpx.AsyncClient(timeout=25.0) as client:
            await client.delete(url, headers=headers)

    async def list_objects(self, prefix: str = "") -> List[Dict[str, Any]]:
        if not self.is_configured:
            return []
        q = f"list-type=2&prefix={quote(prefix, safe='')}" if prefix else "list-type=2"
        url = f"{self.endpoint}/{self.bucket}?{q}"
        headers = self._sign_headers("GET", url)
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(f"R2 LIST failed ({resp.status_code}): {resp.text[:200]}")

        root = ET.fromstring(resp.text)
        items: List[Dict[str, Any]] = []
        for elem in root.iter():
            if elem.tag.endswith("Contents"):
                obj_key = ""
                size = 0
                last_mod = ""
                for child in elem:
                    if child.tag.endswith("Key") and child.text:
                        obj_key = child.text
                    elif child.tag.endswith("Size") and child.text:
                        size = int(child.text)
                    elif child.tag.endswith("LastModified") and child.text:
                        last_mod = child.text
                if obj_key:
                    items.append({"key": obj_key, "size": size, "last_modified": last_mod})
        items.sort(key=lambda x: x["last_modified"])
        return items


r2_client = CloudflareR2Client()
