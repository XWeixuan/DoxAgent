"""Web-only W4 DROP visual alignment using the existing release owner."""
import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-web"]
    release.FILES = []
    release.main()
