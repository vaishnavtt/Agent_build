"""Regression test suite for BRIEF-2-02: Modernize Gemini API Boundary.

Uses mocked `google.genai` SDK transport and synthetic credentials to verify:
1. Missing credentials handling
2. Invalid credentials handling (HTTP 401/403)
3. Request timeout handling
4. Rate limit / quota handling (HTTP 429)
5. Provider service error (HTTP 500/503)
6. Malformed JSON handling
7. Invalid structured response (schema validation failure)
8. Partial / deterministic fallback handling without Gemini spoofing
9. SDK absence (`ImportError`) handling
10. Successful mocked Gemini response with provenance (`source_mode`, `model`)
11. Credential and log redaction (no leaked API keys or tokens)
12. Health endpoint availability during Gemini unavailability
"""

import json
import sys
import types
from unittest.mock import patch, MagicMock
from pydantic import BaseModel, Field
from fastapi.testclient import TestClient

from app.main import app
from app.core.config import settings
from app.core.gemini_client import (
    GeminiClient,
    gemini_client,
    call_gemini_json,
    call_gemini_json_with_provenance,
    redact_sensitive,
    GeminiProviderResult,
)

client = TestClient(app)


class SampleSchema(BaseModel):
    title: str = Field(..., min_length=1)
    score: int = Field(..., ge=0)


def _fake_genai_modules(generate_side_effect=None, generate_return=None):
    """Creates minimal fake google.genai and google.genai.types modules for isolated tests."""
    fake_models = MagicMock()
    if generate_side_effect is not None:
        fake_models.generate_content.side_effect = generate_side_effect
    elif generate_return is not None:
        fake_models.generate_content.return_value = generate_return

    fake_client_inst = MagicMock()
    fake_client_inst.models = fake_models

    fake_genai = types.ModuleType("google.genai")
    fake_genai.Client = MagicMock(return_value=fake_client_inst)

    fake_types = types.ModuleType("google.genai.types")
    fake_types.HttpOptions = MagicMock(side_effect=lambda **kw: kw)
    fake_types.GenerateContentConfig = MagicMock(side_effect=lambda **kw: kw)
    fake_genai.types = fake_types

    fake_google = types.ModuleType("google")
    fake_google.genai = fake_genai
    return {"google": fake_google, "google.genai": fake_genai, "google.genai.types": fake_types}, fake_genai


# ---------------------------------------------------------------------------
# 1. Missing Credentials
# ---------------------------------------------------------------------------
def test_gemini_missing_credentials():
    """Verify missing or placeholder GEMINI_API_KEY returns deterministic fallback without crashing."""
    with patch.object(settings, "GEMINI_API_KEY", ""):
        c = GeminiClient()
        result = c.generate("Test prompt")
        assert not result.success
        assert result.is_fallback
        assert result.ai_provider == "deterministic_engine"
        assert result.source_mode == "deterministic_fallback"
        assert result.provider_outcome == "missing_credentials"
        assert result.model_used is None
        assert "not configured" in result.error.lower()

    with patch.object(settings, "GEMINI_API_KEY", "your_gemini_api_key_here"):
        c = GeminiClient()
        result = c.generate("Test prompt")
        assert not result.success
        assert result.is_fallback
        assert result.provider_outcome == "missing_credentials"


# ---------------------------------------------------------------------------
# 2. Invalid Credentials (Non-Retryable)
# ---------------------------------------------------------------------------
def test_gemini_invalid_credentials():
    """Verify HTTP 401/403 authentication failures fail immediately without retries or key leakage."""
    fake_key = "AIzaSyD-InvalidKeySample123456789012"
    mods, fake_genai = _fake_genai_modules(
        generate_side_effect=Exception(f"403 PERMISSION_DENIED: API key not valid for key={fake_key}")
    )
    with patch.object(settings, "GEMINI_API_KEY", fake_key):
        with patch.object(settings, "GEMINI_MAX_RETRIES", 2):
            with patch.dict(sys.modules, mods):
                c = GeminiClient()
                result = c.generate("Hello", model="gemini-2.5-flash")
                assert not result.success
                assert result.status_code == 401
                assert result.provider_outcome == "auth_error"
                assert result.attempts == 1  # Non-retryable
                assert fake_key not in result.error


# ---------------------------------------------------------------------------
# 3. Request Timeout (Retryable within bound)
# ---------------------------------------------------------------------------
def test_gemini_request_timeout():
    """Verify socket/request timeouts retry boundedly and return fallback provenance."""
    mods, _ = _fake_genai_modules(generate_side_effect=TimeoutError("The read operation timed out"))
    with patch.object(settings, "GEMINI_API_KEY", "dummy_key_val_123456"):
        with patch.object(settings, "GEMINI_MAX_RETRIES", 1):
            with patch("time.sleep"):
                with patch.dict(sys.modules, mods):
                    c = GeminiClient()
                    result = c.generate("Hello", model="gemini-2.5-flash", timeout=5)
                    assert not result.success
                    assert result.status_code == 408
                    assert result.provider_outcome == "timeout"
                    assert result.transport_timeout == 5
                    assert result.attempts == 2
                    assert result.model_used is None


# ---------------------------------------------------------------------------
# 4. Rate Limit / Quota Handling (HTTP 429)
# ---------------------------------------------------------------------------
def test_gemini_rate_limit():
    """Verify HTTP 429 rate limit retries boundedly and returns structured rate_limited outcome."""
    mods, _ = _fake_genai_modules(
        generate_side_effect=Exception("429 RESOURCE_EXHAUSTED: Rate limit exceeded")
    )
    with patch.object(settings, "GEMINI_API_KEY", "dummy_key_val_123456"):
        with patch.object(settings, "GEMINI_MAX_RETRIES", 1):
            with patch("time.sleep"):
                with patch.dict(sys.modules, mods):
                    c = GeminiClient()
                    result = c.generate("Hello", model="gemini-2.5-flash")
                    assert not result.success
                    assert result.status_code == 429
                    assert result.provider_outcome == "rate_limited"
                    assert result.is_fallback


# ---------------------------------------------------------------------------
# 5. Provider Service Error (HTTP 500/503)
# ---------------------------------------------------------------------------
def test_gemini_provider_service_error():
    """Verify provider 503 errors are captured with safe status codes and fallback state."""
    mods, _ = _fake_genai_modules(
        generate_side_effect=Exception("503 UNAVAILABLE: Service Unavailable")
    )
    with patch.object(settings, "GEMINI_API_KEY", "dummy_key_val_123456"):
        with patch.object(settings, "GEMINI_MAX_RETRIES", 0):
            with patch.dict(sys.modules, mods):
                c = GeminiClient()
                result = c.generate("Hello", model="gemini-2.5-flash")
                assert not result.success
                assert result.status_code == 503
                assert result.provider_outcome == "service_error"
                assert result.source_mode == "deterministic_fallback"


# ---------------------------------------------------------------------------
# 6. Malformed JSON Handling
# ---------------------------------------------------------------------------
def test_gemini_malformed_json_handling():
    """Verify unparseable JSON from LLM returns malformed_json without crashing."""
    mock_res = GeminiProviderResult(
        success=True,
        text="Here is your JSON: { title: unquoted, broken: [1, 2",
        ai_provider="google-gemini",
        model_used="gemini-2.5-flash",
    )

    with patch.object(gemini_client, "generate", return_value=mock_res):
        parsed = call_gemini_json("Return JSON")
        assert parsed is None

        provenance = call_gemini_json_with_provenance("Return JSON")
        assert not provenance.success
        assert provenance.provider_outcome == "malformed_json"
        assert provenance.ai_provider == "deterministic_engine"
        assert provenance.model_used is None


# ---------------------------------------------------------------------------
# 7. Invalid Structured Response (Schema Validation Failure)
# ---------------------------------------------------------------------------
def test_gemini_schema_validation_failure():
    """Verify structured response failing Pydantic schema validation is caught."""
    mock_invalid_schema = json.dumps({"title": "", "score": -10})
    mock_res = GeminiProviderResult(
        success=True,
        text=mock_invalid_schema,
        ai_provider="google-gemini",
        model_used="gemini-2.5-flash",
    )

    with patch.object(gemini_client, "generate", return_value=mock_res):
        res = call_gemini_json_with_provenance("Return sample", expected_schema=SampleSchema)
        assert not res.success
        assert res.status_code == 422
        assert res.provider_outcome == "schema_error"
        assert "schema validation" in res.error.lower()


# ---------------------------------------------------------------------------
# 8. Partial / Deterministic Fallback Handling
# ---------------------------------------------------------------------------
def test_gemini_partial_deterministic_fallback():
    """Verify when Gemini fails or returns partial invalid data, fallback does NOT spoof Gemini provenance."""
    from app.services.requirement_analysis_service import RequirementAnalysisService

    with patch("app.services.requirement_analysis_service.call_gemini_json", return_value=None):
        service = RequirementAnalysisService()
        plan = service.analyze_requirements(
            "Create an AI agent that reads PDF resumes, extracts candidate skills, compares with a job description, and generates an evaluation report."
        )

        assert plan.status == "ready"
        assert plan.ai_provider == "deterministic_engine"
        assert plan.source_mode == "deterministic_fallback"
        assert plan.model_used is None
        assert len(plan.tasks) >= 3


# ---------------------------------------------------------------------------
# 9. SDK Absence Handling (ImportError)
# ---------------------------------------------------------------------------
def test_gemini_sdk_absence_handling():
    """Verify system degrades gracefully if google-genai SDK is not installed."""
    with patch.object(settings, "GEMINI_API_KEY", "dummy_key_val_123456"):
        with patch.dict(sys.modules, {"google.genai": None, "google": None}):
            c = GeminiClient()
            result = c.generate("Hello", model="gemini-2.5-flash")
            assert not result.success
            assert result.status_code == 501
            assert result.provider_outcome == "sdk_not_installed"
            assert result.source_mode == "deterministic_fallback"


# ---------------------------------------------------------------------------
# 10. Successful Mocked Gemini Response
# ---------------------------------------------------------------------------
def test_gemini_successful_mocked_response():
    """Verify valid response from google.genai SDK is parsed cleanly with provenance."""
    sample_data = {
        "project_objective": "Candidate Evaluation Pipeline",
        "inputs": ["PDF Resume"],
        "processing": ["Extract skills"],
        "outputs": ["Report"],
        "tools": [],
        "constraints": [],
    }
    fake_resp = MagicMock()
    fake_resp.text = f"```json\n{json.dumps(sample_data)}\n```"
    mods, _ = _fake_genai_modules(generate_return=fake_resp)

    with patch.object(settings, "GEMINI_API_KEY", "dummy_key_val_123456"):
        with patch.dict(sys.modules, mods):
            res = call_gemini_json_with_provenance("Return plan", model="gemini-2.5-flash")
            assert res.success
            assert res.ai_provider == "google-gemini"
            assert res.model_used == "gemini-2.5-flash"
            assert res.source_mode == "live_gemini"
            assert res.provider_outcome == "success"
            assert res.data["project_objective"] == "Candidate Evaluation Pipeline"


# ---------------------------------------------------------------------------
# 11. Credential and Sensitive Log Redaction
# ---------------------------------------------------------------------------
def test_gemini_sensitive_redaction():
    """Verify redaction utility masks API keys and authorization headers."""
    raw_log = (
        "Failed request to https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash"
        "?key=AIzaSyD-FakeSecretKeyForTesting12345678 with Bearer secret_token_xyz987654 and "
        "header x-goog-api-key: my_google_api_key_value"
    )
    redacted = redact_sensitive(raw_log)

    assert "AIzaSyD-FakeSecretKeyForTesting12345678" not in redacted
    assert "secret_token_xyz987654" not in redacted
    assert "my_google_api_key_value" not in redacted
    assert "[REDACTED]" in redacted or "[REDACTED_API_KEY]" in redacted


# ---------------------------------------------------------------------------
# 12. Health Endpoint Availability During Gemini Unavailability
# ---------------------------------------------------------------------------
def test_health_endpoint_available_during_gemini_failure():
    """Verify /api/v1/health returns 200 OK even when Gemini API is completely down/misconfigured."""
    with patch.object(settings, "GEMINI_API_KEY", "INVALID_KEY_123"):
        with patch("app.core.gemini_client.call_gemini", side_effect=Exception("Gemini network down")):
            response = client.get("/api/v1/health")
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "ok"
            assert data["database"] == "connected"
            assert data["service"] == "AgentForge AI"
