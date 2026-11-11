# Architecture

```text
Polymarket CLOB WS ─┐
RTDS / PolyBolt ────┼─> normalized feed callbacks ─> thread-safe C++ state
Website chart ─────┤
Gamma metadata ─────┘            │                         │
                                 ├─> async SQLite recorder │
                                 └─> event-driven analytics┴─> immutable snapshot
                                                               │
                                                   16 ms Qt render timer
                                                               │
                                      inspector / paper / explicit live order
```

## Boundaries

- `market_data`: active-market discovery, exact rule metadata, CLOB depth/trades, BTC reference streams, freshness, receive timestamps, reconnects, and immutable terminal snapshots.
- `engine`: all core statistics, GBM probability, Monte Carlo, probability Greeks, order-book state, fee/EV/Kelly calculations, and depth-aware budget scenarios in C++20.
- `storage`: SQLite WAL recording, market labels, predictions, books, paper/live journals, replay rows, and optional Parquet export.
- `ml`: versioned LightGBM residual-logit model, market-grouped chronological split, isotonic calibration, and evaluation metrics.
- `trading`: paper broker, authenticated balance service, optional official signed client, explicit confirmation, order cap, and cancel-all.
- `gui`: docked views, charts, calculation inspector, order book/tape, trading/account view, performance, and historical replay. It contains no probability or EV formula implementation.

## Latency

Websocket handlers mutate the C++ book or append a price and immediately wake analytics. Database writes are queued. The heavier deterministic Monte Carlo result refreshes once per second while analytical probability and depth update on events. The GUI checks for a new immutable snapshot every 16 ms and exposes source-to-receive, local calculation, and render age.

No application can guarantee zero latency. The displayed numbers allow exchange/network delay to be distinguished from local calculation/render delay. Source and local clocks can also differ, so a small negative raw source-to-receive value indicates clock skew rather than time travel.

## Settlement integrity

Default US mode uses US event discovery, `assetPriceTerms.priceToBeat`, the CF Benchmarks BRTI asset-price API and authenticated US order-book streams. US account reads use the official `polymarket-us` SDK and its Ed25519 authentication. US buying power is kept separate from current cash. Private websocket events update account state directly; REST seeds and periodically reconciles it, with coalescing and rate-limit backoff. Temporary errors preserve confirmed values and their timestamps. The international adapters below are enabled only by explicitly selecting `POLYMARKET_VENUE=international`.

Manual targets are stored per market ID in SQLite and survive reconnects and restarts. Automatic updates cannot overwrite a manual target; reset returns to that exact market's published opening value. Chart headers expose manual/automatic state across price, analytics, probability and buy-price views.

Every active market is parsed from current Gamma metadata with strict 5/15-minute boundaries. The supported BTC series is recognized only when its metadata names Chainlink and enables the configured TWAP window. The chart uses `crypto_prices_twap_sixty` from Polymarket's public RTDS and optional `price.crypto.twap` from PolyBolt. It does not switch to spot or Coinbase when the reference is missing.

The published opening threshold comes from Polymarket's `/api/crypto/crypto-price` (`openPrice`). Full-market backfill comes from `/api/crypto/price-history`, using the selected market's start/end timestamps, variant and TWAP configuration. History is merged by source timestamp without overwriting newer streamed observations. An opening stream observation is accepted only at the exact market-start timestamp. The GBM final-price approximation remains explicitly labeled.

## Current limitations

- US live quick orders use the official US SDK with manual arming, cash-notional IOC buys, position checks, and the close-position endpoint. Custom US orders provide previews. International signing never accepts US contracts or US account credentials.

- No credentials are bundled; authenticated balance, exact PolyBolt observations, and live signing must be verified with the user's account.
- Public RTDS is a legacy feed and the first-party website chart endpoints are not a versioned public API. The optional authenticated PolyBolt adapter provides the migration path; missing or stale reference data stays visible.
- The public CLOB websocket is the fastest supported public path, but colocated or privileged feeds are outside this desktop app.
- Live order/fill reconciliation currently relies on submission responses and account refresh; the authenticated user websocket is not yet shown as a dedicated blotter.
- The baseline probability models a final value with GBM and does not yet integrate already observed samples from a partially completed settlement TWAP.
- ML remains unavailable until locally recorded settled data is sufficient and a model artifact is trained.
- SQLite/desktop rendering are appropriate for this terminal, not tick-plant scale.
