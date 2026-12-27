#!/usr/bin/env python3
"""Publish a signed Android App Bundle (.aab) to Google Play via the Publishing API.

Reads credentials from GOOGLE_PLAY_SERVICE_ACCOUNT_JSON (raw JSON or base64).
Never prints private keys, assertions, tokens, or raw secret payloads.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

PLAY_BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3"
PLAY_UPLOAD_BASE = "https://androidpublisher.googleapis.com/upload/androidpublisher/v3"
PLAY_SCOPE = "https://www.googleapis.com/auth/androidpublisher"


class PlayError(RuntimeError):
    """Raised when Google Play Publishing API returns an error or invariant fails."""


def make_session() -> AuthorizedSession:
    raw = os.environ.get("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raise PlayError("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON is not set")
    decoded = raw if raw.startswith("{") else base64.b64decode(raw).decode("utf-8")
    info = json.loads(decoded)
    principal = info.get("client_email", "")
    if principal.endswith(".gserviceaccount.com") and "\n" not in principal:
        print(f"[play] service principal: {principal}", flush=True)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=[PLAY_SCOPE]
    )
    return AuthorizedSession(creds)


def api_call(
    session: AuthorizedSession,
    method: str,
    url: str,
    label: str,
    **kwargs: Any,
) -> dict[str, Any]:
    timeout = kwargs.pop("timeout", 120)
    resp = session.request(method, url, timeout=timeout, **kwargs)
    print(f"[play] {label}: HTTP {resp.status_code}", flush=True)
    if not resp.ok:
        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", "") or resp.text[:1000]
        except ValueError:
            detail = resp.text[:1000]
        raise PlayError(f"{label} failed (HTTP {resp.status_code}): {detail}")
    return resp.json() if resp.content else {}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def max_track_version_code(tracks: list[dict[str, Any]], track_name: str | None = None) -> int:
    highest = 0
    for t in tracks:
        if track_name and t.get("track") != track_name:
            continue
        for rel in t.get("releases") or []:
            for code in rel.get("versionCodes") or []:
                try:
                    highest = max(highest, int(code))
                except (TypeError, ValueError):
                    continue
    return highest


def describe_tracks(tracks: list[dict[str, Any]]) -> None:
    for t in tracks:
        rels = t.get("releases") or []
        if not rels:
            print(f"[play] track {t.get('track')}: (no releases)", flush=True)
            continue
        for rel in rels:
            print(
                f"[play] track {t.get('track')}: name={rel.get('name', '-')} "
                f"status={rel.get('status')} versionCodes={rel.get('versionCodes')}",
                flush=True,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-name", required=True)
    parser.add_argument("--aab-path", required=True)
    parser.add_argument("--release-name", required=True)
    parser.add_argument("--track", default="production")
    parser.add_argument("--release-notes", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    aab = Path(args.aab_path)
    if not aab.is_file():
        raise PlayError(f"AAB not found: {aab}")
    aab_size = aab.stat().st_size
    local_sha = sha256_file(aab)
    print(f"[play] package={args.package_name} track={args.track} release={args.release_name!r}", flush=True)
    print(f"[play] aab={aab.name} bytes={aab_size} sha256={local_sha}", flush=True)

    session = make_session()
    base = f"{PLAY_BASE}/applications/{args.package_name}/edits"
    upload_base = f"{PLAY_UPLOAD_BASE}/applications/{args.package_name}/edits"

    edit_id = api_call(session, "POST", base, "Open edit", json={})["id"]
    committed = False
    uploaded_code = ""
    try:
        tracks = api_call(session, "GET", f"{base}/{edit_id}/tracks", "Read tracks").get("tracks", [])
        describe_tracks(tracks)
        max_track_code = max_track_version_code(tracks, args.track)

        listings = api_call(session, "GET", f"{base}/{edit_id}/listings", "Read listings").get("listings", [])
        languages = [item.get("language") for item in listings if item.get("language")]
        language = "en-US" if ("en-US" in languages or not languages) else languages[0]
        print(f"[play] release-note language: {language}", flush=True)

        if args.dry_run:
            print(
                f"[play] DRY RUN complete (max {args.track} versionCode={max_track_code}); "
                "no bundle uploaded or edit committed.",
                flush=True,
            )
            return 0

        print(f"[play] uploading {aab.name} ({aab_size} bytes)...", flush=True)
        with aab.open("rb") as handle:
            upload = api_call(
                session,
                "POST",
                f"{upload_base}/{edit_id}/bundles",
                "Upload AAB bundle",
                params={"uploadType": "media"},
                data=handle,
                headers={"Content-Type": "application/octet-stream"},
                timeout=1800,
            )
        uploaded_code = str(upload.get("versionCode", "")).strip()
        uploaded_sha = str(upload.get("sha256", "")).lower().strip()
        print(f"[play] bundle accepted: versionCode={uploaded_code} sha256={uploaded_sha}", flush=True)
        if not uploaded_code.isdigit():
            raise PlayError(f"Unexpected versionCode returned: {uploaded_code!r}")
        if uploaded_sha and uploaded_sha != local_sha:
            raise PlayError(f"Uploaded SHA-256 {uploaded_sha} != local {local_sha}")
        if max_track_code and int(uploaded_code) <= max_track_code:
            raise PlayError(
                f"Uploaded versionCode {uploaded_code} <= existing max {args.track} "
                f"versionCode {max_track_code}; refusing rollback/collision."
            )

        release_obj: dict[str, Any] = {
            "name": args.release_name,
            "versionCodes": [uploaded_code],
            "status": "completed",
        }
        notes = args.release_notes.strip()
        if notes:
            release_obj["releaseNotes"] = [{"language": language, "text": notes}]

        track_body = {
            "track": args.track,
            "releases": [release_obj],
        }
        api_call(
            session,
            "PUT",
            f"{base}/{edit_id}/tracks/{args.track}",
            f"Stage {args.track} release",
            json=track_body,
        )
        api_call(session, "POST", f"{base}/{edit_id}:validate", "Validate edit")

        try:
            api_call(
                session,
                "POST",
                f"{base}/{edit_id}:commit",
                "Commit edit (changesNotSentForReview=false)",
                params={"changesNotSentForReview": "false"},
            )
            committed = True
            print("[play] COMMITTED AND SENT FOR REVIEW (changesNotSentForReview=false)", flush=True)
        except PlayError as exc:
            err_msg = str(exc)
            if "HTTP 400" in err_msg and "changesNotSentForReview" in err_msg:
                print(
                    "[play] Play requested changesNotSentForReview=true; retrying commit...",
                    flush=True,
                )
                api_call(
                    session,
                    "POST",
                    f"{base}/{edit_id}:commit",
                    "Commit edit (changesNotSentForReview=true)",
                    params={"changesNotSentForReview": "true"},
                )
                committed = True
                print(
                    "[play] COMMITTED WITH changesNotSentForReview=true "
                    "(submit in Publishing overview!)",
                    flush=True,
                )
            else:
                raise
    finally:
        if not committed:
            try:
                api_call(session, "DELETE", f"{base}/{edit_id}", "Discard uncommitted edit")
            except PlayError as cleanup_err:
                print(f"[play] warning: failed to discard edit {edit_id}: {cleanup_err}", file=sys.stderr)

    # Post-commit verification edit
    verify_id = api_call(session, "POST", base, "Open verification edit", json={})["id"]
    try:
        track = api_call(
            session,
            "GET",
            f"{base}/{verify_id}/tracks/{args.track}",
            f"Verify {args.track} track",
        )
        describe_tracks([track])
        ok = any(
            uploaded_code in [str(c) for c in (r.get("versionCodes") or [])]
            and r.get("status") == "completed"
            for r in (track.get("releases") or [])
        )
        if not ok:
            raise PlayError(
                f"Post-commit verification failed: versionCode {uploaded_code} "
                f"with status=completed not found on {args.track}"
            )
        print(
            f"[play] VERIFIED: {args.package_name} {args.track} -> "
            f"{args.release_name} (versionCode={uploaded_code}, status=completed)",
            flush=True,
        )
    finally:
        api_call(session, "DELETE", f"{base}/{verify_id}", "Discard verification edit")

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PlayError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
