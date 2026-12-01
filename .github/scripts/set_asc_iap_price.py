#!/usr/bin/env python3
"""Set or update an App Store Connect IAP price schedule (base + temporary sale)."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from sync_asc_submission import AscError, asc_session, find_app, req


def find_iap(session, app_id: str, product_id: str) -> dict[str, Any]:
    iaps = req(
        session,
        "GET",
        f"/v1/apps/{app_id}/inAppPurchasesV2",
        params={"filter[productId]": product_id, "limit": 50},
    ).get("data", [])
    if not iaps:
        raise AscError(f"IAP {product_id!r} not found on app {app_id}")
    return iaps[0]


def find_usa_price_point(session, iap_id: str, target_price: float) -> dict[str, Any]:
    path = f"/v2/inAppPurchases/{iap_id}/pricePoints"
    params: dict[str, Any] | None = {"filter[territory]": "USA", "limit": 200}
    while path:
        payload = req(session, "GET", path, params=params)
        for pt in payload.get("data", []):
            raw = pt.get("attributes", {}).get("customerPrice")
            if raw is not None and abs(float(raw) - target_price) < 0.001:
                return pt
        next_url = (payload.get("links") or {}).get("next")
        if next_url:
            path = next_url.replace("https://api.appstoreconnect.apple.com", "")
            params = None
        else:
            path = ""
    raise AscError(f"No USA price point found for ${target_price:.2f}")


def print_manual_prices(session, iap_id: str, label: str) -> None:
    print(f"\n--- {label} ---")
    try:
        mp = req(
            session,
            "GET",
            f"/v1/inAppPurchasePriceSchedules/{iap_id}/manualPrices",
            params={"include": "inAppPurchasePricePoint,territory", "limit": 50},
        )
    except AscError as exc:
        print(f"[asc] manualPrices unavailable: {exc}")
        return
    pts = {
        inc["id"]: inc.get("attributes", {})
        for inc in mp.get("included", [])
        if inc.get("type") == "inAppPurchasePricePoints"
    }
    for p in mp.get("data", []):
        pa = p.get("attributes", {})
        rels = p.get("relationships", {})
        pp_id = (rels.get("inAppPurchasePricePoint", {}).get("data") or {}).get("id")
        terr_id = (rels.get("territory", {}).get("data") or {}).get("id")
        pp = pts.get(pp_id or "", {})
        print(
            f"[asc] manualPrice territory={terr_id} customerPrice={pp.get('customerPrice', '?')} "
            f"startDate={pa.get('startDate')} endDate={pa.get('endDate')}"
        )


def post_schedule(session, iap_id: str, entries: list[dict[str, Any]]) -> None:
    payload = {
        "data": {
            "type": "inAppPurchasePriceSchedules",
            "relationships": {
                "inAppPurchase": {"data": {"type": "inAppPurchases", "id": iap_id}},
                "baseTerritory": {"data": {"type": "territories", "id": "USA"}},
                "manualPrices": {
                    "data": [{"type": "inAppPurchasePrices", "id": e["tmp_id"]} for e in entries]
                },
            },
        },
        "included": [
            {
                "type": "inAppPurchasePrices",
                "id": e["tmp_id"],
                "attributes": {"startDate": e["start"], "endDate": e["end"]},
                "relationships": {
                    "inAppPurchasePricePoint": {
                        "data": {"type": "inAppPurchasePricePoints", "id": e["point_id"]}
                    }
                },
            }
            for e in entries
        ],
    }
    req(session, "POST", "/v1/inAppPurchasePriceSchedules", json=payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-id", default="com.revisitedlabs.stemstudio")
    parser.add_argument("--iap-product-id", default="com.revisitedlabs.stemstudio.pro")
    parser.add_argument("--base-price", type=float, default=4.99)
    parser.add_argument("--sale-price", type=float, default=0.99)
    parser.add_argument("--sale-end", default="2027-01-01")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    session = asc_session()
    app = find_app(session, args.bundle_id)
    app_id = app["id"]
    iap = find_iap(session, app_id, args.iap_product_id)
    iap_id = iap["id"]
    print(f"[asc] app={app['attributes'].get('name')} ({app_id}) iap={args.iap_product_id} ({iap_id})")

    base_pt = find_usa_price_point(session, iap_id, args.base_price)
    sale_pt = find_usa_price_point(session, iap_id, args.sale_price)
    print(
        f"[asc] USA price points: base=${args.base_price:.2f} ({base_pt['id']}), "
        f"sale=${args.sale_price:.2f} ({sale_pt['id']})"
    )

    print_manual_prices(session, iap_id, "BEFORE")
    if args.dry_run:
        print("\n[asc] DRY RUN complete (no changes made).")
        return 0

    # Immediate sale (null -> sale_end) then revert to base (sale_end -> null)
    primary_entries = [
        {"tmp_id": "${sale}", "point_id": sale_pt["id"], "start": None, "end": args.sale_end},
        {"tmp_id": "${base}", "point_id": base_pt["id"], "start": args.sale_end, "end": None},
    ]
    try:
        post_schedule(session, iap_id, primary_entries)
        print(f"[asc] applied immediate sale ${args.sale_price:.2f} until {args.sale_end}, then ${args.base_price:.2f}")
    except AscError as exc:
        print(f"[asc] primary schedule rejected ({exc}); trying base(null..null) + dated sale...")
        fallback_entries = [
            {"tmp_id": "${base}", "point_id": base_pt["id"], "start": None, "end": None},
            {"tmp_id": "${sale}", "point_id": sale_pt["id"], "start": "2026-12-02", "end": args.sale_end},
        ]
        post_schedule(session, iap_id, fallback_entries)
        print(f"[asc] applied fallback base=${args.base_price:.2f} + sale=${args.sale_price:.2f} (2026-12-02..{args.sale_end})")

    print_manual_prices(session, iap_id, "AFTER")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AscError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
