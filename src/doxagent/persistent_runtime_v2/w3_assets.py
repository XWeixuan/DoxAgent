"""Version-pinned research derivation shared across Cases and scheduler restarts."""

import json
from collections import OrderedDict
from pathlib import Path
from threading import RLock

from .w3_research_assets import derive_research_assets

_lock = RLock()
_cache = OrderedDict()


def instruction_assets(assets):
    if "w3/trade.md" in assets:
        return {"w3/trade.md": assets["w3/trade.md"]}
    names = {"w3/AGENTS.md", "w3/skills/skill.md"}
    if names.issubset(assets):
        return {k: v for k, v in assets.items() if k in names}
    return {k: v for k, v in assets.items() if k.startswith("w3/")}


def load_assets(root):
    """Ignore obsolete image-layer files when the root uses the trade-only layout."""
    root = Path(root)
    paths = ([root / name for name in ('trade.md', 'operations.md', 'weekend_sweep.md', 'contract.json', 'backtest.md')]
             if (root / 'trade.md').is_file() else root.rglob('*'))
    return {'w3/' + p.relative_to(root).as_posix(): p.read_text(encoding='utf-8')
            for p in paths if p.is_file()}


def research_assets(context, journal):
    identity = getattr(context, "research_identity", None)
    if not identity:
        return derive_research_assets(context, policy_origins=context.policy_origins)
    with _lock:
        if identity in _cache:
            _cache.move_to_end(identity)
            return _cache[identity]
        root = Path(journal.path).parent / "w3-assets"
        target = root / (identity + ".json")
        if target.is_file():
            raw = json.loads(target.read_text(encoding="utf-8"))
            result = (raw[0], raw[1], raw[2])
        else:
            result = derive_research_assets(context, policy_origins=context.policy_origins)
            from doxagent.codex_worker.workspace_store import LocalWorkspaceStore

            root.mkdir(parents=True, exist_ok=True)
            LocalWorkspaceStore._atomic_write(
                target, json.dumps(result, ensure_ascii=False).encode()
            )
        _cache[identity] = result
        while len(_cache) > 16:
            _cache.popitem(last=False)
        return result


def operations_asset(assets):
    """Resolve from the frozen layout, including old Cases surviving a publication."""
    if "w3/trade.md" in assets:
        return assets['w3/operations.md']
    if "w3/skills/operations.md" in assets:
        return assets["w3/skills/operations.md"]
    return assets["w3/operations.md"]
