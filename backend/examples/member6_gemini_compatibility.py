"""One opt-in synthetic Gemini compatibility probe. Each phase runs independently."""

import json
from argparse import ArgumentParser
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

import httpx
from dotenv import dotenv_values
from pydantic import ValidationError

from app.schemas.repair import RepairContract
from app.services.repair.gemini_diagnosis import _TIMEOUT_MS, _api_error, _load_sdk, _usage

_MODEL = "gemini-3.5-flash-lite"
_BASE_URL = "https://generativelanguage.googleapis.com"
_API_VERSION = "v1beta"
_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"
_JSON_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
}


class _ProbeAnswer(RepairContract):
    answer: str


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("connectivity", "structured"))
    parser.add_argument("--live", action="store_true", help="Allow one request for the explicitly selected phase.")
    args = parser.parse_args()
    if not args.live:
        print("Live request disabled. Use --live only after separate approval for the selected phase.")
        return 0

    config = dotenv_values(_ROOT_ENV, interpolate=False)
    key = (config.get("GEMINI_API_KEY") or "").strip()
    if not key or config.get("GEMINI_DIAGNOSIS_MODEL") != _MODEL:
        print("The root environment must contain the existing key and confirmed diagnosis model.")
        return 1
    try:
        genai, errors, types = _load_sdk()
    except ImportError:
        print("Google GenAI SDK is unavailable.")
        return 1

    result = {"phase": args.phase, "model": _MODEL, "requests": 0, "http_status": None}
    expected_url = httpx.URL(f"{_BASE_URL}/{_API_VERSION}/models/{_MODEL}:generateContent")

    def allow_one_request(request: httpx.Request) -> None:
        if result["requests"] or request.method != "POST" or request.url != expected_url:
            raise RuntimeError("Unexpected Gemini request.")
        result["requests"] = 1

    def record_status(response: httpx.Response) -> None:
        result["http_status"] = response.status_code

    generation_config = {"automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)}
    prompt = "Reply with the single word OK."
    if args.phase == "structured":
        generation_config.update(response_mime_type="application/json", response_json_schema=_JSON_SCHEMA)
        prompt = 'Return a JSON object with "answer" set to "OK".'

    started = perf_counter()
    try:
        with genai.Client(
            api_key=key, vertexai=False,
            http_options=types.HttpOptions(
                base_url=_BASE_URL, api_version=_API_VERSION, timeout=_TIMEOUT_MS,
                retry_options=types.HttpRetryOptions(attempts=1),
                client_args={"follow_redirects": False, "event_hooks": {
                    "request": [allow_one_request], "response": [record_status],
                }},
            ),
        ) as client:
            response = client.models.generate_content(
                model=_MODEL, contents=prompt, config=types.GenerateContentConfig(**generation_config),
            )
        result["usage"] = asdict(_usage(started, response.usage_metadata))
        text = response.text or ""
        if args.phase == "structured":
            try:
                valid = _ProbeAnswer.model_validate_json(text, strict=True).answer == "OK"
            except ValidationError:
                valid = False
        else:
            valid = text.strip() == "OK"
        result["validated"] = valid
    except errors.APIError as exc:
        issue, details = _api_error(exc.code, exc.details)
        result.update(issue=issue.value, error_details=asdict(details))
    except (httpx.TimeoutException, TimeoutError):
        result["issue"] = "timeout"
    except (httpx.RequestError, OSError):
        result["issue"] = "network_failure"
    except Exception:
        result["issue"] = "probe_failed"
    result["elapsed_ms"] = round((perf_counter() - started) * 1000, 1)
    print(json.dumps(result))
    return 0 if result.get("validated") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
