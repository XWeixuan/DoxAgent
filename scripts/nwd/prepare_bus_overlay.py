"""Apply only NWD hooks to a captured production Bus file, preserving role differences."""

import argparse
import difflib
import hashlib
import json
from pathlib import Path


def overlay(original):
    text = original

    def change(before, after):
        nonlocal text
        assert text.count(before) == 1, "production anchor changed: " + before[:80]
        text = text.replace(before, after, 1)

    change(
        "        for value in messages:\n",
        "        original_targets = targets\n"
        "        nwd_binding = next((self.bus.get_binding(t[0]) for t in targets "
        "if t[1] == 'NWD'), None)\n"
        "        nwd_seconds = 90 if nwd_binding and "
        "nwd_binding.source_parameters.get('nwd_test_mode', False) else 60\n"
        "        for value in messages:\n",
    )
    marker = (
        '            message = message.model_copy(update={"metadata": {**message.metadata, '
        '"_delivery_mode": source.delivery_mode}})\n'
    )
    change(
        marker,
        marker
        + """            targets = original_targets
            if any(t[1] == 'NWD' for t in targets):
                from doxagent.nwd.freshness import early_expired
                if early_expired(message, source.source_id, utc_now(), nwd_seconds):
                    targets = [t for t in targets if t[1] != 'NWD']
                    if not targets:
                        continue
""",
    )
    change(
        "            engine = self.bus.advanced_dedup\n",
        "            engine = self._dedup_engine(ticker)\n",
    )
    change(
        "with self.bus.advanced_dedup.commit_lock:",
        "with self._dedup_engine(prepared['row']['ticker']).commit_lock:",
    )
    change(
        "    def _publish_checked(self, prepared):\n",
        "    def _publish_checked(self, prepared):\n"
        "        dedup = self._dedup_engine(prepared['row']['ticker'])\n",
    )
    change(
        "self.bus.advanced_dedup.epochs[prepared['row']['ticker']]",
        "dedup.epochs[prepared['row']['ticker']]",
    )
    change(
        "self.bus.advanced_dedup.remember(advanced[0], receipt[0], receipt[1])",
        "dedup.remember(advanced[0], receipt[0], receipt[1])",
    )
    change(
        "    def _publish(self, prepared):\n",
        """    def _dedup_engine(self, ticker):
        if ticker == 'NWD':
            from doxagent.nwd.bus import engine
            return engine(self.bus, ticker)
        return self.bus.advanced_dedup

    def _publish(self, prepared):
""",
    )
    marker = "            if ('_extra_relevance_checked' in row and\n"
    change(
        marker,
        "            if ticker == 'NWD' and active[0] != prepared['binding_version']:\n"
        "                raise RuntimeError('live_publication_configuration_changed')\n" + marker,
    )
    return text


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    original = args.base.read_text(encoding="utf-8")
    result = overlay(original)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(result, encoding="utf-8", newline="\n")
    args.output.with_suffix(".patch").write_text(
        "".join(
            difflib.unified_diff(
                original.splitlines(True),
                result.splitlines(True),
                fromfile="production/live_repository.py",
                tofile="nwd/live_repository.py",
            )
        ),
        encoding="utf-8",
    )
    print(
        json.dumps(
            dict(
                base_sha256=hashlib.sha256(original.encode()).hexdigest(),
                candidate_sha256=hashlib.sha256(result.encode()).hexdigest(),
            )
        )
    )
