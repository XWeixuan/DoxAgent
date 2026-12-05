"""Ship the QCI repeat-discovery correction only to its physical acquisition owner."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-message-collector"]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.FILES = [
        "src/doxagent/message_bus_v2/" + name
        for name in (
            "collection_plane/worker.py",
            "corporate_ir/parsers.py",
            "corporate_ir/quantum.py",
            "corporate_ir/coordinator.py",
        )
    ]
    release.main()
