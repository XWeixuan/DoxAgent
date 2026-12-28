"""Release reviewed BODY deltas over the running role images."""
import ast
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import dynamic_ownership_release as release

BASE = "c3ec7c45b"
EXPECTED = {'v2-site-access': {'src/doxagent/site_strategy/runtime.py': '53606d173b8aaf976bcf2bf882ff9da8c2683e95b91d5f0ff7e6873edeefaa2b', 'src/doxagent/site_strategy/budget.py': 'debd2fdc205413095dffd7c5c34637411f8437450107a913269f75812aa9e1eb', 'src/doxagent/site_strategy/fetch_anchors.py': 'f1605187eb963c60cf13a859edbc9da3ca8b745df238da802306b894faca681f', 'src/doxagent/site_strategy/governance_repository.py': 'd9fec4ec2bf818b2b2d4c35a2accf784703a36bb7d77e7f8af6033185c5a023b', 'src/doxagent/site_strategy/service.py': 'b98c17df506b84cf4dbbc2a11aafdbad3ffcf611e1f22d7a2349dcb0e072b1c6', 'src/doxagent/content_enrichment/quality.py': '97da86f5a92d74950d15ea572b2f65b5c041e9ac707aed123a5803caa2601430', 'src/doxagent/content_enrichment/publisher_documents.py': 'e0de3b3a3e8036e8a1647b7d036b4eb97160288a08a4475abe60c0c58282e109'}, 'v2-content-enrichment': {'src/doxagent/content_enrichment/quality.py': '5e41252c42a5fd89f502d64d1f6dcdc3cafe9fb4860c1d1fc12071866098444b', 'src/doxagent/content_enrichment/publisher_documents.py': '4b5cf66556b0cc6465154524ed7ee539d1f9ad0b08f3c4bb02a08e0dd7525c8b', 'src/doxagent/message_bus_v2/live_repository.py': 'b5609fe30e5f10dabb6a1d6b71c29854c17f860516d00878a175905a9b4019de'}}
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
