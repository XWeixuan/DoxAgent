"""Release reviewed BODY deltas over the running role images."""
import ast
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import dynamic_ownership_release as release

BASE = "f67b592b3"
EXPECTED = {'v2-site-access': {'src/doxagent/site_strategy/runtime.py': 'b2543b15a0c6e8b46432109812078e1a601166e09141d05eac8de1bbdbc0db3a', 'src/doxagent/site_strategy/investing_document.py': '74458d57f13ec79ef8baba27c591da443277dbce9a75de1a6182b408d072a20c', 'src/doxagent/site_strategy/budget.py': '2bdf50699d45bfe282cc047bc68fc1fff127bcb1616b958ce3874975b420d8dc', 'src/doxagent/site_strategy/fetch_anchors.py': '8e0e2fc602862289115a1a51185fe44522e9b0d1d4657ffd54592b5eb10d2b6e', 'src/doxagent/site_strategy/governance_repository.py': 'a32b387d7b235f0491dbe5efdc737519e8cffa83c89e7e052fbba16f08fa061e', 'src/doxagent/site_strategy/service.py': 'd7cd4809eff208ff539297d8de91c201894106f6c404351be3405400f2c7d274', 'src/doxagent/content_enrichment/quality.py': '17c769b8a277878cc859a4111acc852335c8b27df4d92a76a4dc9a5ad2476281', 'src/doxagent/content_enrichment/publisher_documents.py': 'f8385faea2da7b64c62d6865fe5b394147e9c8c53cb91c04b51665579a075052'}, 'v2-content-enrichment': {'src/doxagent/content_enrichment/quality.py': '43e1a43181045053810fc56764c1753168a9595d0b5ed8ffd1cd2747caa3aa69', 'src/doxagent/content_enrichment/publisher_documents.py': '626f4e0e3c0eb4fb07f1c057062bccc1205cd30d989af657a83570ea6ebea413', 'src/doxagent/message_bus_v2/live_repository.py': 'c2af8600ab611408485264427bf31afb73aba4666fda2d5d83db5a2bacf2e6e2'}}
OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"


def transform(role, path, desired):
    raw = subprocess.check_output(["docker", "exec", "doxagent-v2-" + role + "-1", "cat", "/app/" + path])
    normal = raw.replace(b"\r\n", b"\n")
    assert hashlib.sha256(normal).hexdigest() == EXPECTED[role][path], (role, path, "baseline drift")
    desired = desired.replace(b"\r\n", b"\n")
    if path.endswith("/live_repository.py"):
        # Keep role-specific deployed discovery and dedup code. Only renew's
        # persisted round argument is missing from this role's accepted source.
        def method(source):
            return next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef) and n.name == "renew")
        before, after = method(normal), method(desired)
        lines = normal.splitlines(keepends=True)
        lines[before.lineno - 1:before.end_lineno] = desired.splitlines(keepends=True)[after.lineno - 1:after.end_lineno]
        value = b"".join(lines)
        assert "fetch_round" in ast.unparse(method(value).args)
    else:
        patch = subprocess.check_output(["sudo", "-u", "ubuntu", "git", "-C", str(release.REPO), "diff", BASE, COMMIT, "--", path])
        if not patch:
            return raw
        with tempfile.TemporaryDirectory(dir=release.ROOT, prefix="body-20261228-") as folder:
            p = Path(folder) / path
            p.parent.mkdir(parents=True)
            p.write_bytes(normal)
            subprocess.run(["git", "apply", "--check", "-"], input=patch, cwd=folder, check=True)
            subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], input=patch, cwd=folder, check=True)
            value = p.read_bytes()
    return value.replace(b"\n", b"\r\n") if b"\r\n" in raw and raw.count(b"\r\n") == raw.count(b"\n") else value


if __name__ == "__main__":
    COMMIT = sys.argv[sys.argv.index("--commit") + 1]
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda c, p: OWNER.read_bytes() if p == "scripts/ops/storage_release.py" else original(c, p)
    release.ROLES = list(EXPECTED)
    release.FILES_BY_ROLE = {role: list(paths) for role, paths in EXPECTED.items()}
    release.SOURCE_TRANSFORM = transform
    release.COPY_ROOTS = ("src/doxagent",)
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
