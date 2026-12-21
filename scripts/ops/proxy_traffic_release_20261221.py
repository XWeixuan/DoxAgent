"""Release only the approved Collector bandwidth delta over its current image."""
import hashlib
import subprocess

import dynamic_ownership_release as release

FILES = ['src/doxagent/message_bus_v2/' + name for name in (
    'technology_sources.py', 'rss_http_race.py', 'barrons_listing.py')]
BASE_HASHES = dict(zip(FILES, (
    '013310ca11b8edb8a3516833a83a4df6c5c42789a8ea26888eba5872e6195026',
    '2971a1783ccfbaf957175e6bea02b31d45bd6610ec8f817945197f75fe86358b',
    '772353ff06dedc9cfdca64db1c97db617601d29a5da79608987ae070e6ed638b')))


def checked_source(role, path, desired):
    current = subprocess.check_output(['docker', 'exec', 'doxagent-v2-' + role + '-1',
                                       'cat', '/app/' + path])
    assert hashlib.sha256(current).hexdigest() in {
        BASE_HASHES[path], hashlib.sha256(desired).hexdigest()}, 'production source drift: ' + path
    return desired


if __name__ == '__main__':
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': FILES}
    release.COPY_ROOTS = ('src/doxagent/message_bus_v2',)
    release.SOURCE_TRANSFORM = checked_source
    release.main()
