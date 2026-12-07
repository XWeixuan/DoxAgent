import importlib.util
import subprocess
from pathlib import Path

import pytest


def owner():
    path = Path(__file__).parents[1] / 'scripts/ops/storage_release.py'
    spec = importlib.util.spec_from_file_location('owner', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_w3_owners_require_the_paired_native_artifact(monkeypatch):
    module, calls = owner(), []
    monkeypatch.setattr(module, 'run', lambda command: calls.append(command))
    module.guard_w3_native_image('v2-message-bus', 'bus-image')
    assert not calls
    for role in ['codex-worker', 'v2-scheduler']:
        module.guard_w3_native_image(role, 'immutable-image')
    assert len(calls) == 2
    for call in calls:
        assert '--network' in call and 'none' in call
        assert 'require_native' in call[-1] and 'binary_sha256' in call[-1]
        assert 'codex-code-mode-host' in call[-1]


def test_native_probe_failure_aborts_before_role_stop(tmp_path, monkeypatch):
    module = owner()
    module.atomic(tmp_path / 'compose.current.json', {'services': {}})
    state = {'components': {}, 'compose_base_command': ['docker', 'compose']}
    manifest = dict(commit='new', compose_command=state['compose_base_command'],
                    components={'v2-scheduler': {'image': 'candidate'}})
    monkeypatch.setattr(module, 'guard_lean_backend_image', lambda *args: None)

    def run(command):
        if command[:3] == ['docker', 'image', 'inspect']:
            return 'candidate'
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(module, 'run', run)
    monkeypatch.setattr(module, 'stop_idle_scheduler', lambda: pytest.fail('stopped before validating Native'))
    with pytest.raises(subprocess.CalledProcessError):
        module.deploy(tmp_path, state, manifest)
