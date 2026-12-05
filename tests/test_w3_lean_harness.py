import json

import pytest

from doxagent.codex_worker.w3_harness import CONFIG, PROFILE, TEMPLATE_RESULT, require_native


def test_attribution_is_bounded_and_does_not_retain_backend_amount_or_bodies():
    from doxagent.codex_worker.w3_harness import cache_attribution_record
    result = cache_attribution_record(dict(responseId='r', threadId='t', turnId='u',
        usageMetadata=dict(amount='DO_NOT_STORE', metadata=dict(attribution=dict(
            items={str(i): dict(input_tokens=4505, cached_tokens=4400, body='PRIVATE',
                content=[dict(input_tokens=1, cached_tokens=1)]) for i in range(150)})))))
    assert result['truncated'] is True
    assert len(result['items']) == 128
    assert 'DO_NOT_STORE' not in json.dumps(result)
    assert 'PRIVATE' not in json.dumps(result)
    assert cache_attribution_record(dict(responseId='r'))['available'] is False


def test_missing_native_capability_cannot_silently_ignore_profile(tmp_path):
    from tests.test_persistent_runtime_worker_receipts import _request
    assert 'w3_harness_profile' not in _request('gpt-6-luna', 'old').model_dump(mode='json')
    with pytest.raises(RuntimeError):
        require_native(None)
    path = tmp_path / 'manifest.json'
    path.write_text('{}')
    with pytest.raises(RuntimeError):
        require_native(tmp_path / 'codex')
    path.write_text(json.dumps({'w3_lean_harness_v1': True, 'w3_business_guidance_v2': True}))
    require_native(tmp_path / 'codex')
    path.write_text(json.dumps({'w3_lean_harness_v1': True}))
    require_native(tmp_path / 'codex', 'w3-lean-v1')
    with pytest.raises(RuntimeError, match='business guidance v2'):
        require_native(tmp_path / 'codex', PROFILE)


def test_new_bundle_freezes_profile_without_relaxing_trade_schema(tmp_path):
    from pathlib import Path
    from doxagent.persistent_runtime_v2.execution_bundle import ExecutionBundles
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.persistent_runtime_v2.prompts import RuntimeV2PromptSet
    from doxagent.persistent_runtime_v2.w3_contracts import W3_V6_CONTRACT, contract_models
    from doxagent.persistent_runtime_v2.schema import strict_json_schema
    bundles = ExecutionBundles(RuntimeJournal(tmp_path / 'r.db'))
    ident = bundles.publish(RuntimeV2PromptSet.load(Path('prompts/persistent_runtime_v2')),
        assets={'w3/trade.md': 'TRADE', 'w3/operations.md': 'OPS'},
        orchestration_revision=3, w3_contract_version=W3_V6_CONTRACT)
    contracts = bundles.get(ident)['contracts']
    assert contracts['w3_harness_profile'] == PROFILE
    assert contracts['w3_trade_schema'] == strict_json_schema(contract_models(W3_V6_CONTRACT)[0].model_json_schema())
    assert set(contracts['w3_trade_schema']['required']) == set(TEMPLATE_RESULT)
    assert contracts['w3_operations_schema'] != contracts['w3_trade_schema']


def test_template_uses_frozen_trade_format_and_strict_ack(tmp_path):
    from doxagent.persistent_runtime_v2.w3 import CodexW3AgentRunner
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.persistent_runtime_v2.w3_contracts import contract_models
    from doxagent.persistent_runtime_v2.schema import strict_json_schema
    from tests.test_w3_case_models import ModelWorker
    from tests.test_runtime_policy_direction_usage import fixture_case
    from tests.test_persistent_runtime_w3 import _Context, _Workspace
    case, _ = fixture_case()
    case.w3_contract_version = 'persistent-runtime.w3.v6'
    schema = strict_json_schema(contract_models(case.w3_contract_version)[0].model_json_schema())
    case.frozen_inputs['w3_assets'] = {'w3/trade.md': 'FROZEN_TRADE'}
    case.frozen_inputs.setdefault('w3_contracts', {}).update(w3_harness_profile=PROFILE, w3_trade_schema=schema, w3_entry_version='w3-entry-v6')
    class Worker(ModelWorker):
        async def bind_w3_context(self, *args):
            return {}

        async def run(self, request):
            result = await super().run(request)
            return result.model_copy(update={'final_response': json.dumps(TEMPLATE_RESULT)})
    worker = Worker()
    runner = CodexW3AgentRunner(worker=worker, workspace=_Workspace(), context_provider=_Context(),
        prompt_root=tmp_path, journal=RuntimeJournal(tmp_path/'j.db'), timeout_seconds=30)
    try:
        runner.run_phase(case=case, record={'record_id':'template','workspace':'new','thread_id':None},
            phase='w3_template', payload={}, context=None)
        request = worker.requests[0]
        assert request.output_schema == schema
        assert request.web_search_mode == 'live'
        assert request.w3_harness_profile == PROFILE
        assert 'W3_TEMPLATE_READY' in request.prompt
        assert 'use tools' in request.prompt
        assert CONFIG['features.shell_tool'] is False
        assert 'web_search' not in CONFIG  # respect offline/live environment
    finally:
        runner.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["w3-lean-v1", PROFILE])
async def test_sdk_applies_profile_to_fork_and_keeps_web_and_business_identity(tmp_path, monkeypatch, profile):
    from openai_codex import CodexConfig
    from tests.test_codex_runtime_v2 import _AsyncSdkClient
    from tests.test_persistent_runtime_worker_receipts import _request
    from doxagent.codex_worker.sdk_runtime import OpenAICodexRuntime
    sdk = _AsyncSdkClient()
    monkeypatch.setattr('doxagent.codex_worker.sdk_runtime.AsyncCodex', lambda *a, **kw: sdk)
    (tmp_path/'manifest.json').write_text(json.dumps({'w3_lean_harness_v1': True, 'w3_business_guidance_v2': True}))
    request = _request('gpt-6.2-sol', 'lean').model_copy(update={
        'w3_entry_version': 'w3-entry-v6', 'w3_harness_profile': profile,
        'task_phase': 'trade_decision', 'web_search_mode': 'live',
    })
    runtime = OpenAICodexRuntime(capability_secret='s'*32, container_isolated=True,
        config=CodexConfig(codex_bin=str(tmp_path/'codex')))
    handle = await runtime.start(request, tmp_path)
    options = sdk.thread_start_kwargs['config']
    assert all(options[key] == value for key, value in CONFIG.items())
    assert options['experimental_inherit_fork_cache_affinity'] is True
    assert options['web_search'] == 'live'
    assert options['experimental_w3_business_guidance_v2'] is (profile == PROFILE)
    await handle.run()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['trade_decision', 'post_decision_operations'])
async def test_stream_diagnostics_deduplicates_and_samples_trade_only(tmp_path, monkeypatch, phase):
    from types import SimpleNamespace
    from openai_codex.generated.v2_all import Turn, TurnCompletedNotification
    from doxagent.codex_worker.sdk_runtime import _SdkTurnHandle
    monkeypatch.setenv('DOXAGENT_W3_CACHE_DIAGNOSTICS', '1')
    class Handle:
        id = 'turn'
        async def stream(self):
            for rid in ['r1', 'r1', 'r2', 'r3']:
                yield SimpleNamespace(method='rawResponse/completed', payload=SimpleNamespace(params=dict(
                    responseId=rid, threadId='thread', turnId='turn',
                    usageMetadata=dict(amount='PRIVATE_AMOUNT', metadata=dict(attribution=dict(
                        items={'msg': dict(input_tokens=4505, cached_tokens=4400)}))))))
            yield SimpleNamespace(method='turn/completed', payload=TurnCompletedNotification.model_construct(
                thread_id='thread', turn=Turn.model_validate(dict(id='turn',status='completed',items=[],error=None))))
    adapter = _SdkTurnHandle(thread_id='thread', handle=Handle(), audit_path=tmp_path/'sdk.jsonl',
        request=SimpleNamespace(w3_entry_version='w3-entry-v6', w3_harness_profile=PROFILE, task_phase=phase))
    assert (await adapter.run()).status == 'completed'
    path = tmp_path/'cache_attribution.jsonl'
    if phase == 'trade_decision':
        records = [json.loads(line) for line in path.read_text().splitlines()]
        assert [r['response_id'] for r in records] == ['r1', 'r2']
        assert 'PRIVATE_AMOUNT' not in path.read_text()
    else:
        assert not path.exists()
