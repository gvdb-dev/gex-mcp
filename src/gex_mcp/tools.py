"""The tools themselves, as plain methods. ``server`` offers them over MCP and ``langchain`` as LangChain tools.

Each method's docstring is what an agent reads when it decides which tool to call.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from gexkit import exposure, flow, levels, occ

from .client import GexError, PolygonClient, clean_symbol

NEW_YORK = ZoneInfo('America/New_York')
UNITS = 'GEX is in dollars per 100% move; divide by 100 for dollars per 1% move.'
MAX_STRIKES = 100


def _rounded(value: Any) -> Any:
    """Plain, short numbers: agents pay for every digit."""
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_rounded(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    f = float(value)
    if not math.isfinite(f):
        return None
    return round(f) if abs(f) >= 1e5 else round(f, 4)


def _number(value: Any) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class GexTools:
    def __init__(self, client: Optional[PolygonClient] = None, now: Optional[Callable[[], datetime]] = None):
        self.client = client or PolygonClient()
        self._now = now or (lambda: datetime.now(timezone.utc))

    # ---------------------------------------------------------------------------------------- chain

    def _load(self, symbol: str, min_dte: int, max_dte: int, spot: Optional[float]) -> Tuple[List[Dict], Dict]:
        """(strike rows summed over the expiries, facts about the data they came from)."""
        symbol = clean_symbol(symbol)
        if not 0 <= min_dte <= max_dte:
            raise GexError('min_dte must be 0 or more, and no larger than max_dte.')
        if spot is not None and (_number(spot) is None or spot <= 0):
            raise GexError('spot must be a positive number.')
        now = self._now()
        today: date = now.astimezone(NEW_YORK).date()
        chain = self.client.option_chain(symbol, today + timedelta(days=min_dte), today + timedelta(days=max_dte))
        if not chain:
            raise GexError(f'No {symbol} options expire in {min_dte} to {max_dte} days. Try a larger max_dte.')

        rows, dropped = [], {'adjusted': 0, 'no_greeks': 0, 'no_open_interest': 0}
        underlying: Dict = {}
        for c in chain:
            details, greeks = c.get('details') or {}, c.get('greeks') or {}
            asset = c.get('underlying_asset') or {}
            if not underlying and (_number(asset.get('price')) or _number(asset.get('value'))):
                underlying = asset
            ticker = details.get('ticker')
            parsed = occ.parse_contract(ticker)
            if (parsed is None or not occ.is_standard_contract(ticker, symbol)
                    or details.get('shares_per_contract', 100) != 100):
                dropped['adjusted'] += 1
                continue
            gamma, delta = _number(greeks.get('gamma')), _number(greeks.get('delta'))
            if gamma is None or delta is None:
                dropped['no_greeks'] += 1
                continue
            oi = _number(c.get('open_interest'))
            if not oi or oi < 0:
                dropped['no_open_interest'] += 1
                continue
            volume = _number((c.get('day') or {}).get('volume')) or 0
            rows.append((parsed.expiry, parsed.strike, parsed.option_type, oi, volume, gamma, delta))
        if not rows:
            raise GexError(f'None of the {len(chain)} {symbol} contracts had both greeks and open interest '
                           f'(dropped: {dropped}).')

        if spot is not None:
            price, source = float(spot), 'argument'
        elif underlying:
            price = _number(underlying.get('price')) or _number(underlying.get('value'))
            source = f"snapshot ({str(underlying.get('timeframe') or 'timeframe not given').lower()})"
        else:
            price, source = self.client.previous_close(symbol), 'previous close'
        if not price:
            raise GexError(f'No price for {symbol} on this plan. Pass the current price as spot.')

        strikes = exposure.collapse_strikes(exposure.strike_profile(rows, price, today))
        facts = {
            'symbol': symbol, 'as_of': now.astimezone(timezone.utc).isoformat(timespec='seconds'),
            'spot': price, 'spot_source': source,
            'expiries': [d.isoformat() for d in sorted({r[0] for r in rows})],
            'contracts_used': len(rows), 'contracts_dropped': dropped,
            'units': UNITS, 'caveat': exposure.CONVENTION_CAVEAT,
        }
        return strikes, facts

    # ---------------------------------------------------------------------------------------- tools

    def gamma_levels(self, symbol: str, max_dte: int = 7, min_dte: int = 0,
                     spot: Optional[float] = None) -> Dict[str, Any]:
        """Dealer gamma levels for a US stock, ETF or index: gamma walls, gamma flip, gamma max pain, pin zone and
        gamma regime, from its live option chain.

        max_dte and min_dte choose the expiries, in calendar days from today in New York. spot is only needed when
        the data plan has no price for the underlying; leave it out otherwise. The levels are estimates that assume
        dealers are long calls and short puts. They describe positioning, not where the price will go: pass the
        caveat on when you report them.
        """
        strikes, facts = self._load(symbol, min_dte, max_dte, spot)
        out = levels.gamma_levels(strikes, facts['spot'], symbol=facts['symbol'])
        if out is None:
            raise GexError(f"No strike of {facts['symbol']} has any gamma exposure in that range.")
        return _rounded({**facts, **out})

    def strike_profile(self, symbol: str, top: int = 15, max_dte: int = 7, min_dte: int = 0,
                       spot: Optional[float] = None) -> Dict[str, Any]:
        """Gamma exposure strike by strike for a US stock, ETF or index: call, put and net GEX and open interest for
        the strikes with the most gamma, in strike order.

        Use it to see what is behind the levels from gamma_levels. top is how many strikes to return (at most 100).
        max_dte, min_dte and spot work as in gamma_levels.
        """
        if not 1 <= top <= MAX_STRIKES:
            raise GexError(f'top must be between 1 and {MAX_STRIKES}.')
        strikes, facts = self._load(symbol, min_dte, max_dte, spot)
        biggest = sorted(strikes, key=lambda s: -(abs(s['call_gex']) + abs(s['put_gex'])))[:top]
        columns = ('strike', 'distance_pct', 'call_gex', 'put_gex', 'net_gex', 'call_oi', 'put_oi')
        return _rounded({**facts, 'strikes_total': len(strikes),
                         'net_gex_total': sum(s['net_gex'] for s in strikes),
                         'strikes': [{c: s[c] for c in columns} for s in sorted(biggest, key=lambda s: s['strike'])]})

    def classify_option_trade(self, price: float, bid: float, ask: float, quote_age_s: float = 0.0,
                              dte: Optional[int] = None) -> Dict[str, Any]:
        """Whether one option trade was closer to a buy or a sell, from the bid and ask at that moment.

        quote_age_s is how old the quote was when the trade printed, in seconds. dte is days to expiry: contracts
        over 60 days out are allowed an older quote. side is buy, sell, two_sided or unknown; ask_pos runs from 0 (at
        the bid) to 1 (at the ask). Only for single-leg trades: a spread's price says nothing about one leg.
        """
        if any(_number(x) is None for x in (price, bid, ask, quote_age_s)) or price <= 0 or quote_age_s < 0:
            raise GexError('price must be positive, quote_age_s must be 0 or more, and all of them finite numbers.')
        printed = 10**18
        r = flow.classify_side(price, bid, ask, printed, printed - round(quote_age_s * 1e9), dte=dte)
        return _rounded({'side': r.side, 'ask_pos': r.ask_pos, 'unknown_reason': r.unknown_reason,
                         'quote_age_limit_s': flow.quote_age_limit_s(dte)})

    def parse_option_symbol(self, ticker: str) -> Dict[str, Any]:
        """Split an OCC option symbol such as O:NVDA270319P00185000 into root, expiry, call or put, and strike.

        looks_adjusted is true when the root ends in a digit (MOD1), which usually means a corporate action changed
        what the contract delivers, so it is no longer 100 plain shares.
        """
        c = occ.parse_contract(ticker)
        if c is None:
            raise GexError(f'{ticker!r} is not an OCC option symbol. They look like O:NVDA270319P00185000.')
        return {'ticker': c.ticker, 'root': c.root, 'expiry': c.expiry.isoformat(), 'option_type': c.option_type,
                'strike': c.strike, 'looks_adjusted': c.root[-1].isdigit()}

    def all(self) -> List[Callable]:
        return [self.gamma_levels, self.strike_profile, self.classify_option_trade, self.parse_option_symbol]
