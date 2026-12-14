import json

import httpx
import pytest

from examples import member6_gemini_compatibility as probe


def test_probe_requires_explicit_live_flag(monkeypatch, capsys):
    def forbidden(*_args, **_kwargs):
        pytest.fail("The offline command must not load credentials or send a request.")

    monkeypatch.setattr(probe, "dotenv_values", forbidden)
    monkeypatch.setattr(probe, "_load_sdk", forbidden)
    monkeypatch.setattr("sys.argv", ["gemini_compatibility", "connectivity"])

    assert probe.main() == 0
    assert "Live request disabled" in capsys.readouterr().out


@pytest.mark.parametrize("phase", ["connectivity", "structured"])
@pytest.mark.parametrize("status", [200, 307, 503])
def test_probe_sends_only_one_minimal_request(monkeypatch, tmp_path, capsys, phase, status):
    pytest.importorskip("google.genai")
    private = "synthetic-provider-secret"
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"GEMINI_API_KEY={private}\nGEMINI_DIAGNOSIS_MODEL=gemini-3.5-flash-lite\n", encoding="utf-8",
    )
    monkeypatch.setattr(probe, "_ROOT_ENV", env_file)
    monkeypatch.setenv("GEMINI_API_KEY", "different-inherited-test-key")
    monkeypatch.setenv("GEMINI_DIAGNOSIS_MODEL", "different-inherited-test-model")
    monkeypatch.setattr("sys.argv", ["gemini_compatibility", phase, "--live"])
    calls = []

    def intercept(_transport, request):
        calls.append(request)
        if status == 200:
            answer = "OK" if phase == "connectivity" else '{"answer":"OK"}'
            body = {"candidates": [{"content": {"role": "model", "parts": [{"text": answer}]}}]}
        else:
            body = {"error": {"code": status, "status": "UNAVAILABLE", "message": private, "details": [
                {"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                 "reason": "SERVICE_DISABLED", "metadata": {"secret": private}},
                {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": private},
                {"@type": "type.googleapis.com/google.rpc.BadRequest", "fieldViolations": [
                    {"field": "generation_config.response_json_schema.properties.answer", "description": private},
                    {"field": private},
                ]},
            ]}}
        return httpx.Response(status, json=body, request=request, headers={"location": "https://example.invalid"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", intercept)

    assert probe.main() == (0 if status == 200 else 1)
    output = capsys.readouterr().out
    assert private not in output
    result = json.loads(output)
    assert result["http_status"] == status
    assert result["requests"] == 1
    if status == 200:
        assert result["validated"] is True
    if status == 503:
        assert result["error_details"]["reasons"] == ["SERVICE_DISABLED"]
        assert result["error_details"]["rejected_fields"] == ["generationConfig.responseJsonSchema.properties.answer"]
    request, = calls
    assert request.method == "POST"
    assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert request.headers["x-goog-api-key"] == private
    assert request.extensions["timeout"] == dict.fromkeys(("connect", "read", "write", "pool"), 8.0)
    payload = json.loads(request.content)
    prompt = "Reply with the single word OK." if phase == "connectivity" else 'Return a JSON object with "answer" set to "OK".'
    assert payload.pop("contents") == [{"role": "user", "parts": [{"text": prompt}]}]
    config = payload.pop("generationConfig", {})
    assert payload == {}
    if phase == "connectivity":
        assert config == {}
    else:
        assert config == {
            "responseMimeType": "application/json",
            "responseJsonSchema": {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]},
        }
