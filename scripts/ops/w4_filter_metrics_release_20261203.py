"""W4 filter/KPI overlay on current serving roles; no business worker restart."""
import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-projector", "v2-maintenance", "v2-web"]
    release.FILES = [
        "src/doxagent/api_v2/runtime.py",
        "src/doxagent/api_v2/wire_schema.json",
        "src/doxagent/v2_read/decision_metrics.py",
        "src/doxagent/v2_read/repository.py",
    ]
    release.COPY_ROOTS = ("src",)
    release.main()
