"""Gemini AI Client - Modernized Google Gemini API integration for Member 2.

Supports:
- Modern google-genai SDK (v3+) with bounded HTTPS/REST fallback.
- Centralized configuration via app.core.config.settings.
- Bounded retries for transient errors (HTTP 429, 503, connection timeouts).
- Immediate failure for non-retryable errors (HTTP 401, 403, 400, 404).
- Automatic redaction of sensitive credentials, API keys, and authorization headers.
- Structured response validation against application schemas.
- Provider provenance tracking ("google-gemini", "mock", "deterministic_engine").
- Safe deterministic fallback behavior without spoofing Gemini provenance.
- Server-side only key management (never sent to client/frontend).
"""

from typing import Optional, Dict, Any, Tuple, List, Type
import logging
import json
import re
import time
import urllib.request
import urllib.error
from dataclasses import dataclass, field
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

# Patterns for sensitive data redaction
REDACTION_PATTERNS = [
    (re.compile(r"(key=)([A-Za-z0-9_-]{10,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(api[_-]?key[\"']?\s*[:=]\s*[\"']?)([A-Za-z0-9_-]{10,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(AIza[0-9A-Za-z-_]{35})"), "[REDACTED_API_KEY]"),
    (re.compile(r"(Bearer\s+)([A-Za-z0-9._-]{10,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(x-goog-api-key:\s*)([A-Za-z0-9_-]+)", re.IGNORECASE), r"\1[REDACTED]"),
]


def redact_sensitive(text: str) -> str:
    """Sanitizes text by masking API keys and authorization tokens."""
    if not text:
        return text
    sanitized = text
    for pattern, replacement in REDACTION_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


@dataclass
class GeminiProviderResult:
    """Container tracking provider execution details, provenance, and payload."""

    success: bool
    text: Optional[str] = None
    data: Optional[Dict[str, Any]] = None
    ai_provider: str = "google-gemini"  # "google-gemini" | "mock" | "deterministic_engine"
    model_used: Optional[str] = None
    error: Optional[str] = None
    status_code: Optional[int] = None
    is_fallback: bool = False
    attempts: int = 1


class GeminiClient:
    """Bounded, resilient client interface for Google Gemini API."""

    def __init__(self):
        pass

    def _get_api_key(self) -> Optional[str]:
        from app.core.config import settings
        key = getattr(settings, "GEMINI_API_KEY", "").strip()
        if not key or key == "your_gemini_api_key_here":
            return None
        return key

    def _get_default_model(self) -> str:
        from app.core.config import settings
        return getattr(settings, "GEMINI_DEFAULT_MODEL", "gemini-1.5-pro")

    def _get_timeout(self, override_timeout: Optional[int] = None) -> int:
        if override_timeout is not None:
            return override_timeout
        from app.core.config import settings
        return getattr(settings, "GEMINI_REQUEST_TIMEOUT_SECONDS", 30)

    def _get_max_retries(self) -> int:
        from app.core.config import settings
        return getattr(settings, "GEMINI_MAX_RETRIES", 2)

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
        Executes generation against Gemini with timeout, retries, and error isolation.
        Returns a GeminiProviderResult.
        """
        api_key = self._get_api_key()
        if not api_key:
            logger.debug("GEMINI_API_KEY missing or placeholder. Skipping provider call.")
            return GeminiProviderResult(
                success=False,
                error="GEMINI_API_KEY is not configured or uses placeholder value",
                ai_provider="deterministic_engine",
                is_fallback=True,
            )

        target_model = model or self._get_default_model()
        req_timeout = self._get_timeout(timeout)
        max_retries = self._get_max_retries()

        # Try google.genai modern SDK first
        result = self._call_with_genai_sdk(
            api_key=api_key,
            model=target_model,
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=req_timeout,
            max_retries=max_retries,
        )

        if result.success:
            return result

        # If SDK call failed for a retryable/transport reason, or SDK was missing, try bounded REST fallback
        if result.status_code in (401, 403, 400, 404):
            # Non-retryable credentials or model errors should not be retried via REST
            return result

        logger.debug(f"SDK attempt returned error ({result.error}). Attempting REST transport fallback.")
        rest_result = self._call_with_rest(
            api_key=api_key,
            model=target_model,
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=req_timeout,
            max_retries=max_retries,
        )

        if rest_result.success:
            return rest_result

        return rest_result

    def _call_with_genai_sdk(
        self,
        api_key: str,
        model: str,
        prompt: str,
        system_instruction: str,
        temperature: float,
        max_tokens: int,
        timeout: int,
        max_retries: int,
    ) -> GeminiProviderResult:
        """Calls Google Gemini using the official modern google.genai SDK."""
        try:
            from google import genai
            from google.genai import types
        except ImportError:
            logger.debug("google.genai SDK not installed. Falling back to REST transport.")
            return GeminiProviderResult(
                success=False,
                error="google.genai SDK not installed",
                status_code=501,
            )

        attempt = 0
        last_error = ""
        last_status = None

        while attempt <= max_retries:
            attempt += 1
            try:
                client = genai.Client(api_key=api_key)
                config = types.GenerateContentConfig(
                    temperature=temperature,
                    max_output_tokens=max_tokens,
                    system_instruction=system_instruction or None,
                )
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=config,
                )
                if response and hasattr(response, "text") and response.text:
                    return GeminiProviderResult(
                        success=True,
                        text=response.text.strip(),
                        ai_provider="google-gemini",
                        model_used=model,
                        attempts=attempt,
                        is_fallback=False,
                    )
                return GeminiProviderResult(
                    success=False,
                    error="Gemini returned empty response text",
                    status_code=204,
                    attempts=attempt,
                )

            except Exception as exc:
                err_raw = str(exc)
                err_clean = redact_sensitive(err_raw)
                err_lower = err_raw.lower()

                # Determine HTTP / error status
                if "401" in err_lower or "403" in err_lower or "api_key" in err_lower or "unauthenticated" in err_lower:
                    last_status = 401
                    last_error = f"Authentication failure: {err_clean}"
                    logger.warning(f"Gemini API authentication failed: {err_clean}")
                    # Non-retryable
                    return GeminiProviderResult(
                        success=False,
                        error=last_error,
                        status_code=last_status,
                        attempts=attempt,
                    )
                elif "404" in err_lower or "not_found" in err_lower:
                    last_status = 404
                    last_error = f"Model '{model}' not found: {err_clean}"
                    logger.warning(last_error)
                    # Non-retryable
                    return GeminiProviderResult(
                        success=False,
                        error=last_error,
                        status_code=last_status,
                        attempts=attempt,
                    )
                elif "429" in err_lower or "quota" in err_lower or "resource_exhausted" in err_lower:
                    last_status = 429
                    last_error = f"Rate limit / quota exceeded: {err_clean}"
                    logger.warning(f"Gemini API rate limit on attempt {attempt}: {err_clean}")
                elif "timeout" in err_lower or "timed out" in err_lower:
                    last_status = 408
                    last_error = f"Request timed out: {err_clean}"
                    logger.warning(f"Gemini request timeout on attempt {attempt}: {err_clean}")
                elif "500" in err_lower or "502" in err_lower or "503" in err_lower or "service unavailable" in err_lower:
                    last_status = 503
                    last_error = f"Provider service error: {err_clean}"
                    logger.warning(f"Gemini service error on attempt {attempt}: {err_clean}")
                else:
                    last_status = 500
                    last_error = f"Gemini error: {err_clean}"
                    logger.warning(f"Gemini SDK exception on attempt {attempt}: {err_clean}")

                if attempt <= max_retries:
                    time.sleep(0.5 * attempt)

        return GeminiProviderResult(
            success=False,
            error=last_error,
            status_code=last_status,
            attempts=attempt,
        )

    def _call_with_rest(
        self,
        api_key: str,
        model: str,
        prompt: str,
        system_instruction: str,
        temperature: float,
        max_tokens: int,
        timeout: int,
        max_retries: int,
    ) -> GeminiProviderResult:
        """Calls Google Gemini REST API directly using bounded urllib."""
        attempt = 0
        last_error = ""
        last_status = None

        full_prompt = f"System Instructions: {system_instruction}\n\nTask: {prompt}" if system_instruction else prompt
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
            f":generateContent?key={api_key}"
        )
        payload = {
            "contents": [{"parts": [{"text": full_prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        encoded_data = json.dumps(payload).encode("utf-8")

        while attempt <= max_retries:
            attempt += 1
            try:
                req = urllib.request.Request(
                    url,
                    data=encoded_data,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    resp_data = json.loads(resp.read().decode("utf-8"))
                    candidates = resp_data.get("candidates", [])
                    if candidates:
                        parts = candidates[0].get("content", {}).get("parts", [])
                        if parts and "text" in parts[0]:
                            return GeminiProviderResult(
                                success=True,
                                text=parts[0]["text"].strip(),
                                ai_provider="google-gemini",
                                model_used=model,
                                attempts=attempt,
                                is_fallback=False,
                            )
                    return GeminiProviderResult(
                        success=False,
                        error="REST response contained no candidate parts",
                        status_code=204,
                        attempts=attempt,
                    )

            except urllib.error.HTTPError as http_err:
                last_status = http_err.code
                safe_reason = redact_sensitive(str(http_err.reason))
                if http_err.code in (401, 403):
                    last_error = f"Authentication failure (HTTP {http_err.code}): {safe_reason}"
                    logger.warning(redact_sensitive(f"Gemini REST API authentication error: {last_error}"))
                    return GeminiProviderResult(
                        success=False,
                        error=last_error,
                        status_code=last_status,
                        attempts=attempt,
                    )
                elif http_err.code == 404:
                    last_error = f"Model '{model}' not found (HTTP 404)"
                    logger.warning(last_error)
                    return GeminiProviderResult(
                        success=False,
                        error=last_error,
                        status_code=last_status,
                        attempts=attempt,
                    )
                elif http_err.code == 429:
                    last_error = f"Rate limit reached (HTTP 429): {safe_reason}"
                    logger.warning(last_error)
                elif http_err.code in (500, 502, 503, 504):
                    last_error = f"Provider service error (HTTP {http_err.code}): {safe_reason}"
                    logger.warning(last_error)
                else:
                    last_error = f"HTTP error {http_err.code}: {safe_reason}"
                    logger.warning(last_error)

            except urllib.error.URLError as url_err:
                safe_reason = redact_sensitive(str(url_err.reason))
                last_status = 408 if "timeout" in safe_reason.lower() else 503
                last_error = f"Connection error: {safe_reason}"
                logger.warning(f"Gemini REST connection error on attempt {attempt}: {last_error}")

            except TimeoutError as to_err:
                last_status = 408
                last_error = f"Request timed out after {timeout}s"
                logger.warning(last_error)

            except Exception as e:
                safe_e = redact_sensitive(str(e))
                last_status = 500
                last_error = f"REST transport error: {safe_e}"
                logger.warning(last_error)

            if attempt <= max_retries and last_status not in (401, 403, 404):
                time.sleep(0.5 * attempt)

        return GeminiProviderResult(
            success=False,
            error=last_error,
            status_code=last_status,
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
    """
    Backward-compatible convenience wrapper for text generation.
    Returns generated text or None if call fails.
    """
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
    Calls Gemini expecting structured JSON. Safely cleans Markdown blocks.
    Validates against schema if provided.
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
    Calls Gemini expecting structured JSON with full provenance metadata.
    Handles JSON parsing, schema validation, and error reporting.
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
        # Attempt fallback regex extraction
        match = re.search(r"(\{.*\})", cleaned, re.DOTALL)
        if match:
            try:
                parsed_dict = json.loads(match.group(1))
            except Exception:
                return GeminiProviderResult(
                    success=False,
                    error=f"Malformed JSON response: {jde}",
                    status_code=422,
                    ai_provider=result.ai_provider,
                    model_used=result.model_used,
                    attempts=result.attempts,
                )
        else:
            return GeminiProviderResult(
                success=False,
                error=f"Malformed JSON response: {jde}",
                status_code=422,
                ai_provider=result.ai_provider,
                model_used=result.model_used,
                attempts=result.attempts,
            )

    # Optional schema validation
    if expected_schema and isinstance(parsed_dict, dict):
        try:
            expected_schema.model_validate(parsed_dict)
        except ValidationError as ve:
            return GeminiProviderResult(
                success=False,
                error=f"Structured response failed schema validation: {ve}",
                status_code=422,
                ai_provider=result.ai_provider,
                model_used=result.model_used,
                attempts=result.attempts,
            )

    result.data = parsed_dict
    return result
