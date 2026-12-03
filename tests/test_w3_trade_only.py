import json
from pathlib import Path
import pytest

from doxagent.persistent_runtime_v2.execution_bundle import ExecutionBundles
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.persistent_runtime_v2.w3_assets import instruction_assets, load_assets, operations_asset
from doxagent.persistent_runtime_v2.w3_contracts import W3_V6_CONTRACT
from doxagent.persistent_runtime_v2.prompts import RuntimeV2PromptSet


def test_current_loader_discards_obsolete_image_files_and_freezes_trade_only(tmp_path):
    for name,text in [('trade.md','TRADE_UNIFIED'),('operations.md','OPS'),('weekend_sweep.md','SWEEP'),
                      ('AGENTS.md','STALE_AGENT'),('skills/skill.md','STALE_SKILL')]:
        target=tmp_path/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(text,encoding='utf8')
    (tmp_path/'contract.json').write_text(json.dumps({'w3_contract_version':W3_V6_CONTRACT}))
    assets=load_assets(tmp_path)
    assert set(assets)=={'w3/trade.md','w3/operations.md','w3/weekend_sweep.md','w3/contract.json'}
    assert instruction_assets(assets)=={'w3/trade.md':'TRADE_UNIFIED'}
    assert operations_asset(assets)=='OPS'
    j=RuntimeJournal(tmp_path/'r.db');bundles=ExecutionBundles(j)
    prompts=RuntimeV2PromptSet.load(Path('prompts/persistent_runtime_v2'))
    old=bundles.publish(prompts,assets={'w3/AGENTS.md':'OLD_AGENT','w3/skills/skill.md':'OLD_SKILL','w3/skills/operations.md':'OLD_OPS'},orchestration_revision=3,w3_contract_version=W3_V6_CONTRACT)
    current=bundles.publish(prompts,assets=assets,orchestration_revision=3,w3_contract_version=W3_V6_CONTRACT)
    assert current!=old
    assert bundles.get(current)['contracts']['w3_asset_layout']=='trade-operations.v1'
    assert operations_asset(bundles.get(old)['assets'])=='OLD_OPS'
    assert instruction_assets(bundles.get(old)['assets'])=={'w3/AGENTS.md':'OLD_AGENT','w3/skills/skill.md':'OLD_SKILL'}


def test_template_receives_trade_text_once_without_agents_or_skill(tmp_path):
    from tests.test_w3_case_models import ModelWorker
    from tests.test_runtime_policy_direction_usage import fixture_case
    from tests.test_persistent_runtime_w3 import _Context,_Workspace
    from doxagent.persistent_runtime_v2.w3 import CodexW3AgentRunner
    case,_=fixture_case();case.frozen_inputs['w3_assets']={'w3/trade.md':'FROZEN_TRADE_ONLY','w3/AGENTS.md':'SHOULD_NOT_INJECT','w3/skills/skill.md':'SHOULD_NOT_INJECT'}
    worker,workspace=ModelWorker(),_Workspace()
    runner=CodexW3AgentRunner(worker=worker,workspace=workspace,context_provider=_Context(),prompt_root=tmp_path,journal=RuntimeJournal(tmp_path/'j.db'),timeout_seconds=30)
    try:
        runner.run_phase(case=case,record={'record_id':'template','workspace':'new','thread_id':None},phase='w3_template',payload={},context=None)
        assert worker.requests[0].prompt.startswith('FROZEN_TRADE_ONLY\n\n')
        assert worker.requests[0].prompt.count('FROZEN_TRADE_ONLY')==1
        assert 'SHOULD_NOT_INJECT' not in worker.requests[0].prompt
        assert workspace.files['new:trade.md']=='FROZEN_TRADE_ONLY'
        assert not any(k.endswith('AGENTS.md') or 'skills/' in k for k in workspace.files)
    finally:runner.close()


@pytest.mark.asyncio
async def test_new_template_disables_implicit_project_agents_discovery(tmp_path, monkeypatch):
    from tests.test_codex_runtime_v2 import _AsyncSdkClient
    from tests.test_persistent_runtime_worker_receipts import _request
    from doxagent.codex_worker.sdk_runtime import OpenAICodexRuntime
    sdk=_AsyncSdkClient()
    monkeypatch.setattr('doxagent.codex_worker.sdk_runtime.AsyncCodex',lambda *a,**kw:sdk)
    (tmp_path/'trade.md').write_text('complete frozen trade',encoding='utf8')
    request=_request('gpt-6-luna','template').model_copy(update={'task_phase':'w3_template','read_only':True})
    runtime=OpenAICodexRuntime(capability_secret='s'*32,container_isolated=True)
    handle=await runtime.start(request,tmp_path)
    assert sdk.thread_start_kwargs['config']['project_doc_max_bytes']==0
    assert 'AGENTS' not in sdk.thread_start_kwargs['base_instructions']
    await handle.run()
