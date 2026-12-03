"""Overlay only Site Access cold-standby modules on its accepted production image."""
import dynamic_ownership_release as release

release.FILES_BY_ROLE = {'v2-site-access': [
    'src/doxagent/site_strategy/' + name + '.py'
    for name in ['api', 'failover', 'governance_models', 'health', 'schema', 'scope',
                 'service', 'worker_manager', 'worker_runtime', 'investing_standby']
]}
release.ROLES = list(release.FILES_BY_ROLE)

if __name__ == '__main__':
    release.main()
