"""Narrow reviewed exit strategy overlay; use the existing component release owner."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    # Control preserves desired dictionaries and does not parse this new selector;
    # it needs no code change or restart for this release.
    release.ROLES = ['v2-api', 'v2-delivery', 'v2-scheduler', 'v2-executor', 'v2-web']
    shared = ['src/doxagent/trade_execution/planning.py',
              'src/doxagent/trade_execution/ibkr_session.py',
              'src/doxagent/trade_execution/strategy.py',
              'src/doxagent/trade_execution/repository.py']
    shared += ['src/doxagent/exit_strategy/' + n for n in
               ['schema.py', 'engine.py', 'dynamic.py', 'market.py', 'repository.py', 'runner.py']]
    release.FILES = shared + ['src/doxagent/api_v2/wire_schema.json']
    release.FILES_BY_ROLE = {role: shared + (['src/doxagent/api_v2/wire_schema.json']
                                if role == 'v2-api' else [])
                            for role in release.ROLES if role != 'v2-web'}
    release.COPY_ROOTS = ('src',)
    release.main()
