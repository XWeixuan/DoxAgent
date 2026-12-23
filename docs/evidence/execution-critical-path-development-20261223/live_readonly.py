"""Bounded candidate integration: 3 L1 streams, no orders/account requests."""
import json
import sqlite3
import time
from datetime import UTC, datetime
from doxagent.trade_execution.schema import historical_profile
from doxagent.trade_execution.data_session import ReadOnlyDataSession
from doxagent.trade_execution.market_data import ReadOnlyQuotes

db = sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro', uri=True)
db.execute('PRAGMA query_only=ON')
profiles = [json.loads(row[0]) for row in db.execute('SELECT payload FROM te_profiles')]
db.close()
profile = next(historical_profile(p) for p in profiles if p['environment']=='LIVE')
profile = profile.model_copy(update={'host':'172.17.0.1','port':7497})
session = ReadOnlyDataSession(profile)
reader = ReadOnlyQuotes.__new__(ReadOnlyQuotes)
import threading
reader.session, reader.profile, reader.source = session, profile, {'name':'candidate-readonly'}
reader.lock, reader.contracts = threading.Lock(), {}
counts = {'subscribe':0, 'cancel':0}
started = datetime.now(UTC).isoformat()
summary = {s:dict(observations=0, quiet_valid=0, invalid=0, max_side_age_seconds=0) for s in ['ALM','BIOA','TQQQ']}
try:
    session.connect()
    app = session.app
    def forbidden(*args, **kwargs): raise AssertionError('TRADING_AND_ACCOUNT_REQUESTS_FORBIDDEN')
    for method in ['placeOrder','cancelOrder','reqPositions','reqAccountSummary','reqAccountUpdates']:
        setattr(app, method, forbidden)
    request, cancel = app.reqMktData, app.cancelMktData
    def subscribe(*args, **kwargs):
        counts['subscribe'] += 1
        return request(*args, **kwargs)
    def canceled(*args, **kwargs):
        counts['cancel'] += 1
        return cancel(*args, **kwargs)
    app.reqMktData, app.cancelMktData = subscribe, canceled
    contracts = {s:reader.contract(s,'SMART') for s in summary}
    for contract in contracts.values(): reader.subscribe_quote(contract, 'temporary-validation')
    deadline = time.monotonic()+120
    while time.monotonic()<deadline:
        time.sleep(5)
        for symbol, contract in contracts.items():
            quote = reader.watch_quote(contract, 'temporary-validation', side='BUY', strategy=profile.strategy, both=True)
            item = summary[symbol]; item['observations'] += 1
            ages = [time.time()-quote.get(side+'_received_at',time.time()) for side in ['bid','ask']]
            item['max_side_age_seconds'] = max(item['max_side_age_seconds'], *ages)
            if quote['_diagnostic']:
                item['invalid'] += 1
                item['last_diagnostic'] = quote['_diagnostic']['reason']
            elif max(ages)>5:
                item['quiet_valid'] += 1
                assert reader.pricing_snapshot(contract,'BUY',strategy=profile.strategy,both=True)
                assert reader.current_subscription(contract,quote,'BUY',profile.strategy,both=True)
    before_close = dict(counts)
finally:
    session.close()
print(json.dumps(dict(started_at=started,finished_at=datetime.now(UTC).isoformat(),
    samples=summary,counts_before_close=before_close,counts_after_close=counts,
    healthy_before_close=all(not s['invalid'] for s in summary.values()),
    no_trading=True, production_code_unchanged=True)))
