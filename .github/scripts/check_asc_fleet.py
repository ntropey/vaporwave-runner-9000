#!/usr/bin/env python3
"""
Silent App Store Connect Fleet Snapshot.
Queries all apps, versions, builds, and review submissions and writes JSON to OUTPUT_PATH.
Privacy invariant: never print app names, bundle IDs, versions, review states, or secrets.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import jwt


def asc_get(path: str, token: str) -> dict:
    req = urllib.request.Request(
        f"https://api.appstoreconnect.apple.com{path}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def safe_asc_get(path: str, token: str):
    try:
        return asc_get(path, token), None
    except urllib.error.HTTPError as e:
        return None, {"error": f"HTTP {e.code}"}
    except Exception:
        return None, {"error": "request_failed"}


def main() -> int:
    key_id = os.environ["ASC_KEY_ID"]
    issuer_id = os.environ["ASC_ISSUER_ID"]
    key_path = os.environ["ASC_KEY_PATH"]
    output_path = os.environ["OUTPUT_PATH"]

    with open(key_path, "r", encoding="utf-8") as f:
        private_key = f.read()

    now = int(time.time())
    payload = {
        "iss": issuer_id,
        "exp": now + 1200,
        "aud": "appstoreconnect-v1",
    }
    token = jwt.encode(
        payload,
        private_key,
        algorithm="ES256",
        headers={"kid": key_id},
    )

    apps_resp, apps_err = safe_asc_get("/v1/apps?limit=50", token)
    if apps_err:
        raise RuntimeError(f"Failed to list apps ({apps_err['error']})")

    raw_apps = sorted(
        apps_resp.get("data", []),
        key=lambda a: (a.get("attributes") or {}).get("name", ""),
    )

    apps_out = []
    for app in raw_apps:
        app_id = app["id"]
        attrs = app.get("attributes") or {}

        vers_resp, vers_err = safe_asc_get(
            f"/v1/apps/{app_id}/appStoreVersions?limit=5", token
        )
        if vers_err:
            versions = [vers_err]
        else:
            versions = [
                {
                    "platform": (v.get("attributes") or {}).get("platform"),
                    "versionString": (v.get("attributes") or {}).get("versionString"),
                    "appStoreState": (v.get("attributes") or {}).get("appStoreState"),
                    "createdDate": (v.get("attributes") or {}).get("createdDate"),
                }
                for v in (vers_resp.get("data") or [])[:4]
            ]

        blds_resp, blds_err = safe_asc_get(
            f"/v1/builds?filter[app]={app_id}&limit=3", token
        )
        if blds_err:
            builds = [blds_err]
        else:
            builds = [
                {
                    "version": (b.get("attributes") or {}).get("version"),
                    "processingState": (b.get("attributes") or {}).get("processingState"),
                    "uploadedDate": (b.get("attributes") or {}).get("uploadedDate"),
                }
                for b in (blds_resp.get("data") or [])[:3]
            ]

        revs_resp, revs_err = safe_asc_get(
            f"/v1/apps/{app_id}/reviewSubmissions?limit=3", token
        )
        if revs_err:
            review_submissions = [revs_err]
        else:
            review_submissions = [
                {
                    "id": r.get("id"),
                    "state": (r.get("attributes") or {}).get("state"),
                    "platform": (r.get("attributes") or {}).get("platform"),
                    "submittedDate": (r.get("attributes") or {}).get("submittedDate"),
                }
                for r in (revs_resp.get("data") or [])[:3]
            ]

        apps_out.append(
            {
                "id": app_id,
                "name": attrs.get("name"),
                "bundleId": attrs.get("bundleId"),
                "versions": versions,
                "builds": builds,
                "reviewSubmissions": review_submissions,
            }
        )

    snapshot = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "apps": apps_out,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=2)

    print(f"ASC snapshot written ({len(apps_out)} apps).")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("ASC snapshot failed.", file=sys.stderr)
        sys.exit(1)
