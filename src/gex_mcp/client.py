"""The two Polygon.io (Massive) requests the tools need: an option chain snapshot and the previous day's close.

The API key is sent in the Authorization header, never in an address, so it cannot end up in a log or an error
message. It is only ever sent to the configured host: paging follows the path of ``next_url``, not its host.
"""
from __future__ import annotations

import os
import re
from datetime import date
from typing import Dict, List, Optional
from urllib.parse import urlsplit

import httpx
from gexkit import occ

from . import __version__

BASE_URL = 'https://api.massive.com'
PAGE_SIZE = 250
MAX_PAGES = 60            # 15,000 contracts

_SYMBOL_RE = re.compile(r'^[A-Z][A-Z0-9]{0,9}(?:\.[A-Z]{1,2})?$')


class GexError(Exception):
    """A problem worth telling the agent about, in plain words."""


def clean_symbol(symbol: str) -> str:
    """'spy' -> 'SPY', 'I:SPX' -> 'SPX'. Anything that is not a ticker is refused before it reaches an address."""
    s = str(symbol or '').strip().upper().removeprefix('I:')
    if not _SYMBOL_RE.match(s):
        raise GexError(f'{symbol!r} is not a ticker symbol. Use one like SPY, BRK.B or SPX.')
    return s


def api_ticker(symbol: str) -> str:
    """The API names indexes with an 'I:' prefix: SPX -> I:SPX."""
    return f'I:{symbol}' if occ.is_index_underlying(symbol) else symbol


class PolygonClient:
    """``api_key`` defaults to POLYGON_API_KEY and ``base_url`` to POLYGON_BASE_URL, then api.massive.com."""

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 transport: Optional[httpx.BaseTransport] = None, timeout: float = 30.0):
        self._key = api_key or os.getenv('POLYGON_API_KEY') or ''
        self._base = (base_url or os.getenv('POLYGON_BASE_URL') or BASE_URL).rstrip('/')
        self._http = httpx.Client(transport=transport, timeout=timeout,
                                  headers={'User-Agent': f'gex-mcp/{__version__}'})

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        if not self._key:
            raise GexError('No API key. Set POLYGON_API_KEY to a Polygon.io (Massive) key in the server settings.')
        try:
            r = self._http.get(self._base + path, params=params, headers={'Authorization': f'Bearer {self._key}'})
        except httpx.HTTPError as e:
            raise GexError(f'Could not reach the market data API ({type(e).__name__}).') from None
        if r.status_code in (401, 403):
            raise GexError('The API refused the request: the key is wrong, or its plan does not include this data. '
                           'Option chain snapshots need a paid options plan.')
        if r.status_code == 429:
            raise GexError('The API rate limit was reached. Wait a minute and try again.')
        if r.status_code != 200:
            raise GexError(f'The market data API answered with HTTP {r.status_code}.')
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise GexError('The market data API sent something that is not a JSON object.')
        return body

    def option_chain(self, symbol: str, expiry_from: date, expiry_to: date) -> List[Dict]:
        """Every contract of ``symbol`` expiring in the range. Never a silently shortened chain: past MAX_PAGES
        it raises, because half a chain gives levels that look right and are not."""
        path: Optional[str] = f'/v3/snapshot/options/{api_ticker(symbol)}'
        params: Optional[dict] = {'limit': PAGE_SIZE, 'expiration_date.gte': expiry_from.isoformat(),
                                  'expiration_date.lte': expiry_to.isoformat()}
        out: List[Dict] = []
        for _ in range(MAX_PAGES):
            body = self._get(path, params)
            out += body.get('results') or []
            if not body.get('next_url'):
                return out
            nxt = urlsplit(body['next_url'])
            path, params = nxt.path + (f'?{nxt.query}' if nxt.query else ''), None
        raise GexError(f'{symbol} has more than {MAX_PAGES * PAGE_SIZE:,} contracts in that range. '
                       'Ask for a smaller max_dte.')

    def previous_close(self, symbol: str) -> Optional[float]:
        results = self._get(f'/v2/aggs/ticker/{api_ticker(symbol)}/prev').get('results') or []
        return float(results[0]['c']) if results and results[0].get('c') else None
