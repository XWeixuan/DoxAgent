"""Register two inactive global sources; account acceptance owns later activation."""

import argparse
import json

from doxagent.message_bus_v2.premium_publishers import initial_sources
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.settings import DoxAgentSettings


def configure(bus):
    r = bus.repository
    out = {}
    with r.atomic_intake():
        for source in initial_sources():
            current = r.get_source(source.source_id)
            if current is None:
                current = bus.register_source(source)
            elif current.adapter_ref != source.adapter_ref:
                raise ValueError("Existing publisher adapter differs")
            out[source.source_id] = {
                "enabled": current.enabled,
                "version": current.version,
                "bindings": len(r.list_bindings(source_id=source.source_id)),
                "delivery_mode": current.delivery_mode,
            }
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    if not a.apply:
        print(json.dumps([s.model_dump(mode="json") for s in initial_sources()]))
        return
    r = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    try:
        print(json.dumps(configure(MessageBusV2Service(r))))
    finally:
        r.close()


if __name__ == "__main__":
    main()
