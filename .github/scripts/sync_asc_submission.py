#!/usr/bin/env python3
"""Inspect and reconcile App Store Connect iOS review submissions (app version + IAP).

Follows ASC API v1/v2 constraints:
- Never passes include=inAppPurchaseV2 on /v1/reviewSubmissionItems (HTTP 400).
- Uses GET /v1/reviewSubmissions/{id}?include=items instead.
- Cancels conflicting/stuck review submissions cleanly before bundling the target
  appStoreVersion and inAppPurchaseV2 into a single reviewSubmission.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import jwt
import requests

ASC_BASE = "https://api.appstoreconnect.apple.com"
EDITABLE_VERSION_STATES = {
    "PREPARE_FOR_SUBMISSION",
    "DEVELOPER_REJECTED",
    "REJECTED",
    "METADATA_REJECTED",
    "INVALID_BINARY",
}
DEFAULT_UPDATE_NOTES = (
    "New optional Stem Studio Pro lifetime add-on with on-device 6-stem separation "
    "(guitar & piano) and multi-track batch queue. Existing v1 paid owners "
    "automatically unlock Pro for free."
)


class AscError(RuntimeError):
    """Raised on App Store Connect API or state validation failures."""


def asc_session() -> requests.Session:
    """Create an authenticated App Store Connect API session from env credentials."""
    key_id = os.environ.get("ASC_KEY_ID", "").strip()
    issuer_id = os.environ.get("ASC_ISSUER_ID", "").strip()
    key_path = os.environ.get("ASC_KEY_PATH", "").strip()
    if not key_id or not issuer_id or not key_path:
        raise AscError("ASC_KEY_ID, ASC_ISSUER_ID, and ASC_KEY_PATH are required")

    private_key = Path(key_path).read_text(encoding="utf-8")
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": issuer_id,
            "iat": now - 30,
            "exp": now + 1200,
            "aud": "appstoreconnect-v1",
        },
        private_key,
        algorithm="ES256",
        headers={"kid": key_id},
    )
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"
    session.headers["Accept"] = "application/json"
    return session


def req(session: requests.Session, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    """Perform an ASC request with 5xx retries and descriptive 4xx errors."""
    last: requests.Response | None = None
    for attempt in range(5):
        last = session.request(method, ASC_BASE + path, timeout=120, **kwargs)
        if last.status_code < 500:
            break
        if attempt < 4:
            time.sleep(3 * (attempt + 1))
    assert last is not None
    if last.status_code >= 400:
        raise AscError(f"{method} {path} -> HTTP {last.status_code}: {last.text[:1500]}")
    if not last.content:
        return {}
    return last.json()


def find_app(session: requests.Session, bundle_id: str) -> dict[str, Any]:
    apps = req(session, "GET", "/v1/apps", params={"filter[bundleId]": bundle_id}).get("data", [])
    if not apps:
        raise AscError(f"No App Store Connect app found for bundleId={bundle_id}")
    return apps[0]


def inspect_app_pricing(session: requests.Session, app_id: str) -> None:
    """Log manual base app pricing diagnostic (non-fatal)."""
    print("\n--- [1/4] BASE APP PRICING ---")
    schedule_id = app_id
    payload: dict[str, Any] | None = None
    try:
        payload = req(
            session,
            "GET",
            f"/v1/appPriceSchedules/{schedule_id}/manualPrices",
            params={"include": "appPricePoint,territory", "limit": 50},
        )
    except AscError as first_err:
        if "HTTP 404" in str(first_err):
            try:
                sched = req(session, "GET", f"/v1/apps/{app_id}/appPriceSchedule").get("data", {})
                if sched.get("id"):
                    schedule_id = sched["id"]
                    payload = req(
                        session,
                        "GET",
                        f"/v1/appPriceSchedules/{schedule_id}/manualPrices",
                        params={"include": "appPricePoint,territory", "limit": 50},
                    )
            except AscError as second_err:
                print(f"[asc] base pricing unavailable: {second_err}")
                return
        else:
            print(f"[asc] base pricing unavailable: {first_err}")
            return

    if not payload:
        print("[asc] no base app price payload returned")
        return

    price_points: dict[str, dict[str, Any]] = {}
    territories: dict[str, dict[str, Any]] = {}
    for inc in payload.get("included", []):
        if inc.get("type") == "appPricePoints":
            price_points[inc["id"]] = inc.get("attributes", {})
        elif inc.get("type") == "territories":
            territories[inc["id"]] = inc.get("attributes", {})

    entries = payload.get("data", [])
    if not entries:
        print("[asc] manualPrices: none configured")
        return

    for entry in entries:
        attrs = entry.get("attributes", {})
        rels = entry.get("relationships", {})
        pp_id = (rels.get("appPricePoint", {}).get("data") or {}).get("id")
        terr_id = (rels.get("territory", {}).get("data") or {}).get("id")
        pp_attrs = price_points.get(pp_id or "", {})
        terr_attrs = territories.get(terr_id or "", {})
        print(
            f"[asc] manualPrice id={entry['id']} territory={terr_id} "
            f"({terr_attrs.get('currency', '?')}) customerPrice={pp_attrs.get('customerPrice', '?')} "
            f"startDate={attrs.get('startDate')} endDate={attrs.get('endDate')}"
        )


def list_versions(session: requests.Session, app_id: str) -> list[dict[str, Any]]:
    return req(
        session,
        "GET",
        f"/v1/apps/{app_id}/appStoreVersions",
        params={"filter[platform]": "IOS", "limit": 50},
    ).get("data", [])


def inspect_versions_and_builds(
    session: requests.Session, app_id: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    print("\n--- [2/4] VERSIONS & BUILDS ---")
    versions = list_versions(session, app_id)
    for v in versions:
        attrs = v.get("attributes", {})
        attached_str = "none"
        try:
            v_detail = req(
                session,
                "GET",
                f"/v1/appStoreVersions/{v['id']}",
                params={"include": "build", "fields[builds]": "version,processingState"},
            )
            b_rel = (
                v_detail.get("data", {})
                .get("relationships", {})
                .get("build", {})
                .get("data")
            )
            if b_rel:
                b_inc = next(
                    (i for i in v_detail.get("included", []) if i.get("id") == b_rel["id"]),
                    None,
                )
                if b_inc:
                    ba = b_inc.get("attributes", {})
                    attached_str = f"b{ba.get('version')} ({ba.get('processingState')}, {b_rel['id']})"
                else:
                    attached_str = b_rel["id"]
        except AscError as exc:
            attached_str = f"err: {exc}"

        print(
            f"[asc] version {attrs.get('versionString')} | state={attrs.get('appStoreState')} "
            f"| releaseType={attrs.get('releaseType')} | id={v['id']} | build={attached_str}"
        )

    builds_payload = req(
        session,
        "GET",
        "/v1/builds",
        params={
            "filter[app]": app_id,
            "limit": 20,
            "sort": "-uploadedDate",
            "include": "preReleaseVersion",
        },
    )
    pre_by_id = {
        inc["id"]: inc.get("attributes", {})
        for inc in builds_payload.get("included", [])
        if inc.get("type") == "preReleaseVersions"
    }
    builds = builds_payload.get("data", [])
    for b in builds:
        ba = b.get("attributes", {})
        pre_rel = (b.get("relationships", {}).get("preReleaseVersion", {}).get("data") or {}).get("id")
        mkt = pre_by_id.get(pre_rel or "", {}).get("version", "?")
        print(
            f"[asc] build b{ba.get('version')} (v{mkt}) | state={ba.get('processingState')} "
            f"| enc={ba.get('usesNonExemptEncryption')} | id={b['id']}"
        )
    return versions, builds


def inspect_iap(
    session: requests.Session, app_id: str, iap_product_id: str
) -> tuple[dict[str, Any] | None, list[str]]:
    """Inspect all IAPs and detailed metadata for target IAP; return (iap, missing_items)."""
    print("\n--- [3/4] IN-APP PURCHASES ---")
    iaps = req(session, "GET", f"/v1/apps/{app_id}/inAppPurchasesV2", params={"limit": 50}).get("data", [])
    if not iaps:
        print("[asc] no inAppPurchasesV2 found on app")
    for item in iaps:
        ia = item.get("attributes", {})
        print(
            f"[asc] IAP productId={ia.get('productId')} name={ia.get('name')!r} "
            f"type={ia.get('inAppPurchaseType')} state={ia.get('state')} "
            f"resourceType={item.get('type')} id={item['id']} "
            f"reviewNote={'set' if ia.get('reviewNote') else 'empty'}"
        )

    if not iap_product_id:
        return None, []

    target = next(
        (i for i in iaps if i.get("attributes", {}).get("productId") == iap_product_id),
        None,
    )
    if not target:
        print(f"[asc] target IAP {iap_product_id!r} NOT FOUND")
        return None, ["IAP_NOT_FOUND"]

    iap_id = target["id"]
    missing: list[str] = []

    # 1. Localizations
    try:
        locs = req(session, "GET", f"/v2/inAppPurchases/{iap_id}/inAppPurchaseLocalizations").get("data", [])
        if not locs:
            missing.append("localizations")
            print("[asc]   localizations: NONE")
        for loc in locs:
            la = loc.get("attributes", {})
            print(
                f"[asc]   localization {la.get('locale')}: name={la.get('name')!r} "
                f"desc={la.get('description')!r} state={la.get('state')}"
            )
    except AscError as exc:
        missing.append("localizations")
        print(f"[asc]   localizations check failed: {exc}")

    # 2. Price Schedule
    try:
        sched = req(session, "GET", f"/v2/inAppPurchases/{iap_id}/iapPriceSchedule").get("data")
        if not sched:
            missing.append("iapPriceSchedule")
            print("[asc]   iapPriceSchedule: MISSING")
        else:
            sched_id = sched.get("id", iap_id)
            print(f"[asc]   iapPriceSchedule: OK (id={sched_id})")
            try:
                mp = req(
                    session,
                    "GET",
                    f"/v1/inAppPurchasePriceSchedules/{sched_id}/manualPrices",
                    params={"include": "inAppPurchasePricePoint,territory", "limit": 20},
                )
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
                        f"[asc]     manualPrice territory={terr_id} customerPrice={pp.get('customerPrice', '?')} "
                        f"startDate={pa.get('startDate')} endDate={pa.get('endDate')}"
                    )
            except AscError as price_err:
                print(f"[asc]     manualPrices detail unavailable: {price_err}")
    except AscError as exc:
        missing.append("iapPriceSchedule")
        print(f"[asc]   iapPriceSchedule: MISSING ({exc})")

    # 3. Availability
    try:
        avail = req(session, "GET", f"/v2/inAppPurchases/{iap_id}/inAppPurchaseAvailability").get("data")
        if not avail:
            missing.append("inAppPurchaseAvailability")
            print("[asc]   availability: MISSING")
        else:
            aa = avail.get("attributes", {})
            print(
                f"[asc]   availability: OK (availableInNewTerritories={aa.get('availableInNewTerritories')})"
            )
    except AscError as exc:
        missing.append("inAppPurchaseAvailability")
        print(f"[asc]   availability: MISSING ({exc})")

    # 4. Review Screenshot
    try:
        shot = req(session, "GET", f"/v2/inAppPurchases/{iap_id}/appStoreReviewScreenshot").get("data")
        if not shot:
            missing.append("appStoreReviewScreenshot")
            print("[asc]   reviewScreenshot: MISSING")
        else:
            sa = shot.get("attributes", {})
            ds = sa.get("assetDeliveryState") or {}
            print(
                f"[asc]   reviewScreenshot: file={sa.get('fileName')!r} "
                f"deliveryState={ds.get('state')} errors={ds.get('errors')}"
            )
            if ds.get("state") in {"FAILED", "AWAITING_UPLOAD"}:
                missing.append(f"appStoreReviewScreenshot:{ds.get('state')}")
    except AscError as exc:
        missing.append("appStoreReviewScreenshot")
        print(f"[asc]   reviewScreenshot: MISSING ({exc})")

    return target, missing


def list_all_review_submissions(session: requests.Session, app_id: str) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for path, params in [
        (f"/v1/apps/{app_id}/reviewSubmissions", {"limit": 50}),
        ("/v1/reviewSubmissions", {"filter[app]": app_id, "filter[platform]": "IOS", "limit": 50}),
    ]:
        try:
            for s in req(session, "GET", path, params=params).get("data", []):
                by_id[s["id"]] = s
        except AscError as exc:
            print(f"[asc] note: {path} query returned {exc}")
    return list(by_id.values())


def get_submission_items(session: requests.Session, sub_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch submission and its items WITHOUT include=inAppPurchaseV2 (which causes HTTP 400)."""
    detail = req(
        session,
        "GET",
        f"/v1/reviewSubmissions/{sub_id}",
        params={"include": "items", "limit[items]": 50},
    )
    sub = detail["data"]
    items = [inc for inc in detail.get("included", []) if inc.get("type") == "reviewSubmissionItems"]
    if not items:
        items = req(
            session,
            "GET",
            f"/v1/reviewSubmissions/{sub_id}/items",
            params={"limit": 50},
        ).get("data", [])
    return sub, items


def decode_item_id(item_id: str) -> tuple[str, str, str] | None:
    """Decode ASC URL-safe base64 reviewSubmissionItem id into (sub_uuid, type_code, target_ref)."""
    try:
        padded = item_id + "=" * (-len(item_id) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        parts = decoded.split("|", 2)
        if len(parts) == 3:
            return parts[0], parts[1], parts[2]
    except Exception:
        return None
    return None


def item_targets(item: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Return mapping of relationship key -> (resource_type, resource_id) for non-submission rels."""
    out: dict[str, tuple[str, str]] = {}
    for rel_name, rel_obj in item.get("relationships", {}).items():
        if rel_name == "reviewSubmission":
            continue
        data = (rel_obj or {}).get("data")
        if isinstance(data, dict) and data.get("id"):
            out[rel_name] = (data.get("type", "?"), data["id"])
    return out


def item_type_code(item: dict[str, Any]) -> str | None:
    decoded = decode_item_id(item.get("id", ""))
    return decoded[1] if decoded else None


def format_item_summary(item: dict[str, Any]) -> str:
    decoded = decode_item_id(item.get("id", ""))
    decoded_str = "|".join(decoded) if decoded else "undecoded"
    return (
        f"item {item['id']} | state={item.get('attributes', {}).get('state')} "
        f"| decoded={decoded_str} | targets={item_targets(item)}"
    )


def inspect_review_submissions(
    session: requests.Session, app_id: str, versions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    print("\n--- [4/4] REVIEW SUBMISSIONS ---")
    subs = list_all_review_submissions(session, app_id)
    if not subs:
        print("[asc] no reviewSubmissions found")
    for s in subs:
        sa = s.get("attributes", {})
        state = sa.get("state")
        print(
            f"[asc] reviewSubmission {s['id']} | state={state} "
            f"| platform={sa.get('platform')} | submittedDate={sa.get('submittedDate')}"
        )
        if state not in {"COMPLETE", "CANCELED"}:
            try:
                _, items = get_submission_items(session, s["id"])
                if not items:
                    print("[asc]   (no items)")
                for item in items:
                    print(f"[asc]   {format_item_summary(item)}")
            except AscError as exc:
                print(f"[asc]   items read failed: {exc}")

    for v in versions:
        va = v.get("attributes", {})
        if va.get("appStoreState") == "READY_FOR_SALE":
            continue
        try:
            legacy = req(session, "GET", f"/v1/appStoreVersions/{v['id']}/appStoreVersionSubmission").get("data")
            print(
                f"[asc] legacy submission for v{va.get('versionString')}: "
                f"{legacy['id'] if legacy else 'none'}"
            )
        except AscError as exc:
            print(f"[asc] legacy check skipped for v{va.get('versionString')}: {exc}")

    return subs


def cancel_submission(session: requests.Session, sub_id: str, initial_state: str | None = None) -> None:
    state = initial_state
    if state != "CANCELING":
        print(f"[asc] canceling reviewSubmission {sub_id} (was {state})...")
        req(
            session,
            "PATCH",
            f"/v1/reviewSubmissions/{sub_id}",
            json={
                "data": {
                    "type": "reviewSubmissions",
                    "id": sub_id,
                    "attributes": {"canceled": True},
                }
            },
        )
    for attempt in range(30):
        try:
            cur = req(session, "GET", f"/v1/reviewSubmissions/{sub_id}")["data"]
        except AscError as exc:
            if "HTTP 404" in str(exc):
                print(f"[asc]   reviewSubmission {sub_id} removed (HTTP 404) after cancellation")
                return
            raise
        state = cur.get("attributes", {}).get("state")
        if attempt == 0 or state in {"COMPLETE", "CANCELED"} or attempt % 4 == 0:
            print(f"[asc]   reviewSubmission {sub_id} state -> {state}")
        if state in {"COMPLETE", "CANCELED"}:
            return
        time.sleep(5)
    raise AscError(f"Timed out waiting for reviewSubmission {sub_id} cancellation (last state={state})")


def cancel_active_submissions(session: requests.Session, app_id: str) -> None:
    subs = list_all_review_submissions(session, app_id)
    for s in subs:
        state = s.get("attributes", {}).get("state")
        if state in {"WAITING_FOR_REVIEW", "IN_REVIEW", "UNRESOLVED_ISSUES", "CANCELING"}:
            cancel_submission(session, s["id"], state)

    versions = list_versions(session, app_id)
    for v in versions:
        va = v.get("attributes", {})
        if va.get("appStoreState") in {"WAITING_FOR_REVIEW", "IN_REVIEW"}:
            vid = v["id"]
            label = va.get("versionString", vid)
            v_state = va.get("appStoreState")
            for _ in range(6):
                v_state = req(session, "GET", f"/v1/appStoreVersions/{vid}")["data"]["attributes"].get("appStoreState")
                print(f"[asc]   v{label} state -> {v_state}")
                if v_state not in {"WAITING_FOR_REVIEW", "IN_REVIEW"}:
                    break
                time.sleep(3)
            if v_state in {"WAITING_FOR_REVIEW", "IN_REVIEW"}:
                try:
                    legacy = req(
                        session, "GET", f"/v1/appStoreVersions/{vid}/appStoreVersionSubmission"
                    ).get("data")
                    if legacy:
                        print(f"[asc] deleting legacy submission {legacy['id']} on v{label}")
                        req(session, "DELETE", f"/v1/appStoreVersionSubmissions/{legacy['id']}")
                except AscError as exc:
                    print(f"[asc] note: legacy submission removal skipped/failed: {exc}")
                for _ in range(10):
                    v_state = req(session, "GET", f"/v1/appStoreVersions/{vid}")["data"]["attributes"].get("appStoreState")
                    print(f"[asc]   v{label} state -> {v_state}")
                    if v_state not in {"WAITING_FOR_REVIEW", "IN_REVIEW"}:
                        break
                    time.sleep(5)
                else:
                    raise AscError(f"Version {label} remained in review after legacy submission removal")


def ensure_target_version_and_build(
    session: requests.Session,
    app_id: str,
    version_name: str,
    build_number: str,
    release_notes: str,
) -> dict[str, Any]:
    versions = list_versions(session, app_id)
    version = next(
        (v for v in versions if v.get("attributes", {}).get("versionString") == version_name),
        None,
    )
    if version is None:
        editable = next(
            (v for v in versions if v.get("attributes", {}).get("appStoreState") in (EDITABLE_VERSION_STATES | {"READY_FOR_REVIEW"})),
            None,
        )
        if editable is not None:
            old_name = editable.get("attributes", {}).get("versionString")
            req(
                session,
                "PATCH",
                f"/v1/appStoreVersions/{editable['id']}",
                json={
                    "data": {
                        "type": "appStoreVersions",
                        "id": editable["id"],
                        "attributes": {"versionString": version_name},
                    }
                },
            )
            editable["attributes"]["versionString"] = version_name
            version = editable
            print(f"[asc] renamed editable version {old_name} -> {version_name}")
        else:
            copyright_text = "2026 Revisited Labs"
            release_type = "AFTER_APPROVAL"
            for existing in versions:
                ea = existing.get("attributes", {})
                if ea.get("copyright"):
                    copyright_text = ea["copyright"]
                if ea.get("releaseType"):
                    release_type = ea["releaseType"]
                break
            version = req(
                session,
                "POST",
                "/v1/appStoreVersions",
                json={
                    "data": {
                        "type": "appStoreVersions",
                        "attributes": {
                            "platform": "IOS",
                            "versionString": version_name,
                            "copyright": copyright_text,
                            "releaseType": release_type,
                        },
                        "relationships": {"app": {"data": {"type": "apps", "id": app_id}}},
                    }
                },
            )["data"]
            print(f"[asc] created appStoreVersion {version_name} ({version['id']})")

    version_id = version["id"]
    version = req(session, "GET", f"/v1/appStoreVersions/{version_id}")["data"]
    v_state = version.get("attributes", {}).get("appStoreState")
    if v_state not in (EDITABLE_VERSION_STATES | {"READY_FOR_REVIEW"}):
        raise AscError(f"Target version {version_name} is in non-editable state {v_state}")

    # Find VALID build matching build_number
    b_payload = req(
        session,
        "GET",
        "/v1/builds",
        params={
            "filter[app]": app_id,
            "filter[version]": build_number,
            "include": "preReleaseVersion",
            "limit": 50,
        },
    )
    pre_by_id = {
        inc["id"]: inc.get("attributes", {})
        for inc in b_payload.get("included", [])
        if inc.get("type") == "preReleaseVersions"
    }
    valid_builds = [b for b in b_payload.get("data", []) if b.get("attributes", {}).get("processingState") == "VALID"]
    matching = [
        b
        for b in valid_builds
        if pre_by_id.get(
            (b.get("relationships", {}).get("preReleaseVersion", {}).get("data") or {}).get("id", ""),
            {},
        ).get("version")
        in (None, version_name)
    ]
    chosen_pool = matching or valid_builds
    if not chosen_pool:
        raise AscError(f"No VALID build with build_number={build_number} found")
    build = chosen_pool[0]
    build_id = build["id"]
    if build.get("attributes", {}).get("usesNonExemptEncryption") is None:
        req(
            session,
            "PATCH",
            f"/v1/builds/{build_id}",
            json={
                "data": {
                    "type": "builds",
                    "id": build_id,
                    "attributes": {"usesNonExemptEncryption": False},
                }
            },
        )
        print(f"[asc] set usesNonExemptEncryption=false on build {build_number}")

    v_detail = req(session, "GET", f"/v1/appStoreVersions/{version_id}", params={"include": "build"})["data"]
    attached_build_id = (v_detail.get("relationships", {}).get("build", {}).get("data") or {}).get("id")
    if attached_build_id != build_id:
        req(
            session,
            "PATCH",
            f"/v1/appStoreVersions/{version_id}/relationships/build",
            json={"data": {"type": "builds", "id": build_id}},
        )
        print(f"[asc] attached build {build_number} ({build_id}) to v{version_name}")
    else:
        print(f"[asc] build {build_number} ({build_id}) already attached to v{version_name}")

    has_live_version = any(
        v.get("attributes", {}).get("appStoreState") == "READY_FOR_SALE" and v["id"] != version_id
        for v in versions
    )
    locs = req(
        session,
        "GET",
        f"/v1/appStoreVersions/{version_id}/appStoreVersionLocalizations",
        params={"limit": 50},
    ).get("data", [])
    for loc in locs:
        la = loc.get("attributes", {})
        cur_notes = (la.get("whatsNew") or "").strip()
        new_notes = release_notes.strip()
        if new_notes:
            target_notes = new_notes
        elif not cur_notes and has_live_version:
            target_notes = DEFAULT_UPDATE_NOTES
        else:
            print(f"[asc] preserved whatsNew for {la.get('locale')} (len={len(cur_notes)})")
            continue
        req(
            session,
            "PATCH",
            f"/v1/appStoreVersionLocalizations/{loc['id']}",
            json={
                "data": {
                    "type": "appStoreVersionLocalizations",
                    "id": loc["id"],
                    "attributes": {"whatsNew": target_notes},
                }
            },
        )
        print(f"[asc] updated whatsNew for {la.get('locale')}")

    return version


def consolidate_draft_submissions(
    session: requests.Session, app_id: str, version_id: str, iap_id: str | None
) -> dict[str, Any]:
    """Ensure exactly one clean READY_FOR_REVIEW submission holds desired targets."""
    subs = [
        s
        for s in list_all_review_submissions(session, app_id)
        if s.get("attributes", {}).get("state") == "READY_FOR_REVIEW"
    ]
    if not subs:
        created = req(
            session,
            "POST",
            "/v1/reviewSubmissions",
            json={
                "data": {
                    "type": "reviewSubmissions",
                    "attributes": {"platform": "IOS"},
                    "relationships": {"app": {"data": {"type": "apps", "id": app_id}}},
                }
            },
        )["data"]
        print(f"[asc] created draft reviewSubmission {created['id']}")
        return created

    sub_items_map: dict[str, list[dict[str, Any]]] = {}
    for s in subs:
        _, items = get_submission_items(session, s["id"])
        sub_items_map[s["id"]] = items

    def score(sub: dict[str, Any]) -> tuple[int, int]:
        items = sub_items_map.get(sub["id"], [])
        pts = 0
        for it in items:
            if it.get("attributes", {}).get("state") in {"REMOVED", "REJECTED"}:
                continue
            t = item_targets(it)
            code = item_type_code(it)
            if code == "17" or (iap_id and t.get("inAppPurchaseV2", (None, None))[1] == iap_id):
                pts += 3
            if t.get("appStoreVersion", (None, None))[1] == version_id or code == "6":
                pts += 2
        return (pts, len(items))

    subs_sorted = sorted(subs, key=score, reverse=True)
    primary = subs_sorted[0]
    print(f"[asc] selected primary draft reviewSubmission {primary['id']}")

    for other in subs_sorted[1:]:
        for it in sub_items_map.get(other["id"], []):
            if it.get("attributes", {}).get("state") != "REMOVED":
                req(session, "DELETE", f"/v1/reviewSubmissionItems/{it['id']}")
                print(f"[asc] removed item {it['id']} from secondary draft {other['id']}")

    for it in sub_items_map.get(primary["id"], []):
        i_state = it.get("attributes", {}).get("state")
        if i_state == "REMOVED":
            continue
        if i_state == "REJECTED":
            req(session, "DELETE", f"/v1/reviewSubmissionItems/{it['id']}")
            print(f"[asc] cleared rejected item {it['id']} from primary draft")

    return primary


def clear_other_submission_conflict(
    session: requests.Session, primary_id: str, err_text: str, rel_key: str, target_id: str
) -> str:
    """Resolve ITEM_PART_OF_ANOTHER_SUBMISSION and return active primary_id."""
    match = re.search(r"with id ([0-9a-f-]{36})", err_text, re.IGNORECASE)
    if not match:
        raise AscError(err_text)
    other_id = match.group(1)
    if other_id == primary_id:
        return primary_id
    other_sub, other_items = get_submission_items(session, other_id)
    other_state = other_sub.get("attributes", {}).get("state")
    print(f"[asc] conflict: item already in submission {other_id} (state={other_state})")
    if other_state in {"WAITING_FOR_REVIEW", "IN_REVIEW", "UNRESOLVED_ISSUES", "CANCELING"}:
        cancel_submission(session, other_id, other_state)
        return primary_id
    if other_state == "READY_FOR_REVIEW":
        for it in other_items:
            if it.get("attributes", {}).get("state") == "REMOVED":
                continue
            t = item_targets(it)
            if t.get(rel_key, (None, None))[1] == target_id:
                req(session, "DELETE", f"/v1/reviewSubmissionItems/{it['id']}")
                print(f"[asc] detached conflicting item {it['id']} from {other_id}")
        return primary_id
    raise AscError(f"Item trapped in submission {other_id} with state={other_state}")


def attach_submission_item(
    session: requests.Session,
    primary_id: str,
    rel_key: str,
    resource_type: str,
    resource_id: str,
) -> None:
    payload = {
        "data": {
            "type": "reviewSubmissionItems",
            "relationships": {
                "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": primary_id}},
                rel_key: {"data": {"type": resource_type, "id": resource_id}},
            },
        }
    }
    try:
        req(session, "POST", "/v1/reviewSubmissionItems", json=payload)
        print(f"[asc] attached {rel_key}={resource_id} to submission {primary_id}")
    except AscError as exc:
        if "ITEM_PART_OF_ANOTHER_SUBMISSION" in str(exc):
            clear_other_submission_conflict(session, primary_id, str(exc), rel_key, resource_id)
            req(session, "POST", "/v1/reviewSubmissionItems", json=payload)
            print(f"[asc] attached {rel_key}={resource_id} to submission {primary_id} after conflict clear")
        elif "already" in str(exc).lower():
            print(f"[asc] {rel_key}={resource_id} already attached to submission {primary_id}")
        else:
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-id", default="com.revisitedlabs.stemstudio")
    parser.add_argument("--version-name", default="2.0.4")
    parser.add_argument("--build-number", default="13")
    parser.add_argument("--iap-product-id", default="com.revisitedlabs.stemstudio.pro")
    parser.add_argument("--release-notes", default="")
    parser.add_argument("--app-event-id", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--submit", action="store_true")
    args = parser.parse_args()

    session = asc_session()
    app = find_app(session, args.bundle_id)
    app_id = app["id"]
    print(f"[asc] app: {app.get('attributes', {}).get('name')} ({app_id}, {args.bundle_id})")

    inspect_app_pricing(session, app_id)
    versions, _ = inspect_versions_and_builds(session, app_id)
    iap, iap_missing = inspect_iap(session, app_id, args.iap_product_id)
    inspect_review_submissions(session, app_id, versions)

    if args.dry_run:
        print("\n[asc] DRY RUN complete (no changes made).")
        return 0

    print("\n--- EXECUTING SYNC ---")
    cancel_active_submissions(session, app_id)

    version = ensure_target_version_and_build(
        session, app_id, args.version_name, args.build_number, args.release_notes
    )
    version_id = version["id"]
    iap_id = iap["id"] if iap else None

    primary = consolidate_draft_submissions(session, app_id, version_id, iap_id)
    primary_id = primary["id"]
    _, current_items = get_submission_items(session, primary_id)

    has_version = any(
        it.get("attributes", {}).get("state") != "REMOVED"
        and (
            item_targets(it).get("appStoreVersion", (None, None))[1] == version_id
            or item_type_code(it) == "6"
        )
        for it in current_items
    )
    if not has_version:
        attach_submission_item(session, primary_id, "appStoreVersion", "appStoreVersions", version_id)
    else:
        print(f"[asc] appStoreVersion {args.version_name} already in submission {primary_id}")

    if args.iap_product_id:
        if not iap:
            raise AscError(f"Target IAP {args.iap_product_id!r} not found")
        fresh_iap = req(session, "GET", f"/v2/inAppPurchases/{iap['id']}")["data"]
        iap_state = fresh_iap.get("attributes", {}).get("state")
        print(f"[asc] refreshed IAP {args.iap_product_id} state={iap_state}")
        if iap_state == "APPROVED":
            print("[asc] IAP already APPROVED; does not need reviewSubmissionItem")
        elif iap_state == "MISSING_METADATA":
            msg = (
                f"IAP {args.iap_product_id} is MISSING_METADATA (missing: {iap_missing or ['unknown']}); "
                "cannot attach or submit until metadata is completed"
            )
            print(f"[asc] WARNING: {msg}")
            if args.submit:
                raise AscError(msg)
        else:
            has_iap = any(
                it.get("attributes", {}).get("state") != "REMOVED"
                and (
                    item_targets(it).get("inAppPurchaseV2", (None, None))[1] == fresh_iap["id"]
                    or item_type_code(it) == "17"
                )
                for it in current_items
            )
            if not has_iap:
                try:
                    attach_submission_item(
                        session, primary_id, "inAppPurchaseV2", fresh_iap["type"], fresh_iap["id"]
                    )
                except AscError as iap_err:
                    if any(code in str(iap_err) for code in ("HTTP 400", "HTTP 409", "HTTP 422")):
                        print(f"[asc] reviewSubmissionItems rejected IAP ({iap_err}); trying POST /v1/inAppPurchaseSubmissions")
                        req(
                            session,
                            "POST",
                            "/v1/inAppPurchaseSubmissions",
                            json={
                                "data": {
                                    "type": "inAppPurchaseSubmissions",
                                    "relationships": {
                                        "inAppPurchaseV2": {
                                            "data": {"type": "inAppPurchases", "id": fresh_iap["id"]}
                                        }
                                    },
                                }
                            },
                        )
                        print(f"[asc] created inAppPurchaseSubmissions for {fresh_iap['id']}")
                    else:
                        raise
            else:
                print(f"[asc] IAP item already staged in submission {primary_id}; keeping intact")

    if args.app_event_id:
        has_event = any(
            it.get("attributes", {}).get("state") != "REMOVED"
            and item_targets(it).get("appEvent", (None, None))[1] == args.app_event_id
            for it in current_items
        )
        if not has_event:
            attach_submission_item(
                session, primary_id, "appEvent", "appEvents", args.app_event_id
            )
        else:
            print(
                f"[asc] appEvent {args.app_event_id} already in submission {primary_id}"
            )

    if args.submit:
        print(f"[asc] submitting reviewSubmission {primary_id}...")
        req(
            session,
            "PATCH",
            f"/v1/reviewSubmissions/{primary_id}",
            json={
                "data": {
                    "type": "reviewSubmissions",
                    "id": primary_id,
                    "attributes": {"submitted": True},
                }
            },
        )
        time.sleep(3)

    print("\n--- FINAL STATE ---")
    final_sub, final_items = get_submission_items(session, primary_id)
    print(f"[asc] reviewSubmission {primary_id}: state={final_sub.get('attributes', {}).get('state')}")
    for it in final_items:
        print(f"[asc]   {format_item_summary(it)}")
    final_ver = req(session, "GET", f"/v1/appStoreVersions/{version_id}")["data"]
    print(
        f"[asc] appStoreVersion {args.version_name}: state={final_ver.get('attributes', {}).get('appStoreState')}"
    )
    if iap_id:
        final_iap = req(session, "GET", f"/v2/inAppPurchases/{iap_id}")["data"]
        print(f"[asc] inAppPurchaseV2 {args.iap_product_id}: state={final_iap.get('attributes', {}).get('state')}")
    if args.app_event_id:
        final_event = req(session, "GET", f"/v1/appEvents/{args.app_event_id}")["data"]
        print(
            f"[asc] appEvent {args.app_event_id}: "
            f"state={final_event.get('attributes', {}).get('eventState')}"
        )

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AscError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
