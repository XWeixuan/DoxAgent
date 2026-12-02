"""Gated W4 rollout on current immutable role images using the formal owner."""
import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-projector", "v2-control", "v2-maintenance", "codex-worker", "v2-scheduler"]
    release.FILES = ['src/doxagent/api_v2/runtime.py', 'src/doxagent/api_v2/wire_schema.json', 'src/doxagent/codex_worker/schema.py', 'src/doxagent/codex_worker/sdk_runtime.py', 'src/doxagent/persistent_runtime_v2/execution_bundle.py', 'src/doxagent/persistent_runtime_v2/factory.py', 'src/doxagent/persistent_runtime_v2/openai_platform.py', 'src/doxagent/persistent_runtime_v2/openrouter.py', 'src/doxagent/persistent_runtime_v2/prompts.py', 'src/doxagent/persistent_runtime_v2/schema.py', 'src/doxagent/persistent_runtime_v2/service.py', 'src/doxagent/persistent_runtime_v2/w3.py', 'src/doxagent/persistent_runtime_v2/w3_consensus.py', 'src/doxagent/persistent_runtime_v2/w3_models.py', 'src/doxagent/persistent_runtime_v2/w4_config.py', 'src/doxagent/settings.py', 'src/doxagent/v2_read/runtime.py', 'prompts/persistent_runtime_v2/w4_r1.md']
    release.COPY_ROOTS = ("src", "prompts")
    release.ENV_BY_ROLE = {"v2-scheduler": {
        "DOXAGENT_PERSISTENT_RUNTIME_V2_W4_ENABLED": "true",
        "DOXAGENT_PERSISTENT_RUNTIME_V2_W4_REASONING_EFFORT": "xhigh",
        "DOXAGENT_PERSISTENT_RUNTIME_V2_LIGHTWEIGHT_W3_SOL": "true",
    }}
    release.main()
