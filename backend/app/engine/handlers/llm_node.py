import json
import uuid
from typing import Any, Dict, List, Optional
import httpx
from app.core.config import settings
from app.engine.handlers.base import BaseNodeHandler, get_node_meta
from app.engine.security import redact_text
from app.engine.types import (
    ExecutionContext,
    NodeExecutionError,
    GeminiConfigError,
    ExecutionErrorCode,
)
from app.schemas.execution import TokenUsage


class LLMNodeHandler(BaseNodeHandler):
    """Handler for Gemini LLM reasoning nodes with actual API call and token tracking."""

    PROVIDER_NAME = "gemini"

    def __init__(self):
        super().__init__("LLM")
        # M4-22: Per-attempt provider transport records
        self.provider_attempts: List[Dict[str, Any]] = []

    def _record_attempt(
        self,
        model: str,
        status: str,
        error_code: Optional[str] = None,
        input_tokens: Optional[int] = None,
        output_tokens: Optional[int] = None,
        retry_of: Optional[str] = None,
    ) -> str:
        """Records a single physical provider transport attempt (M4-22).

        The attempt is registered immediately at dispatch time (before awaiting
        the response), so timeouts and 429s are always captured.
        Returns the attempt_id for retry linkage.
        """
        attempt_id = f"att-{uuid.uuid4().hex[:12]}"
        self.provider_attempts.append(
            {
                "attempt_id": attempt_id,
                "provider": self.PROVIDER_NAME,
                "model": model,
                "status": status,
                "error_code": error_code,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "success": status == "success",
                "retry_of": retry_of,
                "recorded_at_dispatch": True,
            }
        )
        return attempt_id

    async def execute(
        self,
        node: Dict[str, Any],
        incoming_data: Dict[str, Any],
        context: ExecutionContext,
    ) -> Dict[str, Any]:
        node_id, node_name, config = get_node_meta(node, "LLM Node")

        model = config.get("model", settings.GEMINI_DEFAULT_MODEL) or "gemini-1.5-pro"
        system_prompt = config.get("systemPrompt", "You are a helpful and precise assistant.")
        temperature = float(config.get("temperature", 0.7))
        max_output_tokens = config.get("maxOutputTokens")
        response_format = str(config.get("responseFormat", "text")).lower()
        instructions = config.get("instructions") or config.get("prompt", "")

        # API key verification
        api_key = config.get("apiKey") or settings.GEMINI_API_KEY
        if not api_key:
            raise GeminiConfigError(
                f"Gemini API key is not configured for node '{node_name}' ({node_id}). "
                f"Set GEMINI_API_KEY in the environment or provide it in the node config.",
                node_id=node_id,
            )

        # Assemble prompt from node instructions + incoming upstream context
        context_parts = []
        if instructions:
            context_parts.append(instructions)

        # Extract textual content from incoming upstream data
        for k, v in incoming_data.items():
            if isinstance(v, dict):
                text_val = v.get("text") or v.get("content") or v.get("response") or v.get("output")
                if text_val:
                    context_parts.append(f"[{k}]: {text_val}")
                else:
                    context_parts.append(f"[{k}]: {json.dumps(v)}")
            elif isinstance(v, (str, int, float, bool)):
                context_parts.append(f"[{k}]: {v}")

        full_user_prompt = "\n\n".join(context_parts)
        if not full_user_prompt.strip():
            full_user_prompt = "Process the provided workflow context."

        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        gen_config: Dict[str, Any] = {"temperature": temperature}
        if max_output_tokens is not None:
            gen_config["maxOutputTokens"] = int(max_output_tokens)
        if response_format == "json_object":
            gen_config["responseMimeType"] = "application/json"

        payload: Dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": full_user_prompt}],
                }
            ],
            "generationConfig": gen_config,
        }
        if system_prompt:
            payload["systemInstruction"] = {
                "parts": [{"text": system_prompt}]
            }

        async with httpx.AsyncClient(timeout=60.0) as client:
            self.api_calls_made += 1
            # M4-22: Register attempt immediately at dispatch (before awaiting response)
            attempt_id = self._record_attempt(model=model, status="pending")
            try:
                resp = await client.post(endpoint, json=payload)
            except httpx.TimeoutException:
                self.failed_api_calls += 1
                # Update the attempt record with the timeout result
                for a in self.provider_attempts:
                    if a["attempt_id"] == attempt_id:
                        a["status"] = "timeout"
                        a["error_code"] = ExecutionErrorCode.EXECUTION_TIMEOUT.value
                        a["success"] = False
                        break
                raise NodeExecutionError(
                    f"Gemini API call timed out after 60 seconds for node '{node_name}'.",
                    node_id=node_id,
                    error_code=ExecutionErrorCode.EXECUTION_TIMEOUT,
                )
            except Exception as e:
                self.failed_api_calls += 1
                for a in self.provider_attempts:
                    if a["attempt_id"] == attempt_id:
                        a["status"] = "network_error"
                        a["error_code"] = ExecutionErrorCode.PROVIDER_FAILURE.value
                        a["success"] = False
                        break
                raise NodeExecutionError(
                    redact_text(f"Network error communicating with Gemini API: {str(e)}"),
                    node_id=node_id,
                    error_code=ExecutionErrorCode.PROVIDER_FAILURE,
                )

        if resp.status_code != 200:
            self.failed_api_calls += 1
            for a in self.provider_attempts:
                if a["attempt_id"] == attempt_id:
                    a["status"] = f"http_{resp.status_code}"
                    a["error_code"] = ExecutionErrorCode.PROVIDER_FAILURE.value
                    a["success"] = False
                    break
            error_detail = resp.text
            try:
                err_json = resp.json()
                error_detail = err_json.get("error", {}).get("message", resp.text)
            except Exception:
                pass
            raise NodeExecutionError(
                redact_text(f"Gemini API error ({resp.status_code}) on node '{node_name}': {error_detail}"),
                node_id=node_id,
                error_code=ExecutionErrorCode.PROVIDER_FAILURE,
            )

        self.successful_api_calls += 1
        # Update the attempt record with token usage and success status
        for a in self.provider_attempts:
            if a["attempt_id"] == attempt_id:
                a["status"] = "success"
                a["success"] = True
                break
        try:
            resp_data = resp.json()
        except Exception as exc:
            self.failed_api_calls += 1
            raise NodeExecutionError(
                f"Malformed JSON response from Gemini on node '{node_name}': {exc}",
                node_id=node_id,
                error_code=ExecutionErrorCode.PROVIDER_FAILURE,
            )

        # Extract generated content
        candidates = resp_data.get("candidates", [])
        if not candidates or not isinstance(candidates, list):
            raise NodeExecutionError(
                f"Gemini returned an empty candidate list on node '{node_name}'.",
                node_id=node_id,
                error_code=ExecutionErrorCode.PROVIDER_FAILURE,
            )

        parts = candidates[0].get("content", {}).get("parts", [])
        response_text = "".join(part.get("text", "") for part in parts)

        # M4-08: a 200 response whose candidate parts carry no text is a
        # malformed provider output — it must NOT be treated as a successful
        # (empty) generation.  No fake success.
        if not response_text.strip():
            raise NodeExecutionError(
                f"Gemini returned no text content on node '{node_name}' "
                "(empty candidate parts).",
                node_id=node_id,
                error_code=ExecutionErrorCode.PROVIDER_FAILURE,
            )

        # Extract actual provider token usage (M4-22: unavailable token usage remains null, not zero)
        usage_meta = resp_data.get("usageMetadata")
        if usage_meta and isinstance(usage_meta, dict):
            prompt_tokens = usage_meta.get("promptTokenCount", 0)
            completion_tokens = usage_meta.get("candidatesTokenCount", 0)
            total_tokens = usage_meta.get("totalTokenCount", prompt_tokens + completion_tokens)
            self.token_usage = TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )
            # Update attempt record with token counts
            for a in self.provider_attempts:
                if a["attempt_id"] == attempt_id:
                    a["input_tokens"] = prompt_tokens
                    a["output_tokens"] = completion_tokens
                    break
        else:
            self.token_usage = None

        return {
            "response": response_text,
            "text": response_text,
            "output": response_text,
            "model": model,
            "tokens": self.token_usage.model_dump() if self.token_usage else None,
        }
