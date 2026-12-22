#!/usr/bin/env python3
"""Ensure an App Store provisioning profile exists for a bundle id, via the ASC API.

Used by build-ios.yml when no PROV_<APP> secret is configured. Idempotent:
  1. registers the bundle id (platform IOS) if it does not exist,
  2. finds the ASC distribution certificate matching the runner's signing .p12,
  3. reuses an ACTIVE IOS_APP_STORE profile named PROFILE_NAME that contains that
     certificate, otherwise deletes the stale one and creates a fresh profile,
  4. writes the base64 profile content to OUTPUT (the same format as PROV_* secrets).

Env: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_BASE64, BUNDLE_ID, PROFILE_NAME, OUTPUT,
     P12_PATH, P12_PASSWORD. Secrets are never printed.
"""

from __future__ import annotations

import base64
import os
import sys
import time

import jwt
import requests
from cryptography.hazmat.primitives.serialization import pkcs12

BASE = "https://api.appstoreconnect.apple.com"


def env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        sys.exit(f"Missing required env {name}")
    return value


def session() -> requests.Session:
    now = int(time.time())
    token = jwt.encode(
        {"iss": env("ASC_ISSUER_ID"), "iat": now, "exp": now + 1200, "aud": "appstoreconnect-v1"},
        base64.b64decode(env("ASC_KEY_BASE64")).decode(),
        algorithm="ES256",
        headers={"kid": env("ASC_KEY_ID"), "typ": "JWT"},
    )
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    return s


def call(s: requests.Session, method: str, path: str, **kw) -> dict:
    r = s.request(method, BASE + path, timeout=60, **kw)
    if r.status_code >= 400:
        sys.exit(f"ASC {method} {path} -> {r.status_code}: {r.text[:800]}")
    return r.json() if r.text.strip() else {}


def main() -> None:
    bundle_id = env("BUNDLE_ID")
    profile_name = env("PROFILE_NAME")
    s = session()

    # 1. Bundle id
    found = call(s, "GET", "/v1/bundleIds", params={"filter[identifier]": bundle_id, "limit": 200})
    match = [b for b in found["data"] if b["attributes"]["identifier"] == bundle_id]
    if match:
        bundle_res = match[0]["id"]
        print(f"Bundle id {bundle_id} already registered ({bundle_res})")
    else:
        created = call(s, "POST", "/v1/bundleIds", json={"data": {"type": "bundleIds", "attributes": {
            "identifier": bundle_id, "name": bundle_id.replace(".", " "), "platform": "IOS"}}})
        bundle_res = created["data"]["id"]
        print(f"Registered bundle id {bundle_id} ({bundle_res})")

    # 2. Certificate matching the runner's .p12
    with open(env("P12_PATH"), "rb") as fh:
        _, cert, _ = pkcs12.load_key_and_certificates(fh.read(), os.environ.get("P12_PASSWORD", "").encode() or None)
    serial = cert.serial_number
    certs = call(s, "GET", "/v1/certificates", params={
        "filter[certificateType]": "DISTRIBUTION,IOS_DISTRIBUTION", "limit": 200})["data"]
    cert_res = next((c["id"] for c in certs if int(c["attributes"]["serialNumber"], 16) == serial), None)
    if not cert_res:
        sys.exit(f"No ASC distribution certificate matches the runner .p12 (serial {serial:X})")
    print(f"Using distribution certificate {cert_res}")

    # 3. Reuse or (re)create the profile
    profiles = call(s, "GET", "/v1/profiles", params={
        "filter[name]": profile_name, "filter[profileType]": "IOS_APP_STORE", "limit": 50})["data"]
    content = None
    for p in profiles:
        if p["attributes"]["name"] != profile_name:
            continue
        cert_ids = {c["id"] for c in call(s, "GET", f"/v1/profiles/{p['id']}/certificates")["data"]}
        bundle = call(s, "GET", f"/v1/profiles/{p['id']}/bundleId")["data"]
        if p["attributes"]["profileState"] == "ACTIVE" and cert_res in cert_ids and bundle["id"] == bundle_res:
            content = p["attributes"]["profileContent"]
            print(f"Reusing active profile {profile_name} ({p['id']})")
            break
        print(f"Deleting stale profile {profile_name} ({p['id']})")
        call(s, "DELETE", f"/v1/profiles/{p['id']}")
    if content is None:
        created = call(s, "POST", "/v1/profiles", json={"data": {
            "type": "profiles",
            "attributes": {"name": profile_name, "profileType": "IOS_APP_STORE"},
            "relationships": {
                "bundleId": {"data": {"type": "bundleIds", "id": bundle_res}},
                "certificates": {"data": [{"type": "certificates", "id": cert_res}]},
            }}})
        content = created["data"]["attributes"]["profileContent"]
        print(f"Created profile {profile_name} ({created['data']['id']})")

    # Warn early if there is no App Store Connect app record (upload would fail later).
    apps = call(s, "GET", "/v1/apps", params={"filter[bundleId]": bundle_id})["data"]
    if not any(a["attributes"]["bundleId"] == bundle_id for a in apps):
        print(f"::warning::No App Store Connect app record for {bundle_id}; the TestFlight upload will fail "
              "until the app is created in App Store Connect (My Apps > +).")

    with open(env("OUTPUT"), "w") as fh:
        fh.write(content)


if __name__ == "__main__":
    main()
