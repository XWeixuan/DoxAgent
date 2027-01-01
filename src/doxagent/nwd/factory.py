import os


def installed():
    return os.environ.get("DOXAGENT_NWD_INSTALLED", "false").lower() == "true"


def build(settings, runtime, bus):
    if not installed():
        return None
    from doxagent.persistent_runtime_v2.openai_platform import OpenAIPlatformClient

    from .models import Models
    from .repository import NwdRepository
    from .service import NwdService

    key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
    models = Models(
        runtime._w3_agent._worker,
        OpenAIPlatformClient(key),
        runtime.journal,
        settings.persistent_runtime_v2_prompt_root,
    )
    liquidity = None
    if os.environ.get("DOXAGENT_NWD_LIQUIDITY_ENABLED", "false").lower() == "true":
        from .bus import securities
        from .liquidity import LiquidityReader

        liquidity = LiquidityReader(
            os.environ.get("DOXAGENT_NWD_LIQUIDITY_ROOT", "/data/nwd/liquidity"),
            securities(bus.repository).version,
            symbols=securities(bus.repository).symbols,
        ).start()
    return NwdService(NwdRepository(runtime.journal), bus, models, liquidity=liquidity)
