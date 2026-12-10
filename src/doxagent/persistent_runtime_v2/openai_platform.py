"""Native OpenAI W1/W2 transport; orchestration owns retries and fallback."""
import copy
import json
from dataclasses import replace
from time import perf_counter

import httpx
from pydantic import ValidationError

from .transport import RuntimeResponsesError, RuntimeResponsesResult, _validation_error_summary

ENDPOINT = "https://api.openai.com/v1/responses"


def _w1_provisional_breakpoints(messages, ttl):
    """Keep completed chunk endpoints eligible when the provisional tail grows.

    OpenAI looks up explicit endpoints present in this request. Unlike Anthropic,
    marking only the newest chunk does not discover earlier unmarked chunks.
    Lookup markers are not write slots: the API selects at most four writes.
    The first two and latest fifty markers remain eligible for lookup.
    """
    # The shared builder emits reference, immutable completed chunks, live tail.
    # Reuse its text, IDs, order and configured promotion size without changing Haiku.
    for block in messages[1]["content"][1:-1]:
        block["prompt_cache_breakpoint"] = {"mode": "explicit", "ttl": ttl}


def build_request(request):
    from .openrouter import build_case_schema_request, build_w1_r1_cached_request, build_w2_r1_cached_request
    if (request.model != "gpt-6-luna" or request.metadata.get("round") not in {"R1", "R2", "R3"}
        or request.metadata.get("lane") not in {"W1", "W2", "W4"}
        or request.provider_endpoint not in {None, ENDPOINT}):
        raise RuntimeResponsesError("provider_route_invalid", "OpenAI route requires W1/W2/W4 Luna R1/R2/R3", retryable=False)
    recall = request.metadata["round"] == "R1" and request.metadata["lane"] != "W4"
    ttl = request.cache_ttl or ("12h" if recall else "30m")
    if ttl not in {"30m", "12h"}:
        raise RuntimeResponsesError("provider_route_invalid", "OpenAI cache TTL requires 30m or 12h", retryable=False)
    if recall:
        if request.inherit_context or request.replay_parent:
            raise RuntimeResponsesError("provider_route_invalid", "Recall R1 requires explicit inputs", retryable=False)
        from .case_cache import split_instructions
        fixed, correction = split_instructions(request.instructions)
        builder = build_w1_r1_cached_request if request.metadata["lane"] == "W1" else build_w2_r1_cached_request
        original, fingerprint = builder(replace(request, instructions=fixed))
        if correction:
            original["messages"][-1]["content"][-1]["text"] += "\n# Runtime Retry Correction\n" + correction
    else:
        original, fingerprint = build_case_schema_request(request)
    messages = []
    for message in original["messages"]:
        if isinstance(message["content"], str):
            content = [{"type": "output_text" if message["role"] == "assistant" else "input_text", "text": message["content"]}]
        else:
            content = []
            for block in message["content"]:
                item = {"type": "input_text", "text": block["text"]}
                if "cache_control" in block:
                    item["prompt_cache_breakpoint"] = {"mode": "explicit", "ttl": ttl}
                content.append(item)
        messages.append({"role": "developer" if recall and message["role"] == "system" else message["role"], "content": content})
    if recall and request.metadata["lane"] == "W1":
        _w1_provisional_breakpoints(messages, ttl)
    schema = copy.deepcopy(original["response_format"]["json_schema"]["schema"])
    def tighten(value):
        if isinstance(value, dict):
            if isinstance(value.get("properties"), dict):
                value["required"] = list(value["properties"])
            for child in value.values():tighten(child)
        elif isinstance(value, list):
            for child in value:tighten(child)
    tighten(schema)
    if request.schema_name == "w2_novel_fact_alignment_result":
        schema["properties"]["condition_results"]["items"]["properties"]["condition_ids"]["items"]["pattern"] = r"^[^/]+/[^/]+$"
    return dict(model=request.model, reasoning={"effort": request.reasoning_effort or "high"},
        service_tier=request.metadata.get("service_tier", "fast"), input=messages,
        text={"format": {"type": "json_schema", "name": request.schema_name, "strict": True, "schema": schema}},
        prompt_cache_options={"mode": "explicit", "ttl": ttl},
        # R1 session_id hashes the immutable base, not the growing provisional tail.
        prompt_cache_key=original["session_id"][:64] if recall else "w12-"+fingerprint[:56],
        max_output_tokens=65536, stream=True, store=False), fingerprint


class OpenAIPlatformClient:
    def __init__(self, api_key, *, client=None):
        self._api_key = api_key
        self._client = client or httpx.Client()

    def close(self):self._client.close()

    def complete(self, request):
        body, fingerprint = build_request(request)
        if not self._api_key:
            raise RuntimeResponsesError("provider_auth_failed", "OPENAI_API_KEY is missing", retryable=False)
        started = perf_counter();pieces = [];response = {};request_id = None
        def receipt():
            usage = response.get("usage") or {};details = usage.get("input_tokens_details") or {}
            return dict(response_id=response.get("id"),raw_output="".join(pieces),
                input_tokens=usage.get("input_tokens"),output_tokens=usage.get("output_tokens"),
                reasoning_tokens=(usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
                cached_input_tokens=details.get("cached_tokens"),cache_write_input_tokens=details.get("cache_write_tokens"),
                provider_usage={**usage,"service_tier":response.get("service_tier"),
                    "response_model":response.get("model"),"response_status":response.get("status"),
                    "request_id":request_id,"cache_ttl":body["prompt_cache_options"]["ttl"]})
        from . import model_clock
        model_clock.start()
        try:
            with self._client.stream("POST",ENDPOINT,headers={"Authorization":"Bearer "+self._api_key},
                    json=body,timeout=request.timeout_seconds or 300) as stream:
                request_id = stream.headers.get("x-request-id")
                if stream.status_code != 200:
                    try:error = json.loads(stream.read()).get("error") or {}
                    except (ValueError,TypeError):error = {}
                    status = stream.status_code
                    code = ("provider_balance_unavailable" if error.get("code") in {"insufficient_quota","credit_balance_exhausted"} or status==402 else
                        "provider_auth_failed" if status in {401,403} else
                        "provider_rate_limited" if status==429 else "provider_request_failed")
                    try:retry_after = max(0,float(stream.headers.get("retry-after",0)))
                    except ValueError:retry_after = 0
                    raise RuntimeResponsesError(code,f"OpenAI request failed: HTTP {status}; code={error.get('code') or error.get('type') or 'unknown'}",
                        retryable=code!="provider_balance_unavailable" and (status==429 or status>=500),retry_after_seconds=retry_after,usage=receipt())
                for line in stream.iter_lines():
                    if not line.startswith("data:"):continue
                    raw = line[5:].strip()
                    if not raw or raw=="[DONE]":continue
                    event = json.loads(raw);kind = event.get("type")
                    if kind=="response.output_text.delta":pieces.append(event["delta"])
                    if isinstance(event.get("response"),dict):response = event["response"]
                    if kind=="error":
                        error = event.get("error") if isinstance(event.get("error"),dict) else event
                        detail = (f"code={error.get('code') or 'unknown'}; "
                                  f"{str(error.get('message') or 'unspecified error')[:500]}")
                        balance = error.get('code') in {'insufficient_quota','credit_balance_exhausted'}
                        raise RuntimeResponsesError("provider_balance_unavailable" if balance else "provider_stream_failed",
                            "OpenAI stream error: "+detail,retryable=not balance,usage=receipt())
        except RuntimeResponsesError:raise
        except httpx.TimeoutException as exc:
            raise RuntimeResponsesError("provider_timeout","OpenAI request timed out",retryable=True,usage=receipt()) from exc
        except httpx.TransportError as exc:
            raise RuntimeResponsesError("provider_request_failed","OpenAI transport failed",retryable=True,usage=receipt()) from exc
        except (ValueError,TypeError,KeyError) as exc:
            raise RuntimeResponsesError("provider_stream_failed","Invalid OpenAI stream",retryable=True,usage=receipt()) from exc
        model_clock.stop()
        observed = receipt()
        if not response.get("id") or response.get("status")!="completed" or not observed["raw_output"].strip():
            raise RuntimeResponsesError("incomplete_structured_output","OpenAI response incomplete",retryable=True,usage=observed)
        try:value = request.output_model.model_validate_json(observed["raw_output"])
        except (ValidationError,ValueError) as exc:
            raise RuntimeResponsesError("structured_output_validation_failed",_validation_error_summary(exc),retryable=True,usage=observed) from exc
        return RuntimeResponsesResult(value=value,latency_ms=round((perf_counter()-started)*1000),
            prefix_fingerprint=fingerprint,**observed)
