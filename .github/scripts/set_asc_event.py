#!/usr/bin/env python3
"""Create an App Store in-app event and its localization via the ASC API."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from sync_asc_submission import AscError, asc_session, find_app, req


def all_territory_ids(session) -> list[str]:
    data = req(session, "GET", "/v1/territories", params={"limit": 200}).get("data", [])
    ids = [item["id"] for item in data if item.get("id")]
    if not ids:
        raise AscError("No territories returned by /v1/territories")
    return ids


def list_events(session, app_id: str) -> list[dict]:
    return req(
        session, "GET", f"/v1/apps/{app_id}/appEvents", params={"limit": 50}
    ).get("data", [])


def find_event(session, app_id: str, reference_name: str) -> dict | None:
    for event in list_events(session, app_id):
        attrs = event.get("attributes", {})
        if attrs.get("referenceName") == reference_name:
            return event
    return None


def print_event_details(session, event: dict) -> None:
    event_id = event["id"]
    attrs = event.get("attributes", {})
    print(
        f"[asc] event {event_id} referenceName={attrs.get('referenceName')!r} "
        f"state={attrs.get('eventState')} badge={attrs.get('badge')}"
    )
    try:
        locs = req(
            session, "GET", f"/v1/appEvents/{event_id}/localizations"
        ).get("data", [])
    except AscError as exc:
        print(f"[asc] event localizations unavailable: {exc}")
        return
    for loc in locs:
        la = loc.get("attributes", {})
        print(
            f"[asc]   localization {loc['id']} locale={la.get('locale')} "
            f"name={la.get('name')!r}"
        )
        try:
            shots = req(
                session,
                "GET",
                f"/v1/appEventLocalizations/{loc['id']}/appEventScreenshots",
            ).get("data", [])
        except AscError as exc:
            print(f"[asc]   screenshots unavailable: {exc}")
            continue
        if not shots:
            print("[asc]   screenshots: NONE")
        for shot in shots:
            sa = shot.get("attributes", {})
            delivery = (sa.get("assetDeliveryState") or {}).get("state")
            print(
                f"[asc]   screenshot {shot['id']} "
                f"type={sa.get('appEventAssetType')} state={delivery}"
            )


def find_localization(session, event_id: str, locale: str) -> dict | None:
    locs = req(session, "GET", f"/v1/appEvents/{event_id}/localizations").get(
        "data", []
    )
    for loc in locs:
        if loc.get("attributes", {}).get("locale") == locale:
            return loc
    return None


def existing_screenshots(session, localization_id: str) -> list[dict]:
    return req(
        session,
        "GET",
        f"/v1/appEventLocalizations/{localization_id}/appEventScreenshots",
    ).get("data", [])


def upload_screenshot(
    session, localization_id: str, path: Path, asset_type: str
) -> str:
    data = path.read_bytes()
    payload = {
        "data": {
            "type": "appEventScreenshots",
            "attributes": {
                "fileName": path.name,
                "fileSize": len(data),
                "appEventAssetType": asset_type,
            },
            "relationships": {
                "appEventLocalization": {
                    "data": {
                        "type": "appEventLocalizations",
                        "id": localization_id,
                    }
                }
            },
        }
    }
    shot = req(session, "POST", "/v1/appEventScreenshots", json=payload)["data"]
    shot_id = shot["id"]
    ops = shot.get("attributes", {}).get("uploadOperations", [])
    if not ops:
        raise AscError(f"No uploadOperations returned for {path.name}")
    print(f"[asc] uploading {asset_type} {path.name} ({len(data)} bytes, {len(ops)} part(s))")
    for op in ops:
        headers = {h["name"]: h["value"] for h in op.get("requestHeaders", [])}
        offset = int(op.get("offset", 0))
        length = int(op.get("length", len(data)))
        chunk = data[offset : offset + length]
        response = requests.put(
            op["url"], data=chunk, headers=headers, timeout=180
        )
        if response.status_code >= 400:
            raise AscError(
                f"Upload part failed for {path.name}: "
                f"HTTP {response.status_code} {response.text[:500]}"
            )
    req(
        session,
        "PATCH",
        f"/v1/appEventScreenshots/{shot_id}",
        json={
            "data": {
                "type": "appEventScreenshots",
                "id": shot_id,
                "attributes": {"uploaded": True},
            }
        },
    )
    for _ in range(60):
        state = (
            req(session, "GET", f"/v1/appEventScreenshots/{shot_id}")
            .get("data", {})
            .get("attributes", {})
            .get("assetDeliveryState", {})
            .get("state")
        )
        if state in {"COMPLETE", "FAILED"}:
            print(f"[asc] {asset_type} state={state} id={shot_id}")
            return state
        time.sleep(2)
    print(f"[asc] {asset_type} still processing id={shot_id}")
    return "PROCESSING"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-id", default="com.revisitedlabs.stemstudio")
    parser.add_argument("--reference-name", default="Holiday Lifetime Deal 2026")
    parser.add_argument("--event-name", default="Holiday Lifetime Deal: $0.99")
    parser.add_argument(
        "--short-description", default="Lifetime Pro for $0.99 — 90% off"
    )
    parser.add_argument(
        "--long-description",
        default=(
            "Unlock 6-stem separation, lossless export, and batch queue. "
            "One payment, yours forever."
        ),
    )
    parser.add_argument("--locale", default="en-US")
    parser.add_argument("--badge", default="SPECIAL_EVENT")
    parser.add_argument("--priority", default="HIGH")
    parser.add_argument("--purpose", default="ATTRACT_NEW_USERS")
    parser.add_argument("--purchase-requirement", default="IN_APP_PURCHASE")
    parser.add_argument("--deep-link", default="")
    parser.add_argument("--publish-start", default="")
    parser.add_argument("--event-start", default="")
    parser.add_argument("--event-end", default="2027-01-02T07:59:00Z")
    parser.add_argument("--card-path", default="")
    parser.add_argument("--details-path", default="")
    parser.add_argument("--update-schedule", action="store_true")
    parser.add_argument(
        "--delete",
        action="store_true",
        help="delete the event matching --reference-name instead of creating it",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if len(args.event_name) > 30:
        raise SystemExit(f"event name is {len(args.event_name)} characters; limit is 30")
    if len(args.short_description) > 50:
        raise SystemExit(
            f"short description is {len(args.short_description)} characters; limit is 50"
        )
    if len(args.long_description) > 120:
        raise SystemExit(
            f"long description is {len(args.long_description)} characters; limit is 120"
        )

    now = datetime.now(timezone.utc)
    publish_start = args.publish_start or (now + timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    event_start = args.event_start or publish_start

    session = asc_session()
    app = find_app(session, args.bundle_id)
    app_id = app["id"]
    print(f"[asc] app={app['attributes'].get('name')} ({app_id})")

    events = list_events(session, app_id)
    print(f"[asc] existing events={len(events)}")
    for event in events:
        attrs = event.get("attributes", {})
        print(
            f"[asc]   {event['id']} referenceName={attrs.get('referenceName')!r} "
            f"state={attrs.get('eventState')}"
        )

    existing = find_event(session, app_id, args.reference_name)
    if args.delete:
        if not existing:
            print(f"[asc] no event named {args.reference_name!r} to delete")
            return 0
        event_id = existing["id"]
        state = existing.get("attributes", {}).get("eventState")
        if args.dry_run:
            print(f"[asc] DRY RUN: would delete appEvent {event_id} (state={state})")
            return 0
        req(session, "DELETE", f"/v1/appEvents/{event_id}")
        print(f"[asc] deleted appEvent {event_id} (was {state})")
        return 0
    event = existing
    if existing:
        print("[asc] target event already exists")
        print_event_details(session, existing)
        patch_attrs: dict = {}
        if args.update_schedule:
            territories = all_territory_ids(session)
            patch_attrs["territorySchedules"] = [
                {
                    "territories": territories,
                    "publishStart": publish_start,
                    "eventStart": event_start,
                    "eventEnd": args.event_end,
                }
            ]
            print(
                f"[asc] updating schedule publishStart={publish_start} "
                f"eventStart={event_start} eventEnd={args.event_end}"
            )
        if args.deep_link:
            patch_attrs["deepLink"] = args.deep_link
            print(f"[asc] updating deepLink={args.deep_link}")
        if args.dry_run:
            print(f"[asc] DRY RUN event patch: {sorted(patch_attrs)}")
        elif patch_attrs:
            req(
                session,
                "PATCH",
                f"/v1/appEvents/{existing['id']}",
                json={
                    "data": {
                        "type": "appEvents",
                        "id": existing["id"],
                        "attributes": patch_attrs,
                    }
                },
            )
            print("[asc] event updated")
    else:
        territories = all_territory_ids(session)
        print(f"[asc] territories={len(territories)}")

        attributes = {
            "referenceName": args.reference_name,
            "badge": args.badge,
            "primaryLocale": args.locale,
            "priority": args.priority,
            "purchaseRequirement": args.purchase_requirement,
            "purpose": args.purpose,
            "territorySchedules": [
                {
                    "territories": territories,
                    "publishStart": publish_start,
                    "eventStart": event_start,
                    "eventEnd": args.event_end,
                }
            ],
        }
        if args.deep_link:
            attributes["deepLink"] = args.deep_link
        print(
            f"[asc] schedule publishStart={publish_start} "
            f"eventStart={event_start} eventEnd={args.event_end}"
        )
        print(
            f"[asc] event metadata name={args.event_name!r} "
            f"short={args.short_description!r} long={args.long_description!r}"
        )

        if args.dry_run:
            print("[asc] DRY RUN: event and localization not created")
            return 0

        event_payload = {
            "data": {
                "type": "appEvents",
                "attributes": attributes,
                "relationships": {
                    "app": {"data": {"type": "apps", "id": app_id}},
                },
            }
        }
        event = req(session, "POST", "/v1/appEvents", json=event_payload)["data"]
        event_id = event["id"]
        print(
            f"[asc] created appEvent {event_id} "
            f"state={event.get('attributes', {}).get('eventState')}"
        )

        loc_payload = {
            "data": {
                "type": "appEventLocalizations",
                "attributes": {
                    "locale": args.locale,
                    "name": args.event_name,
                    "shortDescription": args.short_description,
                    "longDescription": args.long_description,
                },
                "relationships": {
                    "appEvent": {"data": {"type": "appEvents", "id": event_id}},
                },
            }
        }
        localization = req(
            session, "POST", "/v1/appEventLocalizations", json=loc_payload
        )["data"]
        print(
            f"[asc] created localization {localization['id']} "
            f"locale={localization.get('attributes', {}).get('locale')}"
        )

    if not event:
        raise AscError("Event creation did not return an event")

    event_id = event["id"]
    localization = find_localization(session, event_id, args.locale)
    if not localization:
        raise AscError(f"No localization for {args.locale!r} on event {event_id}")
    localization_id = localization["id"]

    media: list[tuple[Path, str]] = []
    if args.card_path:
        media.append((Path(args.card_path), "EVENT_CARD"))
    if args.details_path:
        media.append((Path(args.details_path), "EVENT_DETAILS_PAGE"))
    if not media:
        print("[asc] no media paths supplied; event metadata only")
        return 0
    if args.dry_run:
        for path, asset_type in media:
            print(f"[asc] DRY RUN: would upload {asset_type} {path} ({path.stat().st_size} bytes)")
        return 0

    shots = existing_screenshots(session, localization_id)
    existing_types = {
        shot.get("attributes", {}).get("appEventAssetType") for shot in shots
    }
    for path, asset_type in media:
        if asset_type in existing_types:
            print(f"[asc] {asset_type} already present; skipping")
            continue
        if not path.is_file():
            raise AscError(f"Media file not found: {path}")
        state = upload_screenshot(session, localization_id, path, asset_type)
        if state == "FAILED":
            raise AscError(f"{asset_type} upload failed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AscError as exc:
        print(f"[asc] ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
