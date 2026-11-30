"""Promote only NIST BODY precision into roles that execute article extraction."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-content-enrichment", "v2-initialization", "v2-o4"]
    release.FILES = ["src/doxagent/message_bus_v2/energy_body.py"]
    release.main()
