"""Frozen W3 harness revision; business schemas and model profiles stay independent."""

import json
from pathlib import Path


def require_native(binary, profile="w3-lean-v2"):
    """Unknown Native config keys are ignored upstream; fail before silently using old tools."""
    if not binary:
        raise RuntimeError("W3 lean harness requires the paired custom Native artifact")
    manifest = Path(binary).with_name("manifest.json")
    capabilities = json.loads(manifest.read_text(encoding="utf-8"))
    if profile == "w3-lean-v2" and not capabilities.get("w3_business_guidance_v2"):
        raise RuntimeError("Configured Native does not support W3 business guidance v2")
    if not capabilities.get("w3_lean_harness_v1"):
        raise RuntimeError("Configured Native does not support W3 lean harness v1")

PROFILE = "w3-lean-v2"
PROFILES = ("w3-lean-v1", PROFILE)
TEMPLATE_RESULT = {
    "decision": "NO_TRADE", "reason": "W3_TEMPLATE_READY",
    "prior_expectation": None, "expectation_delta": None,
}
CONFIG = {
    "experimental_w3_lean_harness": True,
    "agents.enabled": False,
    "features.multi_agent_v2": False,
    "include_collaboration_mode_instructions": False,
    "features.apps": False, "include_apps_instructions": False,
    "skills.include_instructions": False, "skills.bundled.enabled": False,
    "features.skip_host_skill_discovery": True,
    "features.image_generation": False, "features.shell_tool": False,
    "features.view_image": False, "include_environment_context": False,
    "features.goals": False, "features.sleep_tool": False,
    "tools.experimental_request_user_input.enabled": False,
    "tools.update_plan.enabled": False,
    "features.send_message_to_user_async": False,
    "project_doc_max_bytes": 0,
}


def cache_attribution_record(params):
    """Optional raw SDK notification: retain only bounded counters, never bodies or amounts."""
    if not isinstance(params, dict) or not params.get("responseId"):
        return None
    metadata = (params.get("usageMetadata") or {}).get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    attribution = metadata.get("attribution") or {}
    if not isinstance(attribution, dict):
        attribution = {}
    fields = ("input_tokens", "cached_tokens", "cache_write_tokens", "output_tokens")

    def counters(node, depth=0):
        if not isinstance(node, dict):
            return {}
        result = {key: node[key] for key in fields
                  if isinstance(node.get(key), int) and not isinstance(node[key], bool) and node[key] >= 0}
        if depth == 0 and isinstance(node.get("content"), list):
            result["content"] = [counters(part, 1) for part in node["content"][:16]]
        return result

    items = attribution.get("items") or {}
    request_fields = attribution.get("request_fields") or {}
    if not isinstance(items, dict):
        items = {}
    if not isinstance(request_fields, dict):
        request_fields = {}
    usage = params.get("usage") or {}
    names = {"inputTokens": "input_tokens", "cachedInputTokens": "cached_input_tokens",
             "outputTokens": "output_tokens", "reasoningOutputTokens": "reasoning_output_tokens"}
    record = dict(schema_version="w3-cache-attribution-v1", response_id=str(params["responseId"])[:256],
                  thread_id=str(params.get("threadId", ""))[:256], turn_id=str(params.get("turnId", ""))[:256],
                  usage={target: usage[key] for key, target in names.items()
                         if isinstance(usage, dict) and isinstance(usage.get(key), int) and usage[key] >= 0},
                  available=bool(attribution), truncated=len(items) > 128 or len(request_fields) > 16,
                  items={str(key)[:256]: counters(value) for key, value in list(items.items())[:128]},
                  request_fields={str(key)[:256]: counters(value) for key, value in list(request_fields.items())[:16]})
    if len(json.dumps(record).encode("utf-8")) > 32768:
        record.update(items={}, request_fields={}, truncated=True)
    return record
