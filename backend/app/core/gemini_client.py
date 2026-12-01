"""Gemini AI Client - Modernized Google Gemini API integration for Member 2.

Implements BRIEF-2-02:
- Single bounded provider transport path using the supported `google-genai` SDK (`google.genai.Client`).
- Centralized model configuration and approved model validation via `app.core.config.settings`.
- Explicit request timeout (`HttpOptions(timeout=...)`) and bounded retries strictly for retryable errors
  (HTTP 429 rate limit, HTTP 500/502/503/504 service errors, network/request timeouts).
- Immediate non-retryable failure for invalid credentials (401/403), invalid requests (400), or model not found (404).
- Clear handling for missing credentials, SDK absence (`ImportError`), malformed JSON, and schema validation failure.
- Automatic sensitive redaction for API keys (`AIza...`, `key=...`), bearer tokens, and auth headers.
- Explicit provider provenance (`provider`, `model`, `transport_timeout`, `provider_outcome`, `source_mode`).
- Safe deterministic fallback signaling without ever spoofing Gemini provenance.
"""

from typing import Optional, Dict, Any, Type
import logging
import json
import re
import time
from dataclasses import dataclass
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

# Patterns for sensitive credential and authorization redaction
REDACTION_PATTERNS = [
    (re.compile(r"(key=)([A-Za-z0-9_-]{8,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(api[_-]?key[\"']?\s*[:=]\s*[\"']?)([A-Za-z0-9_-]{8,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(AIza[0-9A-Za-z-_]{20,})"), "[REDACTED_API_KEY]"),
    (re.compile(r"(Bearer\s+)([A-Za-z0-9._-]{8,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(x-goog-api-key:\s*)([A-Za-z0-9._-]+)", re.IGNORECASE), r"\1[REDACTED]"),
]


def redact_sensitive(text: str) -> str:
    """Sanitizes text by masking API keys, query secrets, and authorization headers."""
    if not text:
        return text
    sanitized = str(text)
    for pattern, replacement in REDACTION_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


@dataclass
class GeminiProviderResult:
    """Container tracking provider execution details, provenance, and payload."""

    success: bool
    text: Optional[str] = None
    data: Optional[Dict[str, Any]] = None
    # Legacy + proposed provenance fields
    ai_provider: str = "google-gemini"  # "google-gemini" | "mock" | "deterministic_engine"
    provider: str = "google-gemini"
    model_used: Optional[str] = None
    model: Optional[str] = None
    transport_timeout: Optional[int] = None
    provider_outcome: str = "success"  # success | missing_credentials | auth_error | rate_limited | timeout | service_error | malformed_json | schema_error | sdk_not_installed | unsupported_model | network_error | deterministic_fallback | mocked
    source_mode: str = "live_gemini"  # live_gemini | mocked_provider | deterministic_fallback
    error: Optional[str] = None
    status_code: Optional[int] = None
    is_fallback: bool = False
    attempts: int = 1

    def __post_init__(self):
        if not self.provider:
            self.provider = self.ai_provider
        if self.model is None and self.model_used is not None:
            self.model = self.model_used
        elif self.model_used is None and self.model is not None:
            self.model_used = self.model


class GeminiClient:
    """Single bounded transport client for Google Gemini API via google.genai."""

    def _get_api_key(self) -> Optional[str]:
        from app.core.config import settings
        key = getattr(settings, "GEMINI_API_KEY", "").strip()
        if not key or key in ("your_gemini_api_key_here", "PLACEHOLDER", "CHANGEME"):
            return None
        return key

    def _get_default_model(self) -> str:
        from app.core.config import settings
        return getattr(settings, "GEMINI_DEFAULT_MODEL", "gemini-2.5-flash")

    def _is_supported_model(self, model: str) -> bool:
        from app.core.config import settings
        supported = getattr(
            settings,
            "SUPPORTED_GEMINI_MODELS",
            ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash", "gemini-1.5-pro", "gemini-1.5-flash"],
        )
        return model in supported

    def _get_timeout(self, override_timeout: Optional[int] = None) -> int:
        if override_timeout is not None and override_timeout > 0:
            return int(override_timeout)
        from app.core.config import settings
        return max(1, int(getattr(settings, "GEMINI_REQUEST_TIMEOUT_SECONDS", 30)))

    def _get_max_retries(self) -> int:
        from app.core.config import settings
        return max(0, int(getattr(settings, "GEMINI_MAX_RETRIES", 2)))

    def _classify_sdk_error(self, exc: Exception, model: str, req_timeout: int) -> tuple[int, str, str, bool]:
        """Classify exception into (status_code, provider_outcome, safe_error_msg, retryable)."""
        err_raw = str(exc)
        err_clean = redact_sensitive(err_raw)
        err_lower = err_raw.lower()

        status_attr = getattr(exc, "code", None) or getattr(exc, "status_code", None)

        if (
            status_attr in (401, 403)
            or "401" in err_lower
            or "403" in err_lower
            or "api_key_invalid" in err_lower
            or "api key not valid" in err_lower
            or "unauthenticated" in err_lower
            or "permission_denied" in err_lower
            or "unauthorized" in err_lower
        ):
            return 401, "auth_error", f"Authentication failure: {err_clean}", False

        if status_attr == 400 or "400" in err_lower or "invalid_argument" in err_lower:
            return 400, "invalid_request", f"Invalid Gemini request: {err_clean}", False

        if status_attr == 404 or "404" in err_lower or "not_found" in err_lower:
            return 404, "model_not_found", f"Model '{model}' not found: {err_clean}", False

        if status_attr == 429 or "429" in err_lower or "quota" in err_lower or "resource_exhausted" in err_lower or "rate limit" in err_lower:
            return 429, "rate_limited", f"Rate limit / quota exceeded: {err_clean}", True

        if (
            isinstance(exc, TimeoutError)
            or status_attr in (408, 504)
            or "timeout" in err_lower
            or "timed out" in err_lower
            or "deadline_exceeded" in err_lower
        ):
            return 408, "timeout", f"Request timed out after {req_timeout}s: {err_clean}", True

        if status_attr in (500, 502, 503) or "500" in err_lower or "502" in err_lower or "503" in err_lower or "unavailable" in err_lower:
            return 503, "service_error", f"Provider service error: {err_clean}", True

        if "connection" in err_lower or "network" in err_lower or "dns" in err_lower or "reset" in err_lower:
            return 503, "network_error", f"Network transport error: {err_clean}", True

        return 500, "service_error", f"Gemini transport error: {err_clean}", True

    def generate(
        self,
        prompt: str,
        system_instruction: str = "",
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        timeout: Optional[int] = None,
        response_schema: Optional[Type[BaseModel]] = None,
    ) -> GeminiProviderResult:
        """
        Single bounded transport path using the supported `google-genai` SDK.
        Never spoofs Gemini provenance when credentials are missing or transport fails.
        """
        req_timeout = self._get_timeout(timeout)
        target_model = (model or self._get_default_model()).strip()

        if not self._is_supported_model(target_model):
            return GeminiProviderResult(
                success=False,
                ai_provider="deterministic_engine",
                provider="deterministic_engine",
                model_used=None,
                model=None,
                transport_timeout=req_timeout,
                provider_outcome="unsupported_model",
                source_mode="deterministic_fallback",
                error=f"Unsupported Gemini model '{target_model}'.",
                status_code=400,
                is_fallback=True,
                attempts=0,
            )

        api_key = self._get_api_key()
        if not api_key:
            logger.debug("GEMINI_API_KEY missing or placeholder; returning deterministic fallback indicator.")
            return GeminiProviderResult(
                success=False,
                ai_provider="deterministic_engine",
                provider="deterministic_engine",
                model_used=None,
                model=None,
                transport_timeout=req_timeout,
                provider_outcome="missing_credentials",
                source_mode="deterministic_fallback",
                error="GEMINI_API_KEY is not configured or uses placeholder value",
                status_code=401,
                is_fallback=True,
                attempts=0,
            )

        try:
            from google import genai
            from google.genai import types
        except ImportError:
            logger.warning("google-genai SDK is not installed; returning deterministic fallback outcome.")
            return GeminiProviderResult(
                success=False,
                ai_provider="deterministic_engine",
                provider="deterministic_engine",
                model_used=None,
                model=None,
                transport_timeout=req_timeout,
                provider_outcome="sdk_not_installed",
                source_mode="deterministic_fallback",
                error="google-genai SDK not installed",
                status_code=501,
                is_fallback=True,
                attempts=0,
            )

        max_retries = self._get_max_retries()
        attempt = 0
        last_error = ""
        last_status = None
        last_outcome = "service_error"

        while attempt <= max_retries:
            attempt += 1
            try:
                http_opts = types.HttpOptions(timeout=req_timeout * 1000)
                client = genai.Client(api_key=api_key, http_options=http_opts)
                config_kwargs: Dict[str, Any] = {
                    "temperature": temperature,
                    "max_output_tokens": max_tokens,
                }
                if system_instruction:
                    config_kwargs["system_instruction"] = system_instruction
                if response_schema is not None:
                    config_kwargs["response_mime_type"] = "application/json"

                config = types.GenerateContentConfig(**config_kwargs)
                response = client.models.generate_content(
                    model=target_model,
                    contents=prompt,
                    config=config,
                )

                raw_text = getattr(response, "text", None)
                if raw_text and str(raw_text).strip():
                    return GeminiProviderResult(
                        success=True,
                        text=str(raw_text).strip(),
                        ai_provider="google-gemini",
                        provider="google-gemini",
                        model_used=target_model,
                        model=target_model,
                        transport_timeout=req_timeout,
                        provider_outcome="success",
                        source_mode="live_gemini",
                        status_code=200,
                        is_fallback=False,
                        attempts=attempt,
                    )

                return GeminiProviderResult(
                    success=False,
                    ai_provider="deterministic_engine",
                    provider="deterministic_engine",
                    model_used=None,
                    model=None,
                    transport_timeout=req_timeout,
                    provider_outcome="service_error",
                    source_mode="deterministic_fallback",
                    error="Gemini returned empty response text",
                    status_code=204,
                    is_fallback=True,
                    attempts=attempt,
                )

            except Exception as exc:
                last_status, last_outcome, last_error, retryable = self._classify_sdk_error(
                    exc, target_model, req_timeout
                )
                logger.warning(
                    f"Gemini transport failure on attempt {attempt}/{max_retries + 1} "
                    f"[{last_outcome}/{last_status}]: {last_error}"
                )
                if not retryable or attempt > max_retries:
                    break
                # Bounded backoff capped cleanly
                time.sleep(min(0.25 * attempt, 1.0))

        return GeminiProviderResult(
            success=False,
            ai_provider="deterministic_engine",
            provider="deterministic_engine",
            model_used=None,
            model=None,
            transport_timeout=req_timeout,
            provider_outcome=last_outcome,
            source_mode="deterministic_fallback",
            error=redact_sensitive(last_error),
            status_code=last_status,
            is_fallback=True,
            attempts=attempt,
        )


# Global singleton client instance
gemini_client = GeminiClient()


def call_gemini(
    prompt: str,
    system_instruction: str = "",
    model: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 2048,
    timeout: Optional[int] = None,
) -> Optional[str]:
    """Convenience wrapper returning generated text or None on failure/fallback."""
    result = gemini_client.generate(
        prompt=prompt,
        system_instruction=system_instruction,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
    )
    return result.text if result.success else None


def call_gemini_with_provenance(
    prompt: str,
    system_instruction: str = "",
    model: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 2048,
    timeout: Optional[int] = None,
) -> GeminiProviderResult:
    """Invokes Gemini and returns full GeminiProviderResult with provenance metadata."""
    return gemini_client.generate(
        prompt=prompt,
        system_instruction=system_instruction,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
    )


def call_gemini_json(
    prompt: str,
    system_instruction: str = "",
    model: Optional[str] = None,
    temperature: float = 0.2,
    timeout: Optional[int] = None,
    expected_schema: Optional[Type[BaseModel]] = None,
) -> Optional[dict]:
    """
    Calls Gemini expecting structured JSON. Safely cleans Markdown fences and validates schema.
    Returns parsed dictionary or None on failure.
    """
    result = call_gemini_json_with_provenance(
        prompt=prompt,
        system_instruction=system_instruction,
        model=model,
        temperature=temperature,
        timeout=timeout,
        expected_schema=expected_schema,
    )
    return result.data if result.success else None


def call_gemini_json_with_provenance(
    prompt: str,
    system_instruction: str = "",
    model: Optional[str] = None,
    temperature: float = 0.2,
    timeout: Optional[int] = None,
    expected_schema: Optional[Type[BaseModel]] = None,
) -> GeminiProviderResult:
    """
    Calls Gemini expecting structured JSON with full provenance metadata and strict schema validation.
    """
    json_system = (
        (system_instruction + "\n\n" if system_instruction else "")
        + "CRITICAL: You MUST respond ONLY with valid JSON conforming to the requested schema. "
        "Do not include any preamble, commentary, or text outside the JSON block."
    )

    result = gemini_client.generate(
        prompt=prompt,
        system_instruction=json_system,
        model=model,
        temperature=temperature,
        max_tokens=4096,
        timeout=timeout,
        response_schema=expected_schema,
    )

    if not result.success or not result.text:
        return result

    cleaned = result.text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    try:
        parsed_dict = json.loads(cleaned)
    except json.JSONDecodeError as jde:
        return GeminiProviderResult(
            success=False,
            ai_provider="deterministic_engine",
            provider="deterministic_engine",
            model_used=None,
            model=None,
            transport_timeout=result.transport_timeout,
            provider_outcome="malformed_json",
            source_mode="deterministic_fallback",
            error=redact_sensitive(f"Malformed JSON response from provider: {jde}"),
            status_code=422,
            is_fallback=True,
            attempts=result.attempts,
        )

    if not isinstance(parsed_dict, dict):
        return GeminiProviderResult(
            success=False,
            ai_provider="deterministic_engine",
            provider="deterministic_engine",
            model_used=None,
            model=None,
            transport_timeout=result.transport_timeout,
            provider_outcome="malformed_json",
            source_mode="deterministic_fallback",
            error="Provider JSON root must be a JSON object",
            status_code=422,
            is_fallback=True,
            attempts=result.attempts,
        )

    if expected_schema is not None:
        try:
            expected_schema.model_validate(parsed_dict)
        except ValidationError as ve:
            return GeminiProviderResult(
                success=False,
                ai_provider="deterministic_engine",
                provider="deterministic_engine",
                model_used=None,
                model=None,
                transport_timeout=result.transport_timeout,
                provider_outcome="schema_error",
                source_mode="deterministic_fallback",
                error=redact_sensitive(f"Structured response failed schema validation: {ve}"),
                status_code=422,
                is_fallback=True,
                attempts=result.attempts,
            )

    result.data = parsed_dict
    return result
