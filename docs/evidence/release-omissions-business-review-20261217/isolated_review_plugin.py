import os,sys,types
from pathlib import Path
import pytest

@pytest.fixture(autouse=True)
def deployed_repository(monkeypatch):
    variant=os.environ.get("REVIEW_VARIANT","main")
    if variant=="main":
        return
    path=Path(os.environ["REVIEW_ROOT"])/"docs/evidence/release-omissions-audit-20261217/production-current/v2-message-bus/src/doxagent/message_bus_v2/live_repository.py"
    s=path.read_text(encoding="utf8")
    if variant=="m1":
        start=s.index("        known_head = None",s.index("    def prepare_publication"))
        end=s.index("        from .schema import RawMessageInput",start)
        block=s[start:end].replace("tuple(head[:4])","tuple(head)")
        s=s[:start]+s[end:]
        at=s.index("            checked.update(extra_checked)",start)+len("            checked.update(extra_checked)\n")
        s=s[:at]+block+s[at:]
        s=s.replace("SELECT raw_message_id,content_hash,raw_hash,revision FROM raw_messages WHERE raw_message_id=?","SELECT raw_message_id,content_hash,raw_hash,revision,data_json FROM raw_messages WHERE raw_message_id=?")
    m=types.ModuleType("doxagent.message_bus_v2.review_repository")
    sys.modules[m.__name__]=m
    exec(compile(s,str(path), "exec"),m.__dict__)
    monkeypatch.setattr("doxagent.message_bus_v2.live.LiveRepository",m.LiveRepository)
