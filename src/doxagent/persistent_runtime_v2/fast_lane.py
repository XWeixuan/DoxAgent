"""Small REALTIME/LIGHTWEIGHT route with output permission frozen per Case."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from doxagent.fast_sources import FAST_MATCH_REQUIRED


@dataclass(frozen=True)
class FastLaneConfig:
    enabled: bool = False
    tickers: frozenset[str] = frozenset()
    source_ids: frozenset[str] = frozenset()
    max_age_seconds: float | None = None
    shadow_only: bool = True
    decision_seconds: float = 25
    exclusions: frozenset[tuple[str, str]] = frozenset()

    @classmethod
    def from_settings(cls, settings):
        tickers = frozenset(s.strip().upper() for s in settings.fast_lane_tickers.split(',') if s.strip())
        sources = frozenset(s.strip() for s in settings.fast_lane_source_ids.split(',') if s.strip())
        excluded = json.loads(getattr(settings, "fast_lane_source_exclusions", "{}"))
        if not isinstance(excluded, dict) or any(
            t not in tickers or not isinstance(ids, list) or any(
                not isinstance(s, str) or s not in sources for s in ids
            ) for t, ids in excluded.items()
        ):
            raise ValueError("Fast exclusions must map allowlisted tickers to lists of allowlisted source IDs")
        return cls(
            settings.fast_lane_enabled, tickers, sources,
            settings.fast_lane_max_age_seconds,
            settings.fast_lane_shadow_only,
            settings.fast_lane_decision_seconds,
            frozenset((t, s) for t, ids in excluded.items() for s in ids),
        )

    def admits(self, ticker, source_id, running_mode, runtime_mode, proof=None):
        return (self.enabled and running_mode == 'LIGHTWEIGHT' and runtime_mode == 'REALTIME'
                and ticker.upper() in self.tickers and source_id in self.source_ids
                and (ticker.upper(), source_id) not in self.exclusions
                and (source_id not in FAST_MATCH_REQUIRED or (
                    isinstance(proof, dict) and proof.get("hit") is True
                    and proof.get("ticker") == ticker.upper() and proof.get("source_id") == source_id
                    and all(type(proof.get(k)) is int and proof[k] > 0
                            for k in ("content_revision", "terms_revision"))
                )))

    def freeze(self, published_at, received_at=None):
        deadline = (received_at or published_at) + timedelta(seconds=self.decision_seconds)
        if self.max_age_seconds is not None:
            deadline = min(deadline, published_at + timedelta(seconds=self.max_age_seconds))
        return {'shadow_only': self.shadow_only, 'deadline_at': deadline.isoformat()}


def is_fast(case):
    return bool(case.frozen_inputs.get('fast_lane'))


def expired(case, now):
    deadline = case.frozen_inputs.get('fast_lane', {}).get('deadline_at')
    return bool(deadline and now >= datetime.fromisoformat(deadline))


def default_new():
    from .schema import W1NoveltyResult
    return W1NoveltyResult(result='NEW', confidence='normal', reference_ids=[],
        reason='FAST_LANE_TRUSTED_SOURCE_DEFAULT_NEW: 实时可信消息源，宿主默认视为新消息；'
               '未调用W1。Surprise及交易时效由W3独立判断。')


def branch_case(case, label, provider=None):
    import re
    from copy import deepcopy
    result = deepcopy(case)
    profile = (dict(model='gpt-6.2-sol', effort='high', provider=provider,
                    service_tier='fast', inventory_group='fast_sol',
                    research_assets_mcp_enabled='true') if label == 'A' else
               dict(model='deepseek/deepseek-v4.1-flash-1017', effort='high',
                    provider='dox_openrouter_fast', inventory_group='fast_deepseek',
                    research_assets_mcp_enabled='false'))
    result.frozen_inputs['fast_lane_branch'] = label
    result.frozen_inputs['w3_execution_profile'] = profile
    if label == 'B':
        assets = result.frozen_inputs['w3_assets']
        if 'w3/trade.md' in assets:
            assets['w3/trade.md'] = re.sub(r'(?ms)^## 工具操作约定[^\n]*\n.*?(?=^#{1,2}\s|\Z)', '', assets['w3/trade.md']).replace(
                '需要追加研究时，优先使用 Web Search；确需特定内部基线且已知定位时，可以直接定向读取 D1/D2。',
                '需要追加研究时，使用本轮实际开放的 Web Search。') + (
                '\n本分支仅开放Web Search和当前内联消息及背景。'
                'Research MCP、内部D1/D2读取、Code Mode及文件工具均不可用。\n')
    return result
