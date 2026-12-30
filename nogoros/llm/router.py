from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from nogoros.config import settings
from nogoros.llm.providers import (
    PROVIDER_ADAPTERS,
    ProviderHttpError,
    embed_text_768,
    get_gemini_healthy_key_count,
)

_THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_BAD_ESCAPE_RE = re.compile(r'\\(?!["\\/bfnrtu])')
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _try_parse_json_dict(candidate: str) -> Optional[Dict[str, Any]]:
    text = (candidate or "").strip()
    if not text:
        return None
    attempts = [
        text,
        _TRAILING_COMMA_RE.sub(r"\1", text),
        _BAD_ESCAPE_RE.sub(r"\\\\", text),
        _TRAILING_COMMA_RE.sub(r"\1", _BAD_ESCAPE_RE.sub(r"\\\\", text)),
    ]
    decoder = json.JSONDecoder()
    for variant in attempts:
        try:
            parsed = json.loads(variant)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
        # Handle "Extra data" when a model appends commentary after a valid JSON object
        brace = variant.find("{")
        if brace != -1:
            try:
                parsed, _ = decoder.raw_decode(variant, brace)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
    return None


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    if not raw_text:
        raise ValueError("Empty LLM response")
    cleaned = _THINK_RE.sub("", str(raw_text)).strip()

    parsed = _try_parse_json_dict(cleaned)
    if parsed is not None:
        return parsed

    fenced = _FENCE_RE.search(cleaned)
    if fenced:
        parsed = _try_parse_json_dict(fenced.group(1))
        if parsed is not None:
            return parsed

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        parsed = _try_parse_json_dict(cleaned[start : end + 1])
        if parsed is not None:
            return parsed

    raise ValueError(f"Unable to parse JSON object from output: {cleaned[:180]}")


@dataclass(slots=True)
class ProviderTelemetry:
    configured: bool
    cooldown_until: float = 0.0
    model_cursor: int = 0
    calls_today: int = 0
    success_count: int = 0
    error_count: int = 0
    last_latency_ms: int = 0
    last_error: str = ""


class MultiLlmRouter:
    """Quota-Weighted 6-Provider Cloud LLM Pool with <50ms Circuit-Breaker Failover."""

    WEIGHTED_RING: List[str] = [
        "gemini",
        "groq",
        "gemini",
        "cloudflare",
        "zai",
        "gemini",
        "groq",
        "cohere",
        "cloudflare",
        "zai",
        "openrouter",
    ]

    def __init__(self) -> None:
        self._turn_counter = 0
        self._day_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._state: Dict[str, ProviderTelemetry] = {
            name: ProviderTelemetry(configured=settings.providers[name].is_configured)
            for name in PROVIDER_ADAPTERS
        }

    def _rollover_daily(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._day_stamp:
            self._day_stamp = today
            for st in self._state.values():
                st.calls_today = 0

    def _ordered_providers(self, preferred: Optional[List[str]] = None) -> List[str]:
        self._rollover_daily()
        now = time.monotonic()

        offset = self._turn_counter % len(self.WEIGHTED_RING)
        self._turn_counter += 1

        rotated: List[str] = []
        for idx in range(len(self.WEIGHTED_RING)):
            cand = self.WEIGHTED_RING[(offset + idx) % len(self.WEIGHTED_RING)]
            if cand not in rotated:
                rotated.append(cand)

        merged: List[str] = []
        for item in [*(preferred or []), *rotated]:
            if item in self._state and self._state[item].configured and item not in merged:
                merged.append(item)

        healthy = [
            name
            for name in merged
            if self._state[name].cooldown_until <= now
            and self._state[name].calls_today < settings.providers[name].daily_budget
        ]
        cooling = [name for name in merged if name not in healthy]
        return [*healthy, *cooling]

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        preferred_providers: Optional[List[str]] = None,
        max_tokens: int = 1800,
        temperature: float = 0.25,
    ) -> Dict[str, Any]:
        order = self._ordered_providers(preferred_providers)
        if not order:
            raise RuntimeError("No LLM API keys configured in .env")

        errors: List[str] = []
        for provider_name in order:
            cfg = settings.providers[provider_name]
            st = self._state[provider_name]
            if not cfg.models:
                continue

            models_to_try = [
                cfg.models[(st.model_cursor + idx) % len(cfg.models)]
                for idx in range(len(cfg.models))
            ]
            st.model_cursor = (st.model_cursor + 1) % len(cfg.models)

            for model_idx, model in enumerate(models_to_try):
                t0 = time.monotonic()
                try:
                    raw = await PROVIDER_ADAPTERS[provider_name](
                        system_prompt, user_prompt, model, max_tokens, temperature
                    )
                    parsed = extract_json_object(raw)
                    st.calls_today += 1
                    st.success_count += 1
                    st.last_latency_ms = int((time.monotonic() - t0) * 1000)
                    st.cooldown_until = 0.0
                    return {
                        "data": parsed,
                        "provider": provider_name,
                        "model": model,
                        "latency_ms": st.last_latency_ms,
                    }
                except Exception as exc:
                    st.error_count += 1
                    st.last_error = str(exc)[:240]
                    errors.append(f"{provider_name}({model}): {st.last_error}")
                    # Try the next model on this provider on model-specific 413/503/502/empty errors
                    is_auth_or_acct_429 = isinstance(exc, ProviderHttpError) and exc.status_code in (401, 403)
                    if not is_auth_or_acct_429 and model_idx + 1 < len(models_to_try):
                        continue
                    cooldown_sec = (
                        90.0
                        if isinstance(exc, ProviderHttpError) and exc.status_code == 429
                        else 45.0
                    )
                    st.cooldown_until = time.monotonic() + cooldown_sec
                    break

        raise RuntimeError("All configured LLM providers failed -> " + " | ".join(errors))

    async def embed(self, text: str) -> Optional[List[float]]:
        return await embed_text_768(text)

    def get_telemetry(self) -> Dict[str, Any]:
        self._rollover_daily()
        now = time.monotonic()
        out: Dict[str, Any] = {}
        for name, st in self._state.items():
            cfg = settings.providers[name]
            rem = max(0, int(round(st.cooldown_until - now))) if st.cooldown_until > now else 0
            key_total = cfg.key_count
            healthy_keys = (
                get_gemini_healthy_key_count()
                if name == "gemini"
                else (key_total if st.configured and rem == 0 else 0)
            )
            out[name] = {
                "configured": st.configured,
                "healthy": st.configured and rem == 0,
                "key_count": key_total,
                "healthy_keys": healthy_keys,
                "cooldown_remaining_sec": rem,
                "calls_today": st.calls_today,
                "daily_budget": cfg.daily_budget,
                "success_count": st.success_count,
                "error_count": st.error_count,
                "last_latency_ms": st.last_latency_ms,
                "last_error": st.last_error,
            }
        return out


llm_router = MultiLlmRouter()
