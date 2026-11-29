"""Regression test suite for Task 2: Modernize Gemini API Boundary.

Tests:
1. Missing credentials handling
2. Invalid credentials handling (HTTP 401/403)
3. Request timeout handling
4. Rate limit / quota handling (HTTP 429)
5. Provider service error (HTTP 500/503)
6. Malformed JSON handling
7. Invalid structured response (schema validation failure)
8. Partial / deterministic fallback handling
9. SDK absence (ImportError handling)
10. Successful mocked Gemini response
11. Credential and log redaction (no leaked API keys or tokens)
12. Health endpoint availability during Gemini unavailability
"""

import pytest
from unittest.mock import patch, MagicMock
import json
import urllib.error
from pydantic import BaseModel, Field
from fastapi.testclient import TestClient

from app.main import app
from app.core.config import settings
from app.core.gemini_client import (
    GeminiClient,
    gemini_client,
    call_gemini,
    call_gemini_json,
    call_gemini_with_provenance,
    call_gemini_json_with_provenance,
    redact_sensitive,
    GeminiProviderResult,
)

client = TestClient(app)


class SampleSchema(BaseModel):
    title: str = Field(..., min_length=1)
    score: int = Field(..., ge=0)


# ---------------------------------------------------------------------------
# 1. Missing Credentials
# ---------------------------------------------------------------------------
def test_gemini_missing_credentials():
    """Verify missing or placeholder GEMINI_API_KEY returns fallback result without crashing."""
    with patch.object(settings, "GEMINI_API_KEY", ""):
        c = GeminiClient()
        result = c.generate("Test prompt")
        assert not result.success
        assert result.is_fallback
        assert result.ai_provider == "deterministic_engine"
        assert "not configured" in result.error.lower()

    with patch.object(settings, "GEMINI_API_KEY", "your_gemini_api_key_here"):
        c = GeminiClient()
        result = c.generate("Test prompt")
        assert not result.success
        assert result.is_fallback


# ---------------------------------------------------------------------------
# 2. Invalid Credentials
# ---------------------------------------------------------------------------
def test_gemini_invalid_credentials():
    """Verify HTTP 401/403 authentication failures fail immediately without leaking keys."""
    fake_key = "AIzaSyD-InvalidKeySample123456789012"
    with patch.object(settings, "GEMINI_API_KEY", fake_key):
        with patch.object(settings, "GEMINI_MAX_RETRIES", 1):
            with patch("urllib.request.urlopen") as mock_urlopen:
                # Simulate HTTP 403 Forbidden
                mock_urlopen.side_effect = urllib.error.HTTPError(
                    url="https://generativelanguage.googleapis.com",
                    code=403,
                    msg="Forbidden: API key not valid",
                    hdrs={},
                    fp=None,
                )
                c = GeminiClient()
                result = c._call_with_rest(
                    api_key=fake_key,
                    model="gemini-1.5-pro",
                    prompt="Hello",
                    system_instruction="",
                    temperature=0.2,
                    max_tokens=100,
                    timeout=5,
                    max_retries=1,
                )
                assert not result.success
                assert result.status_code == 403
                assert "authentication failure" in result.error.lower()
                # Ensure the real API key is redacted
                assert fake_key not in result.error


# ---------------------------------------------------------------------------
# 3. Request Timeout
# ---------------------------------------------------------------------------
def test_gemini_request_timeout():
    """Verify that socket/request timeouts are handled gracefully."""
    with patch.object(settings, "GEMINI_API_KEY", "dummy_key"):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("The read operation timed out")):
            c = GeminiClient()
            result = c._call_with_rest(
                api_key="dummy_key",
                model="gemini-1.5-pro",
                prompt="Hello",
                system_instruction="",
                temperature=0.2,
                max_tokens=100,
                timeout=2,
                max_retries=0,
            )
            assert not result.success
            assert result.status_code == 408
            assert "timed out" in result.error.lower()


# ---------------------------------------------------------------------------
# 4. Rate Limit / Quota Handling (HTTP 429)
# ---------------------------------------------------------------------------
def test_gemini_rate_limit():
    """Verify HTTP 429 rate limit is recognized with appropriate error status."""
    with patch.object(settings, "GEMINI_API_KEY", "dummy_key"):
        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.side_effect = urllib.error.HTTPError(
                url="https://generativelanguage.googleapis.com",
                code=429,
                msg="Too Many Requests: Rate limit exceeded",
                hdrs={},
                fp=None,
            )
            c = GeminiClient()
            result = c._call_with_rest(
                api_key="dummy_key",
                model="gemini-1.5-pro",
                prompt="Hello",
                system_instruction="",
                temperature=0.2,
                max_tokens=100,
                timeout=5,
                max_retries=0,
            )
            assert not result.success
            assert result.status_code == 429
            assert "rate limit" in result.error.lower()


# ---------------------------------------------------------------------------
# 5. Provider Service Error (HTTP 500/503)
# ---------------------------------------------------------------------------
def test_gemini_provider_service_error():
    """Verify provider 500/503 errors are captured with safe status codes."""
    with patch.object(settings, "GEMINI_API_KEY", "dummy_key"):
        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_urlopen.side_effect = urllib.error.HTTPError(
                url="https://generativelanguage.googleapis.com",
                code=503,
                msg="Service Unavailable: High load",
                hdrs={},
                fp=None,
            )
            c = GeminiClient()
            result = c._call_with_rest(
                api_key="dummy_key",
                model="gemini-1.5-pro",
                prompt="Hello",
                system_instruction="",
                temperature=0.2,
                max_tokens=100,
                timeout=5,
                max_retries=0,
            )
            assert not result.success
            assert result.status_code == 503
            assert "service error" in result.error.lower()


# ---------------------------------------------------------------------------
# 6. Malformed JSON Handling
# ---------------------------------------------------------------------------
def test_gemini_malformed_json_handling():
    """Verify that unparseable JSON from LLM is handled cleanly without crashing."""
    mock_bad_text = "Here is your JSON: { title: unquoted, broken: [1, 2"
    mock_res = GeminiProviderResult(
        success=True,
        text=mock_bad_text,
        ai_provider="google-gemini",
        model_used="gemini-1.5-pro",
    )

    with patch.object(gemini_client, "generate", return_value=mock_res):
        parsed = call_gemini_json("Return JSON")
        assert parsed is None

        provenance = call_gemini_json_with_provenance("Return JSON")
        assert not provenance.success
        assert "malformed json" in provenance.error.lower()


# ---------------------------------------------------------------------------
# 7. Invalid Structured Response (Schema Validation Failure)
# ---------------------------------------------------------------------------
def test_gemini_schema_validation_failure():
    """Verify structured response failing Pydantic schema validation is caught."""
    # Score is negative (violates ge=0) and title is empty
    mock_invalid_schema = json.dumps({"title": "", "score": -10})
    mock_res = GeminiProviderResult(
        success=True,
        text=mock_invalid_schema,
        ai_provider="google-gemini",
        model_used="gemini-1.5-pro",
    )

    with patch.object(gemini_client, "generate", return_value=mock_res):
        res = call_gemini_json_with_provenance("Return sample", expected_schema=SampleSchema)
        assert not res.success
        assert res.status_code == 422
        assert "schema validation" in res.error.lower()


# ---------------------------------------------------------------------------
# 8. Partial / Deterministic Fallback Handling
# ---------------------------------------------------------------------------
def test_gemini_partial_deterministic_fallback():
    """Verify that when Gemini is unreachable, service clearly tags deterministic fallback."""
    from app.services.requirement_analysis_service import RequirementAnalysisService

    with patch("app.services.requirement_analysis_service.call_gemini_json", return_value=None):
        service = RequirementAnalysisService()
        plan = service.analyze_requirements(
            "Create an AI agent that reads PDF resumes, extracts candidate skills, compares with a job description, and generates an evaluation report."
        )

        assert plan.status == "ready"
        assert plan.ai_provider == "deterministic_engine"
        assert plan.model_used is None  # Does NOT pretend it came from gemini-1.5-pro
        assert len(plan.tasks) >= 3


# ---------------------------------------------------------------------------
# 9. SDK Absence Handling (ImportError)
# ---------------------------------------------------------------------------
def test_gemini_sdk_absence_handling():
    """Verify system falls back smoothly if google.genai is not installed."""
    c = GeminiClient()
    with patch.dict("sys.modules", {"google.genai": None, "google": None}):
        result = c._call_with_genai_sdk(
            api_key="key",
            model="gemini-1.5-pro",
            prompt="Hello",
            system_instruction="",
            temperature=0.2,
            max_tokens=100,
            timeout=5,
            max_retries=0,
        )
        assert not result.success
        assert "not installed" in result.error.lower()


# ---------------------------------------------------------------------------
# 10. Successful Mocked Gemini Response
# ---------------------------------------------------------------------------
def test_gemini_successful_mocked_response():
    """Verify valid JSON response from Gemini is correctly parsed with provenance."""
    sample_data = {
        "project_objective": "Candidate Evaluation Pipeline",
        "inputs": ["PDF Resume"],
        "processing": ["Extract skills"],
        "outputs": ["Report"],
        "tools": [],
        "constraints": [],
    }
    mock_res = GeminiProviderResult(
        success=True,
        text=f"```json\n{json.dumps(sample_data)}\n```",
        ai_provider="google-gemini",
        model_used="gemini-1.5-pro",
    )

    with patch.object(gemini_client, "generate", return_value=mock_res):
        res = call_gemini_json_with_provenance("Return plan")
        assert res.success
        assert res.ai_provider == "google-gemini"
        assert res.model_used == "gemini-1.5-pro"
        assert res.data["project_objective"] == "Candidate Evaluation Pipeline"


# ---------------------------------------------------------------------------
# 11. Credential and Sensitive Log Redaction
# ---------------------------------------------------------------------------
def test_gemini_sensitive_redaction():
    """Verify redaction utility masks API keys and authorization headers."""
    raw_log = (
        "Failed request to https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-pro"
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
    # Simulate completely invalid Gemini credentials and broken network
    with patch.object(settings, "GEMINI_API_KEY", "INVALID_KEY_123"):
        with patch("app.core.gemini_client.call_gemini", side_effect=Exception("Gemini network down")):
            response = client.get("/api/v1/health")
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "ok"
            assert data["database"] == "connected"
            assert data["service"] == "AgentForge AI"
