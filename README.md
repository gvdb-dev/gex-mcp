# gex-mcp

[![PyPI](https://img.shields.io/pypi/v/gex-mcp)](https://pypi.org/project/gex-mcp/)

Options gamma exposure (GEX) for AI agents. An [MCP](https://modelcontextprotocol.io) server that turns a live option chain into gamma walls, the gamma flip, gamma max pain, pin zones and the gamma regime, so you can ask "where are the gamma walls in SPY this week?" and get numbers computed from the chain, not recalled.

It works with Claude Desktop, Cursor and any other MCP client, and the same tools are available for LangChain. You bring your own [Polygon.io](https://polygon.io) (now Massive) API key.

## Set it up

You need Python 3.10 or later, [uv](https://docs.astral.sh/uv/), and a Polygon / Massive plan that includes option chain snapshots (Options Starter or above).

**Claude Desktop:** add this to `claude_desktop_config.json`. **Cursor:** add it to `~/.cursor/mcp.json`.

```json
{
  "mcpServers": {
    "gex": {
      "command": "uvx",
      "args": ["gex-mcp"],
      "env": { "POLYGON_API_KEY": "your-key" }
    }
  }
}
```

Without uv, install it with `pip install gex-mcp` and use `gex-mcp` as the command, with no arguments.

## Status

Beta. The calculations are tested. If something looks wrong, please [open an issue](https://github.com/gvdb-dev/gex-mcp/issues).

## Tools

| Tool | What it returns |
| --- | --- |
| `gamma_levels(symbol, max_dte=7, min_dte=0, spot=None)` | Call and put walls, gamma flip, gamma max pain, pin zone, regime, net GEX at spot |
| `strike_profile(symbol, top=15, max_dte=7, min_dte=0, spot=None)` | Call, put and net GEX and open interest for the strikes with the most gamma |
| `classify_option_trade(price, bid, ask, quote_age_s=0, dte=None)` | Whether a trade was closer to a buy or a sell, or `unknown` with the reason |
| `parse_option_symbol(ticker)` | Root, expiry, call or put and strike from `O:NVDA270319P00185000`, and whether it looks adjusted |

The last two need no API key. The first two also say what they were computed from: the time, the spot price and where it came from, the expiries, and how many contracts were used and dropped.

## LangChain

```bash
pip install "gex-mcp[langchain]"
```

```python
from gex_mcp.langchain import get_tools

tools = get_tools()          # reads POLYGON_API_KEY, or pass api_key=...
```

## What the numbers mean

The calculations come from [gexkit](https://github.com/gvdb-dev/gexkit), whose README explains them in full. The short version:

- **It rests on an assumption.** Dealers are taken to be long calls and short puts. Open interest does not say who holds what, so these are estimates. Every answer carries that caveat for the agent to pass on.
- **Adjusted contracts are left out.** After a special dividend or merger a contract may no longer deliver 100 plain shares. Contracts without greeks or open interest are left out too, and all of them are counted in the answer.
- **The chain is never cut short.** If a range has too many contracts, the tool says so and asks for fewer days, because half a chain gives levels that look right and are not.
- **Open interest is from the previous day's close**, and prices can be 15 minutes late, depending on your plan.

This is analysis, not trading advice, and it does not suggest trades.

## Settings

| Variable | Use |
| --- | --- |
| `POLYGON_API_KEY` | Your key. It is sent in a request header to the API and nowhere else |
| `POLYGON_BASE_URL` | Another address for the API. The default is `https://api.massive.com` |

## Development

```bash
pip install -e ".[test]"
pytest
```

The tests use a made-up option chain and a fake API, so they need no key or network. They run against both MCP SDK 1.x and 2.x.

This project is not affiliated with Polygon.io or Massive.

## Related

- [gexkit](https://github.com/gvdb-dev/gexkit): the same levels as plain Python functions
- [polygon-flatfiles](https://github.com/gvdb-dev/polygon-flatfiles): Polygon flat files to Parquet

More open source from gvdb: [gvdb.dev/open-source](https://gvdb.dev/open-source/).

## License

Apache 2.0. If you redistribute this or build on it, keep the [NOTICE](NOTICE) file with it.
