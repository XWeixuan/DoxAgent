"""Work-package overlays on actual running component images."""
import sys
import dynamic_ownership_release as release

PACKAGES = {
    'google': {'v2-message-collector': ['message_bus_v2/publisher_http.py']},
}

if __name__ == '__main__':
    package = sys.argv.pop(1)
    release.FILES_BY_ROLE = {role: ['src/doxagent/' + p for p in paths]
                             for role, paths in PACKAGES[package].items()}
    release.ROLES = list(release.FILES_BY_ROLE)
    release.main()
