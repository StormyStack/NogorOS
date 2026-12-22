from __future__ import annotations

from typing import Any, Callable, Coroutine, Dict, List, Optional

import httpx

from babel.config import settings


class ProviderHttpError(RuntimeError):
    def __init__(self, message: str, status_code: int = 500) -> None:
        super().__init__(message)
        self.status_code = status_code


_client: Optional[httpx.AsyncClient] = None


def get_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(35.0, connect=8.0))
    return _client


async def close_http_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
        _client = None


async def call_gemini(system_prompt: str, user_prompt: str, model: str) -> str:
    cfg = settings.providers["gemini"]
    if not cfg.api_key:
        raise ProviderHttpError("GEMINI_API_KEY missing", 401)

    is_gemma = model.lower().startswith("gemma")
    if is_gemma:
        payload: Dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": f"{system_prompt}\n\n{user_prompt}\n\nReturn strictly valid JSON only."
                        }
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.78, "maxOutputTokens": 1800},
        }
    else:
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.78,
                "maxOutputTokens": 1800,
                "responseMimeType": "application/json",
            },
        }

    client = get_http_client()
    resp = await client.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        params={"key": cfg.api_key},
        json=payload,
    )
    if resp.status_code >= 400:
        raise ProviderHttpError(
            f"Gemini {resp.status_code}: {resp.text[:220]}", resp.status_code
        )
    data = resp.json()
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    text = "\n".join(p.get("text", "") for p in parts).strip()
    if not text:
        raise ProviderHttpError("Gemini returned empty text", 502)
    return text


async def call_cloudflare(system_prompt: str, user_prompt: str, model: str) -> str:
    cfg = settings.providers["cloudflare"]
    if not cfg.is_configured:
        raise ProviderHttpError("Cloudflare credentials missing", 401)

    client = get_http_client()
    resp = await client.post(
        f"https://api.cloudflare.com/client/v4/accounts/{cfg.account_id}/ai/v1/chat/completions",
        headers={"Authorization": f"Bearer {cfg.api_key}"},
        json={
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": f"{system_prompt}\nRespond ONLY with a single valid JSON object.",
                },
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.75,
            "max_tokens": 1800,
        },
    )
    if resp.status_code >= 400:
        raise ProviderHttpError(
            f"Cloudflare {resp.status_code}: {resp.text[:220]}", resp.status_code
        )
    data = resp.json()
    text = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )
    if not text:
        raise ProviderHttpError("Cloudflare returned empty text", 502)
    return text


async def call_zai(system_prompt: str, user_prompt: str, model: str) -> str:
    cfg = settings.providers["zai"]
    if not cfg.api_key:
        raise ProviderHttpError("ZAI_API_KEY missing", 401)

    client = get_http_client()
    resp = await client.post(
        f"{cfg.base_url}/chat/completions",
        headers={"Authorization": f"Bearer {cfg.api_key}"},
        json={
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": f"{system_prompt}\nRespond strictly with one valid JSON object only.",
                },
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.75,
            "max_tokens": 1800,
        },
    )
    if resp.status_code >= 400:
        raise ProviderHttpError(
            f"Z.ai {resp.status_code}: {resp.text[:220]}", resp.status_code
        )
    data = resp.json()
    text = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )
    if not text:
        raise ProviderHttpError("Z.ai returned empty text", 502)
    return text


async def call_groq(system_prompt: str, user_prompt: str, model: str) -> str:
    cfg = settings.providers["groq"]
    if not cfg.api_key:
        raise ProviderHttpError("GROQ_API_KEY missing", 401)

    payload: Dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": f"{system_prompt}\nOutput strictly valid JSON only.",
            },
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.75,
        "max_tokens": 2000,
    }
    if any(tag in model.lower() for tag in ("gpt-oss", "qwq", "qwen3")):
        payload["reasoning_effort"] = "medium"

    client = get_http_client()
    resp = await client.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {cfg.api_key}"},
        json=payload,
    )
    if resp.status_code >= 400:
        raise ProviderHttpError(
            f"Groq {resp.status_code}: {resp.text[:220]}", resp.status_code
        )
    data = resp.json()
    text = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )
    if not text:
        raise ProviderHttpError("Groq returned empty text", 502)
    return text


async def call_cohere(system_prompt: str, user_prompt: str, model: str) -> str:
    cfg = settings.providers["cohere"]
    if not cfg.api_key:
        raise ProviderHttpError("COHERE_API_KEY missing", 401)

    payload: Dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": f"{system_prompt}\nReturn ONLY a single valid JSON object.",
            },
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.75,
        "max_tokens": 1800,
    }
    if "command-a" in model.lower():
        payload["response_format"] = {"type": "json_object"}

    client = get_http_client()
    resp = await client.post(
        "https://api.cohere.com/v2/chat",
        headers={"Authorization": f"Bearer {cfg.api_key}"},
        json=payload,
    )
    if resp.status_code >= 400:
        raise ProviderHttpError(
            f"Cohere {resp.status_code}: {resp.text[:220]}", resp.status_code
        )
    data = resp.json()
    blocks = data.get("message", {}).get("content", [])
    text = ""
    for blk in blocks:
        if blk.get("type") == "text" and blk.get("text"):
            text = blk["text"].strip()
            break
    if not text and blocks:
        text = str(blocks[0].get("text", "")).strip()
    if not text:
        raise ProviderHttpError("Cohere returned empty text", 502)
    return text


async def call_openrouter(system_prompt: str, user_prompt: str, model: str) -> str:
    cfg = settings.providers["openrouter"]
    if not cfg.api_key:
        raise ProviderHttpError("OPENROUTER_API_KEY missing", 401)

    client = get_http_client()
    resp = await client.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {cfg.api_key}",
            "HTTP-Referer": "https://project-babel.local",
            "X-Title": "Project Babel v4.0",
        },
        json={
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": f"{system_prompt}\nReturn ONLY valid JSON.",
                },
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.75,
            "max_tokens": 1800,
        },
    )
    if resp.status_code >= 400:
        raise ProviderHttpError(
            f"OpenRouter {resp.status_code}: {resp.text[:220]}", resp.status_code
        )
    data = resp.json()
    text = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )
    if not text:
        raise ProviderHttpError("OpenRouter returned empty text", 502)
    return text


async def embed_text_768(text: str) -> Optional[List[float]]:
    clean = (text or "").strip()[:1500]
    if not clean:
        return None

    client = get_http_client()

    # Primary: Google Gemini 768-dim embedding
    gem_cfg = settings.providers["gemini"]
    if gem_cfg.api_key:
        try:
            resp = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{gem_cfg.embedding_model}:embedContent",
                params={"key": gem_cfg.api_key},
                json={
                    "content": {"parts": [{"text": clean}]},
                    "outputDimensionality": 768,
                },
            )
            if resp.status_code == 200:
                values = resp.json().get("embedding", {}).get("values")
                if isinstance(values, list) and len(values) == 768:
                    return [float(v) for v in values]
        except Exception:
            pass

    # Backup: Cloudflare Workers AI @cf/baai/bge-base-en-v1.5 (768-dim)
    cf_cfg = settings.providers["cloudflare"]
    if cf_cfg.is_configured:
        try:
            resp = await client.post(
                f"https://api.cloudflare.com/client/v4/accounts/{cf_cfg.account_id}/ai/run/{cf_cfg.embedding_model}",
                headers={"Authorization": f"Bearer {cf_cfg.api_key}"},
                json={"text": [clean]},
            )
            if resp.status_code == 200:
                rows = resp.json().get("result", {}).get("data", [])
                if rows and isinstance(rows[0], list) and len(rows[0]) == 768:
                    return [float(v) for v in rows[0]]
        except Exception:
            return None

    return None


async def call_cerebras(system_prompt: str, user_prompt: str, model: str) -> str:
    cfg = settings.providers["cerebras"]
    if not cfg.api_key:
        raise ProviderHttpError("CEREBRAS_API_KEY missing", 401)

    client = get_http_client()
    resp = await client.post(
        f"{cfg.base_url}/chat/completions",
        headers={"Authorization": f"Bearer {cfg.api_key}"},
        json={
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": f"{system_prompt}\nReturn ONLY a single valid JSON object.",
                },
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.75,
            "max_tokens": 1800,
        },
    )
    if resp.status_code >= 400:
        raise ProviderHttpError(
            f"Cerebras {resp.status_code}: {resp.text[:220]}", resp.status_code
        )
    data = resp.json()
    text = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
        .strip()
    )
    if not text:
        raise ProviderHttpError("Cerebras returned empty text", 502)
    return text


AdapterFn = Callable[[str, str, str], Coroutine[Any, Any, str]]

PROVIDER_ADAPTERS: Dict[str, AdapterFn] = {
    "gemini": call_gemini,
    "cloudflare": call_cloudflare,
    "zai": call_zai,
    "groq": call_groq,
    "cohere": call_cohere,
    "openrouter": call_openrouter,
    "cerebras": call_cerebras,
}
