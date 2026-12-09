"""Freeze the production W3 profile once, independently of Policy routing."""

from __future__ import annotations


def lightweight_profile(provider=None):
    return dict(model='gpt-6.2-sol', effort='high', provider=provider, service_tier='default')


def freeze_case_profile(case, *, provider=None, fast_source_ids=()):
    saved = case.frozen_inputs.get("w3_execution_profile")
    if saved is None and case.frozen_inputs.get('fast_lane'):
        saved = dict(model='gpt-6.2-sol', effort='high', provider=provider, service_tier='fast')
        case.frozen_inputs['w3_execution_profile'] = saved
        case.frozen_inputs['w3_model_route'] = dict(route='fast_lane', source_id=case.source.source_id)
    if saved is None:
        light_sol = (getattr(case, "running_mode", None) == "LIGHTWEIGHT"
                     and case.frozen_inputs.get("models", {}).get("lightweight_w3_sol", False))
        fast = case.source.source_id in fast_source_ids
        saved = dict(model="gpt-6.2-sol" if fast or light_sol else "gpt-6-luna",
                     effort="high" if fast or light_sol else "max", provider=provider)
        if fast:
            saved["service_tier"] = "fast"
            case.frozen_inputs["w3_model_route"] = dict(route="source_fast", source_id=case.source.source_id)
        elif light_sol:
            saved = lightweight_profile(provider)
            case.frozen_inputs["w3_model_route"] = dict(route="lightweight_sol")
        case.frozen_inputs["w3_execution_profile"] = saved
    return dict(saved)


def execution_profile(case, *, model="gpt-6-luna", effort="max", provider=None, override=None, phase=None):
    if phase == "post_decision_operations":
        saved = case.frozen_inputs.get("w3_execution_profile") or {}
        return dict(model="gpt-6-luna", effort="max", provider=saved.get("provider", provider))
    saved = case.frozen_inputs.get("w3_execution_profile")
    if saved is not None:
        return dict(saved)
    # Cases admitted before this rule retain their frozen/default execution settings.
    models = case.frozen_inputs.get("models", {})
    return dict(
        model=override or models.get("w3_model", model),
        effort=models.get("w3_effort", effort),
        provider=provider,
    )


def preparation_profile(case, **kwargs):
    """One Sol public prefix, independent of the frozen business turn model."""
    if case.frozen_inputs.get("fast_lane_branch") == 'B':
        saved = case.frozen_inputs['w3_execution_profile']
        return dict(model=saved['model'], effort=saved['effort'], provider=saved['provider'])
    return dict(model="gpt-6.2-sol", effort="high",
                provider=execution_profile(case, **kwargs).get("provider"),
                service_tier="default")
