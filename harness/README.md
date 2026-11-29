# harness/

Everything here is test tooling, kept apart from the application code in `app/`.

| File | What it does |
|---|---|
| `payment_mock/` | Mock payment provider: 15% decline, 5% timeout with a hidden outcome, idempotent by key, void/refund, `/ledger` |
| `datagen.py` | Builds the flash-sale dataset (5 warehouses, 200 stores, 50 SKUs, ~1,200 sellable units) and seeds it |
| `load.py` | 5,000 concurrent checkouts through nginx, optional `kill -9` of a replica, then replays 500 keys |
| `check.py` | Invariant checker: recomputes stock and money from raw rows and the provider ledger |
| `alloc_bench.py` | Split-shipment rate of greedy vs branch-and-bound on 1,000 generated orders |
| `hot_sku_bench.py` | Hold throughput on one hot SKU with 1, 4, 8 and 16 counter shards (own database) |
| `make_demo_shop.py` | Regenerates `app/demo_data.json`: the shop's 5 warehouses, 200 stores, 50 named products, 10 cities |

Typical run (stack already up with `docker compose up -d --build`):

```powershell
python harness/datagen.py
python harness/load.py --n 5000 --concurrency 200 --kill app1 --kill-after 3
python harness/check.py
# wait 6 minutes (reservation TTL 5 min + saga lease), then:
python harness/check.py --settled
python harness/alloc_bench.py
docker compose start app1
docker compose run --rm harness python harness/hot_sku_bench.py
```
