import argparse
import statistics
import time

from market_data.service import MarketDataService


parser = argparse.ArgumentParser(description="Measure live feed-to-local terminal latency")
parser.add_argument("--seconds", type=float, default=10.0)
args = parser.parse_args()
service = MarketDataService("live", ":memory:")
rows = []
last_book = 0
service.start()
try:
    end = time.monotonic() + args.seconds
    while time.monotonic() < end:
        snapshot = service.snapshot()
        book_timestamp = max(snapshot.up_book.timestamp_ms, snapshot.down_book.timestamp_ms)
        if book_timestamp != last_book and snapshot.book_latency_ms is not None:
            rows.append((snapshot.book_latency_ms, snapshot.calculation_latency_ms))
            last_book = book_timestamp
        time.sleep(0.005)
finally:
    service.stop()

for index, name in ((0, "CLOB feed"), (1, "calculation")):
    values = sorted(row[index] for row in rows)
    if values:
        p95 = values[min(len(values) - 1, round(0.95 * (len(values) - 1)))]
        print(f"{name}: median {statistics.median(values):g}ms, p95 {p95:g}ms, n={len(values)}")
