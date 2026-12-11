import asyncio
import json
from datetime import date, datetime, timezone

import httpx
import pytest
from gexkit import bs

from gex_mcp import client as client_module
from gex_mcp.client import GexError, PolygonClient, clean_symbol
from gex_mcp.langchain import get_tools
from gex_mcp.server import build_server
from gex_mcp.tools import GexTools

NOW = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)      # still 10 December in New York
EXPIRY = date(2026, 12, 16)
KEY = 'test-key'


def contract(strike, cp, spot=100.0, root='KO', oi=None, **extra):
    t = 6 / 365
    heavy = (cp == 'call') == (strike >= spot)
    c = {
        'details': {'ticker': f"O:{root}{EXPIRY:%y%m%d}{cp[0].upper()}{round(strike * 1000):08d}", 'contract_type': cp,
                    'expiration_date': EXPIRY.isoformat(), 'strike_price': strike, 'shares_per_contract': 100},
        'greeks': {'gamma': float(bs.bs_gamma(spot, strike, t, 0.04, 0.3)),
                   'delta': float(bs.bs_delta(spot, strike, t, 0.04, 0.3, cp))},
        'open_interest': oi if oi is not None else (5000 if heavy else 500), 'day': {'volume': 10},
        'underlying_asset': {'ticker': root, 'price': spot, 'timeframe': 'DELAYED'},
    }
    c.update(extra)
    return c


def ko_chain():
    return [contract(k, cp) for k in range(85, 116) for cp in ('call', 'put')]


class FakeApi:
    """Serves ``chain`` in pages of 25. next_url points at another host, as it would after a rename."""

    def __init__(self, chain, prev=None, status=200):
        self.chain, self.prev, self.status, self.requests = chain, prev, status, []

    def __call__(self, request):
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text='no')
        if request.url.path.endswith('/prev'):
            return httpx.Response(200, json={'results': [{'c': self.prev}] if self.prev else []})
        at = int(request.url.params.get('cursor', 0))
        body = {'results': self.chain[at:at + 25]}
        if at + 25 < len(self.chain):
            body['next_url'] = f'https://elsewhere.example{request.url.path}?cursor={at + 25}'
        return httpx.Response(200, json=body)


def make(api, key=KEY):
    return GexTools(PolygonClient(key, 'https://api.test', transport=httpx.MockTransport(api)), now=lambda: NOW)


def test_gamma_levels_end_to_end():
    api = FakeApi(ko_chain())
    out = make(api).gamma_levels('ko')
    assert (out['symbol'], out['spot'], out['spot_source']) == ('KO', 100.0, 'snapshot (delayed)')
    assert out['contracts_used'] == 62 and out['expiries'] == ['2026-12-16']
    assert out['call_walls'] and all(w['strike'] > 100 for w in out['call_walls'])
    assert out['put_walls'] and all(w['strike'] < 100 for w in out['put_walls'])
    assert 98 <= out['gamma_flip'] <= 101
    assert 'dealers are long calls' in out['caveat'] and 'per 1% move' in out['units']
    json.dumps(out, allow_nan=False)


def test_dates_are_new_york_dates():
    api = FakeApi(ko_chain())
    make(api).gamma_levels('KO', max_dte=7, min_dte=1)
    q = api.requests[0].url.params
    assert (q['expiration_date.gte'], q['expiration_date.lte'], q['limit']) == ('2026-12-11', '2026-12-17', '250')


def test_key_stays_in_the_header_and_on_our_host():
    api = FakeApi(ko_chain())
    make(api).gamma_levels('KO')
    assert len(api.requests) == 3
    for r in api.requests:
        assert r.url.host == 'api.test' and KEY not in str(r.url)
        assert r.headers['authorization'] == f'Bearer {KEY}'


def test_unusable_contracts_are_dropped_and_counted():
    chain = ko_chain() + [
        contract(100, 'call', root='KO1', oi=10**6),
        contract(101, 'call', details={'ticker': 'O:KO261216C00101000', 'shares_per_contract': 12}),
        contract(150, 'call', greeks={}),
        contract(102, 'put', oi=0),
    ]
    out = make(FakeApi(chain)).gamma_levels('KO')
    assert out['contracts_dropped'] == {'adjusted': 2, 'no_greeks': 1, 'no_open_interest': 1}
    assert out['contracts_used'] == 62


def test_index_prefix_weekly_root_and_value_field():
    chain = [contract(k, cp, root='SPXW', underlying_asset={'ticker': 'I:SPX', 'value': 100.0})
             for k in range(90, 111) for cp in ('call', 'put')]
    api = FakeApi(chain)
    out = make(api).gamma_levels('I:SPX')
    assert api.requests[0].url.path == '/v3/snapshot/options/I:SPX'
    assert (out['symbol'], out['spot'], out['profile'], out['contracts_used']) == ('SPX', 100.0, 'index', 42)


def test_spot_falls_back_to_previous_close_then_asks():
    chain = [dict(c, underlying_asset={'ticker': 'KO'}) for c in ko_chain()]
    out = make(FakeApi(chain, prev=99.5)).gamma_levels('KO')
    assert (out['spot'], out['spot_source']) == (99.5, 'previous close')
    with pytest.raises(GexError, match='Pass the current price as spot'):
        make(FakeApi(chain)).gamma_levels('KO')
    assert make(FakeApi(chain)).gamma_levels('KO', spot=101)['spot_source'] == 'argument'


def test_strike_profile():
    out = make(FakeApi(ko_chain())).strike_profile('KO', top=5)
    strikes = [s['strike'] for s in out['strikes']]
    assert len(strikes) == 5 and strikes == sorted(strikes) and out['strikes_total'] == 31
    assert all(95 <= k <= 105 for k in strikes)
    assert set(out['strikes'][0]) == {'strike', 'distance_pct', 'call_gex', 'put_gex', 'net_gex', 'call_oi', 'put_oi'}
    with pytest.raises(GexError):
        make(FakeApi(ko_chain())).strike_profile('KO', top=0)


def test_a_chain_is_never_cut_short(monkeypatch):
    monkeypatch.setattr(client_module, 'MAX_PAGES', 2)
    with pytest.raises(GexError, match='smaller max_dte'):
        make(FakeApi(ko_chain())).gamma_levels('KO')


@pytest.mark.parametrize('bad', ['', '../v1/secrets', 'SPY?x=1', 'SPY/..', 'A B', None])
def test_symbols_are_checked(bad):
    with pytest.raises(GexError):
        clean_symbol(bad)


def test_clean_symbol():
    assert [clean_symbol(s) for s in ('spy', ' brk.b ', 'I:SPX')] == ['SPY', 'BRK.B', 'SPX']


@pytest.mark.parametrize('status,words', [(401, 'key is wrong'), (403, 'plan'), (429, 'rate limit'), (500, 'HTTP 500')])
def test_api_errors_are_plain_and_hide_the_key(status, words):
    with pytest.raises(GexError, match=words) as e:
        make(FakeApi([], status=status)).gamma_levels('KO')
    assert KEY not in str(e.value)


def test_missing_key_and_empty_range(monkeypatch):
    monkeypatch.delenv('POLYGON_API_KEY', raising=False)
    with pytest.raises(GexError, match='POLYGON_API_KEY'):
        make(FakeApi(ko_chain()), key=None).gamma_levels('KO')
    with pytest.raises(GexError, match='larger max_dte'):
        make(FakeApi([])).gamma_levels('KO')
    with pytest.raises(GexError, match='min_dte'):
        make(FakeApi([])).gamma_levels('KO', max_dte=1, min_dte=5)


def test_pure_tools():
    t = make(FakeApi([]))
    assert t.classify_option_trade(1.18, 1.0, 1.2)['side'] == 'buy'
    assert t.classify_option_trade(1.18, 1.0, 1.2, quote_age_s=61, dte=30)['unknown_reason'] == 'stale'
    assert t.classify_option_trade(1.18, 1.0, 1.2, quote_age_s=61, dte=90)['side'] == 'buy'
    p = t.parse_option_symbol('O:NVDA270319P00185000')
    assert (p['root'], p['expiry'], p['option_type'], p['strike']) == ('NVDA', '2027-03-19', 'put', 185.0)
    assert t.parse_option_symbol('MOD1270319C00030000')['looks_adjusted'] is True
    with pytest.raises(GexError):
        t.parse_option_symbol('NVDA')


# ------------------------------------------------------------------------------------------ through MCP

def mcp_session(api, steps):
    """Run ``steps(session)`` against the server through a real in-memory MCP connection."""
    server = build_server(make(api))

    async def go():
        try:
            from mcp import Client                                  # mcp 2.x
        except ImportError:
            from mcp.shared.memory import create_connected_server_and_client_session as connect
            async with connect(server._mcp_server) as s:
                return await steps(s)
        async with Client(server) as s:
            return await steps(s)
    return asyncio.run(go())


def is_error(result):
    return getattr(result, 'is_error', None) or getattr(result, 'isError', False)


def test_mcp_lists_tools_with_arguments():
    async def steps(s):
        return (await s.list_tools()).tools
    tools = {t.name: t for t in mcp_session(FakeApi([]), steps)}
    assert set(tools) == {'gamma_levels', 'strike_profile', 'classify_option_trade', 'parse_option_symbol'}
    schema = getattr(tools['gamma_levels'], 'input_schema', None) or tools['gamma_levels'].inputSchema
    assert set(schema['properties']) == {'symbol', 'max_dte', 'min_dte', 'spot'} and schema['required'] == ['symbol']
    assert 'caveat' in tools['gamma_levels'].description


def test_mcp_call_and_error_message():
    async def steps(s):
        return (await s.call_tool('gamma_levels', {'symbol': 'KO'}), await s.call_tool('gamma_levels', {'symbol': '?'}))
    good, bad = mcp_session(FakeApi(ko_chain()), steps)
    assert not is_error(good) and json.loads(good.content[0].text)['symbol'] == 'KO'
    assert is_error(bad) and 'not a ticker symbol' in bad.content[0].text


# ------------------------------------------------------------------------------------------ through LangChain

def test_langchain_tools():
    tools = {t.name: t for t in get_tools(tools=make(FakeApi(ko_chain())))}
    assert len(tools) == 4 and set(tools['gamma_levels'].args) == {'symbol', 'max_dte', 'min_dte', 'spot'}
    assert tools['gamma_levels'].invoke({'symbol': 'KO'})['regime']
    assert asyncio.run(tools['strike_profile'].ainvoke({'symbol': 'KO', 'top': 3}))['strikes_total'] == 31
    assert 'not a ticker symbol' in tools['gamma_levels'].invoke({'symbol': '?'})
