#!/usr/bin/env python3
"""Submit Gatita Sing App Store Connect metadata via API (Apple ID 6849903782).

Intended to run in vaporwave-runner-9000 which holds the ASC API secrets:
  KEY_ID, ISSUER_ID, KEY_BASE64 (base64-encoded .p8)

Reserved identifiers (immutable once set):
  Apple ID / Adam ID: 6849903782
  SKU: Revisitedlabs-stem-gatita
  Bundle ID: com.revisitedlabs.gatitasing
  Version: 1.0.0

This upserts the app store version and en-US localization only. It does NOT
upload a build or submit for review.

Env:
  ASC_KEY_ID        (or --key-id)
  ASC_ISSUER_ID     (or --issuer-id)
  ASC_KEY_PATH      (path to decoded .p8; default $RUNNER_TEMP/AuthKey_Gatita.p8)
  APPLE_ID          (default 6849903782)
  SKU               (default Revisitedlabs-stem-gatita)
  BUNDLE_ID         (default com.revisitedlabs.gatitasing)
  VERSION           (default 1.0.0)
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

import jwt
import requests

BASE = "https://api.appstoreconnect.apple.com"

APPLE_ID = int(os.environ.get("APPLE_ID", "6849903782"))
SKU = os.environ.get("SKU", "Revisitedlabs-stem-gatita")
BUNDLE_ID = os.environ.get("BUNDLE_ID", "com.revisitedlabs.gatitasing")
VERSION = os.environ.get("VERSION", "1.0.0")
LOCALE = "en-US"

METADATA = {
    "name": "Gatita Sing: Kids Karaoke",
    "subtitle": "Offline kids karaoke ages 4-7",
    "description": (
        "Gatita Sing is an offline-only karaoke app for kids ages 4-7. "
        "Sing along with Gatita using bundled songs, tempo and pitch "
        "controls, a visual pitch guide, looping, and Save My Karaoke. "
        "No ads, accounts, microphone, recording, uploads, analytics, "
        "purchases, or external links."
    ),
    "keywords": "karaoke, kids, singing, Gatita, children, music",
    "supportUrl": "https://stemstudio.revisitedlabs.com",
    "marketingUrl": "https://stemstudio.revisitedlabs.com",
    "privacyPolicyUrl": "https://stemstudio.revisitedlabs.com/privacy/gatita-sing",
}


def make_jwt(key_id: str, issuer_id: str, private_key: str) -> str:
    now = int(time.time())
    payload = {
        "iss": issuer_id,
        "iat": now,
        "exp": now + 20 * 60,
        "aud": "appstoreconnect-v1",
    }
    headers = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    return jwt.encode(payload, private_key, algorithm="ES256", headers=headers)


class ASC:
    def __init__(self, key_id: str, issuer_id: str, private_key: str):
        self.token = make_jwt(key_id, issuer_id, private_key)
        self.session = requests.Session()
        self.session.headers.update(
            {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        )

    def _request(self, method: str, path: str, params: dict | None = None,
                 body: dict | None = None) -> dict:
        r = self.session.request(method, f"{BASE}{path}", params=params, json=body)
        if r.status_code >= 400:
            print(f"ASC {method} {path} failed: {r.status_code} {r.text}", file=sys.stderr)
            r.raise_for_status()
        if r.text.strip():
            return r.json()
        return {}

    def get(self, path: str, params: dict | None = None) -> dict:
        return self._request("GET", path, params=params)

    def post(self, path: str, body: dict) -> dict:
        return self._request("POST", path, body=body)

    def patch(self, path: str, body: dict) -> dict:
        return self._request("PATCH", path, body=body)


def validate_metadata(metadata: dict) -> None:
    limits = {
        "name": 30,
        "subtitle": 30,
        "keywords": 100,
        "description": 4000,
        "supportUrl": 255,
        "marketingUrl": 255,
        "privacyPolicyUrl": 255,
    }
    errors = []
    for key, limit in limits.items():
        value = metadata.get(key, "")
        if not value:
            errors.append(f"{key} is empty")
        elif len(value) > limit:
            errors.append(f"{key} is {len(value)} chars (limit {limit})")
    if errors:
        sys.exit("Invalid Gatita Sing metadata: " + "; ".join(errors))


EDITABLE_VERSION_STATES = {
    "PREPARE_FOR_SUBMISSION",
    "METADATA_REJECTED",
    "DEVELOPER_REJECTED",
    "REJECTED",
}


def find_version(asc: ASC, app_id: int, version: str) -> str | None:
    versions = asc.get(f"/v1/apps/{app_id}/appStoreVersions").get("data", [])
    for v in versions:
        attrs = v["attributes"]
        print(f"Existing version {attrs.get('versionString')} state={attrs.get('appStoreState')} id={v['id']}")
    for v in versions:
        if v["attributes"]["versionString"] == version:
            return v["id"]
    # A newly created App Store Connect record usually starts with an editable
    # placeholder version (for example 1.0). Reuse/rename it instead of trying
    # to create a second editable version, which ASC rejects with 409.
    for v in versions:
        if v["attributes"].get("appStoreState") in EDITABLE_VERSION_STATES:
            old = v["attributes"]["versionString"]
            print(f"Renaming editable version {old} -> {version} ({v['id']})")
            asc.patch(
                f"/v1/appStoreVersions/{v['id']}",
                {"data": {
                    "id": v["id"],
                    "type": "appStoreVersions",
                    "attributes": {"versionString": version},
                }},
            )
            return v["id"]
    return None


VERSION_LOCALIZATION_KEYS = ("description", "keywords", "supportUrl", "marketingUrl")
APP_INFO_LOCALIZATION_KEYS = ("name", "subtitle", "privacyPolicyUrl")


def upsert_localization(asc: ASC, version_id: str, metadata: dict, locale: str) -> None:
    localizations = asc.get(f"/v1/appStoreVersions/{version_id}/appStoreVersionLocalizations")
    existing = next(
        (l for l in localizations.get("data", [])
         if l["attributes"]["locale"] == locale),
        None,
    )
    attrs = {key: metadata[key] for key in VERSION_LOCALIZATION_KEYS}
    if existing:
        body = {
            "data": {
                "id": existing["id"],
                "type": "appStoreVersionLocalizations",
                "attributes": attrs,
            }
        }
        asc.patch(f"/v1/appStoreVersionLocalizations/{existing['id']}", body)
        print(f"Updated {locale} localization for version {version_id}")
    else:
        body = {
            "data": {
                "type": "appStoreVersionLocalizations",
                "attributes": {**attrs, "locale": locale},
                "relationships": {
                    "appStoreVersion": {"data": {"type": "appStoreVersions", "id": version_id}}
                },
            }
        }
        asc.post("/v1/appStoreVersionLocalizations", body)
        print(f"Created {locale} localization for version {version_id}")


def upsert_app_info_localization(asc: ASC, app_id: int, metadata: dict, locale: str) -> None:
    app_infos = asc.get(f"/v1/apps/{app_id}/appInfos").get("data", [])
    if not app_infos:
        sys.exit(f"No appInfo found for app {app_id}")
    app_info = app_infos[0]
    app_info_id = app_info["id"]
    print(f"Using appInfo {app_info_id} state={app_info['attributes'].get('state')}")
    localizations = asc.get(f"/v1/appInfos/{app_info_id}/appInfoLocalizations")
    existing = next(
        (l for l in localizations.get("data", [])
         if l["attributes"]["locale"] == locale),
        None,
    )
    attrs = {key: metadata[key] for key in APP_INFO_LOCALIZATION_KEYS}
    if existing:
        body = {
            "data": {
                "id": existing["id"],
                "type": "appInfoLocalizations",
                "attributes": attrs,
            }
        }
        asc.patch(f"/v1/appInfoLocalizations/{existing['id']}", body)
        print(f"Updated {locale} appInfo localization for app {app_id}")
    else:
        body = {
            "data": {
                "type": "appInfoLocalizations",
                "attributes": {**attrs, "locale": locale},
                "relationships": {
                    "appInfo": {"data": {"type": "appInfos", "id": app_info_id}}
                },
            }
        }
        asc.post("/v1/appInfoLocalizations", body)
        print(f"Created {locale} appInfo localization for app {app_id}")


def main() -> int:
    key_id = os.environ.get("ASC_KEY_ID", "")
    issuer_id = os.environ.get("ASC_ISSUER_ID", "")
    key_path = os.environ.get("ASC_KEY_PATH", "")
    apple_id = int(os.environ.get("APPLE_ID", str(APPLE_ID)))
    sku = os.environ.get("SKU", SKU)
    bundle_id = os.environ.get("BUNDLE_ID", BUNDLE_ID)
    version = os.environ.get("VERSION", VERSION)

    missing = [k for k, v in (("ASC_KEY_ID", key_id), ("ASC_ISSUER_ID", issuer_id),
                              ("ASC_KEY_PATH", key_path)) if not v]
    if missing:
        print(f"Missing required env: {', '.join(missing)}", file=sys.stderr)
        return 2

    p = Path(key_path)
    if not p.is_file():
        print(f"Private key not found: {key_path}", file=sys.stderr)
        return 2
    private_key = p.read_text()

    validate_metadata(METADATA)
    asc = ASC(key_id, issuer_id, private_key)

    app = asc.get(f"/v1/apps/{apple_id}")
    attrs = app["data"]["attributes"]
    current_bundle = attrs["bundleId"]
    current_sku = attrs.get("sku")
    print(f"App: {attrs['name']} bundle={current_bundle} sku={current_sku}")
    if current_bundle != bundle_id:
        sys.exit(f"App {apple_id} bundle {current_bundle} != expected {bundle_id}")
    if current_sku and current_sku != sku:
        sys.exit(f"App {apple_id} SKU {current_sku} != expected {sku}")

    version_id = find_version(asc, apple_id, version)
    if version_id:
        print(f"Version {version} exists: {version_id}")
    else:
        created = asc.post(
            "/v1/appStoreVersions",
            {"data": {
                "type": "appStoreVersions",
                "attributes": {"versionString": version, "platform": "IOS"},
                "relationships": {
                    "app": {"data": {"type": "apps", "id": str(apple_id)}}
                },
            }},
        )
        version_id = created["data"]["id"]
        print(f"Created version {version}: {version_id}")

    upsert_localization(asc, version_id, METADATA, LOCALE)
    upsert_app_info_localization(asc, apple_id, METADATA, LOCALE)
    print(f"DONE: Gatita Sing ASC metadata upserted for Apple ID {apple_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
