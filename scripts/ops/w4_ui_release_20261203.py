"""W4 presentation overlay; business scheduler and model workers stay running."""
import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-projector", "v2-maintenance", "v2-web"]
    release.FILES = [
        "src/doxagent/api_v2/case_detail.py",
        "src/doxagent/api_v2/case_evidence.py",
        "src/doxagent/api_v2/overview.py",
        "src/doxagent/api_v2/wire_schema.json",
        "src/doxagent/v2_read/graph.py",
        "src/doxagent/v2_read/native_content.py",
        "src/doxagent/v2_read/serving_fields.py",
    ]
    release.COPY_ROOTS = ("src",)
    release.main()
