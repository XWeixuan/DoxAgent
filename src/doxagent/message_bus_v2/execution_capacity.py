"""Process-local source execution sizing; other service callers keep defaults."""
import os

ENABLED = os.environ.get('DOXAGENT_SOURCE_EXECUTION_CAPACITY', '') == '1'

def sized(old, new):
    return new if ENABLED else old

def configure_loop():
    """Size ordinary IO threads once; regex/read executors stay independent."""
    if not ENABLED:
        return
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    loop=asyncio.get_running_loop()
    if not getattr(loop,'_dox_source_io_configured',False):
        loop.set_default_executor(ThreadPoolExecutor(max_workers=32,thread_name_prefix='source-io'))
        loop._dox_source_io_configured=True

from functools import lru_cache
@lru_cache(maxsize=1)
def _primary_transports():
    import json
    from pathlib import Path
    catalogue=json.loads(Path(__file__).with_name('source_catalog.json').read_text(encoding='utf-8'))
    return {key:tuple(value.get('listing',{}).get('primary',())) for key,value in catalogue['sources'].items()}

def listing_is_browser(source_id):
    modes=_primary_transports().get(source_id)
    return modes is None or any('CHROME' in mode or 'BROWSER' in mode for mode in modes)
