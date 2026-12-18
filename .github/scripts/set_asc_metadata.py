#!/usr/bin/env python3
"""Apply App Store name/subtitle and version keywords/promotional text via ASC API."""

from __future__ import annotations

import argparse
import sys

from sync_asc_submission import AscError, asc_session, find_app, req


def find_locale(data: list[dict], locale: str, label: str) -> dict:
    for item in data:
        if item.get("attributes", {}).get("locale") == locale:
            return item
    raise AscError(f"No {label} localization found for locale {locale!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-id", default="com.revisitedlabs.stemstudio")
    parser.add_argument("--version-name", default="2.0.5")
    parser.add_argument("--locale", default="en-US")
    parser.add_argument("--name", default="")
    parser.add_argument("--subtitle", default="")
    parser.add_argument("--keywords", default="")
    parser.add_argument("--promotional-text", default="")
    parser.add_argument("--whats-new", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.name and len(args.name) > 30:
        raise SystemExit(f"name is {len(args.name)} characters; limit is 30")
    if args.subtitle and len(args.subtitle) > 30:
        raise SystemExit(f"subtitle is {len(args.subtitle)} characters; limit is 30")
    if args.keywords and len(args.keywords) > 100:
        raise SystemExit(f"keywords is {len(args.keywords)} characters; limit is 100")
    if args.promotional_text and len(args.promotional_text) > 170:
        raise SystemExit(
            f"promotional text is {len(args.promotional_text)} characters; limit is 170"
        )

    session = asc_session()
    app = find_app(session, args.bundle_id)
    app_id = app["id"]
    print(f"[asc] app={app['attributes'].get('name')} ({app_id})")

    versions = req(
        session,
        "GET",
        f"/v1/apps/{app_id}/appStoreVersions",
        params={"filter[platform]": "IOS", "limit": 50},
    ).get("data", [])
    version = next(
        (
            v
            for v in versions
            if v.get("attributes", {}).get("versionString") == args.version_name
        ),
        None,
    )
    if not version:
        raise AscError(f"iOS version {args.version_name!r} not found")
    version_state = version.get("attributes", {}).get("appStoreState")
    print(
        f"[asc] version {args.version_name} state="
        f"{version_state} id={version['id']}"
    )

    app_infos = req(session, "GET", f"/v1/apps/{app_id}/appInfos").get("data", [])
    if not app_infos:
        raise AscError("No appInfos found")
    for info in app_infos:
        attrs = info.get("attributes", {})
        print(
            f"[asc] appInfo {info['id']} state={attrs.get('state')} "
            f"appStoreState={attrs.get('appStoreState')}"
        )

    def info_state(info: dict) -> str | None:
        attrs = info.get("attributes", {})
        return attrs.get("state") or attrs.get("appStoreState")

    # Two app infos exist while a release is pending: one for the live app and
    # one that takes effect with the next version. Prefer the record whose state
    # matches the target version, then any non-live record.
    app_info = next(
        (info for info in app_infos if info_state(info) == version_state), None
    )
    if app_info is None:
        app_info = next(
            (info for info in app_infos if info_state(info) != "READY_FOR_DISTRIBUTION"),
            app_infos[0],
        )
    print(f"[asc] selected appInfo {app_info['id']} state={info_state(app_info)}")

    info_locs = req(
        session, "GET", f"/v1/appInfos/{app_info['id']}/appInfoLocalizations"
    ).get("data", [])
    info_loc = find_locale(info_locs, args.locale, "app info")
    info_attrs = info_loc.get("attributes", {})
    print(
        f"[asc] current appInfo/{args.locale}: "
        f"name={info_attrs.get('name')!r} subtitle={info_attrs.get('subtitle')!r}"
    )

    version_locs = req(
        session,
        "GET",
        f"/v1/appStoreVersions/{version['id']}/appStoreVersionLocalizations",
    ).get("data", [])
    version_loc = find_locale(version_locs, args.locale, "version")
    version_attrs = version_loc.get("attributes", {})
    print(
        f"[asc] current version/{args.locale}: "
        f"keywords={version_attrs.get('keywords')!r} "
        f"promotionalText={version_attrs.get('promotionalText')!r}"
    )

    info_payload: dict = {}
    if args.name:
        info_payload["name"] = args.name
    if args.subtitle:
        info_payload["subtitle"] = args.subtitle

    version_payload: dict = {}
    if args.keywords:
        version_payload["keywords"] = args.keywords
    if args.promotional_text:
        version_payload["promotionalText"] = args.promotional_text
    if args.whats_new:
        version_payload["whatsNew"] = args.whats_new

    if args.dry_run:
        print(f"[asc] DRY RUN appInfo attributes: {info_payload}")
        print(f"[asc] DRY RUN version attributes: {version_payload}")
        return 0

    if info_payload:
        req(
            session,
            "PATCH",
            f"/v1/appInfoLocalizations/{info_loc['id']}",
            json={
                "data": {
                    "type": "appInfoLocalizations",
                    "id": info_loc["id"],
                    "attributes": info_payload,
                }
            },
        )
        print(f"[asc] updated appInfo/{args.locale}: {', '.join(info_payload)}")

    if version_payload:
        req(
            session,
            "PATCH",
            f"/v1/appStoreVersionLocalizations/{version_loc['id']}",
            json={
                "data": {
                    "type": "appStoreVersionLocalizations",
                    "id": version_loc["id"],
                    "attributes": version_payload,
                }
            },
        )
        print(f"[asc] updated version/{args.locale}: {', '.join(version_payload)}")

    # Read back and print the applied values.
    info_after = req(
        session, "GET", f"/v1/appInfos/{app_info['id']}/appInfoLocalizations"
    ).get("data", [])
    loc_after = find_locale(info_after, args.locale, "app info").get("attributes", {})
    ver_after = req(
        session,
        "GET",
        f"/v1/appStoreVersions/{version['id']}/appStoreVersionLocalizations",
    ).get("data", [])
    vloc_after = find_locale(ver_after, args.locale, "version").get("attributes", {})
    print(
        f"[asc] applied appName={loc_after.get('name')!r} "
        f"subtitle={loc_after.get('subtitle')!r}"
    )
    print(
        f"[asc] applied keywords={vloc_after.get('keywords')!r} "
        f"promotionalText={vloc_after.get('promotionalText')!r}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AscError as exc:
        print(f"[asc] ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
