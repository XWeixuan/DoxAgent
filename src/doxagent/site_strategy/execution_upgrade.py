"""Narrow, revision-checked BODY budget upgrade; dry-run by default."""
from __future__ import annotations


def newsfile_body_budget(repository, *, expected_revision=None, apply=False):
    spec=repository.get_strategy('newsfile')
    head=repository.get_head('newsfile')
    if not spec or not head:
        raise ValueError('newsfile strategy is not installed')
    prior=spec.body.parameters.get('browser_timeout_seconds')
    result={'site_id':'newsfile','revision':spec.revision,'before':prior,'after':30,'applied':False}
    if prior==30:
        return result
    if prior!=15:
        raise ValueError('unexpected BODY budget; preserve current configuration and review its diff')
    if apply:
        if expected_revision is None or expected_revision!=spec.revision:
            raise ValueError('exact expected revision required')
        body=spec.body.model_copy(update={'parameters':{**spec.body.parameters,'browser_timeout_seconds':30}})
        stored=repository.apply_strategy(spec.model_copy(update={'body':body}),
            expected_revision=expected_revision,actor='execution-efficiency-20261209',enabled=head.enabled)
        result.update(applied=True,revision=stored.revision)
    return result


def main():
    import argparse,json
    from .repository import SiteStrategyRepository
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('registry')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--expected-revision',type=int)
    args=parser.parse_args()
    repo=SiteStrategyRepository(args.registry,read_only=not args.apply)
    try:
        print(json.dumps(newsfile_body_budget(repo,expected_revision=args.expected_revision,apply=args.apply)))
    finally:
        repo.close()


if __name__=='__main__':
    main()
