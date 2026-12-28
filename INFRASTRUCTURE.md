# CI Capacity Notes

Last updated: 2026-12-02. Written after the Dolce Colore 2.2.1 release builds, to answer
"do we need a cloud compute account (GCP or similar) yet?" — **no, not close.** Re-read the
thresholds at the bottom before revisiting.

## What we run today

All builds are manual `workflow_dispatch` runs from this repo; nothing is scheduled except the
artifact purge.

| Target | Runner | Typical duration |
| --- | --- | --- |
| iOS archive + TestFlight upload | `macos-latest` | ~2m50s |
| Android signed AAB | `ubuntu-latest` | ~2m10s |
| macOS signed + notarized DMG | `macos-latest` | ~8–12 min (PyInstaller + notary wait) |
| Windows MSIX / MSIXBUNDLE | `windows-latest` | ~5–8 min |

Measured on 2026-12-02 (Dolce Colore 2.2.1): Android 2m11s including a 135 MB model download, a
Python venv, the ONNX graph rewrite, Gradle, signing and the private-vault upload; iOS 2m53s
including signing, archive and the App Store Connect upload. Median across the last 15 successful
fleet runs is **~2.5 minutes**.

Artifacts go to the private vault (`ntropey/revisited-builds-private`) and iOS goes straight to
App Store Connect. Public repos get free standard runners; private repos consume Actions minutes.

## Optional self-hosted macOS runner

GitHub-hosted `macos-latest` arm64 capacity occasionally queues or fails with
`The job was not acquired by Runner of type hosted`. If that blocks a release, attach an
Apple Silicon Mac instead of waiting:

1. On the Mac, install the GitHub CLI and authenticate as an account that can administer
   `ntropey/vaporwave-runner-9000`:

   ```sh
   brew install gh
   gh auth login
   ```

2. From this repository, run:

   ```sh
   ./scripts/setup-macos-runner.sh
   ```

   The script downloads the current `actions-runner-osx-arm64` release, registers the Mac
   with the custom label `dolce-macos`, and installs it as a launchd service. Xcode must be
   installed and selected (`sudo xcode-select -s /Applications/Xcode.app`).

3. Dispatch `build-macos-dolce.yml` with `runner: dolce-macos`. The default remains
   `macos-latest`, so nothing changes unless you opt in.

The runner service survives reboots and runs as the logged-in user. Keep it on a private,
trusted Mac: do not run fork pull requests on a self-hosted runner. This repository only runs
`workflow_dispatch` builds, which is the safer pattern.

## Queue resilience (GitHub-hosted runners)

`macos-latest` (Apple Silicon) capacity is shared; busy periods can leave a job queued until
GitHub cancels it with `The job was not acquired by Runner of type hosted even after multiple
attempts` (~15 minutes, zero steps run). Two mitigations are in place:

- **Alternate runner pools:** `build-ios.yml` takes an optional `runner` input (default
  `macos-latest`). `macos-26` and `macos-15` are Apple Silicon images; `macos-26-intel` and
  `macos-15-intel` are the Intel pools. Pick an alternate when the default pool stalls.
- **Auto-retry:** `auto-retry-starved-runners.yml` listens for completed macOS workflow runs,
  checks the job annotations, and re-runs jobs cancelled specifically for runner starvation,
  up to 6 attempts per run. Normal failures and manual cancels are left alone.


## Cost sketch

- Linux 1×, Windows 2×, macOS 10× the per-minute rate.
- A 2.5-minute iOS build ≈ 25 billed minutes ≈ **$0.20**. One hundred iOS builds a month ≈ **$20**.
- The whole fleet at current release cadence is a rounding error next to engineer time.

## Why a cloud compute account is the wrong lever (for now)

- **No macOS on GCP.** iOS/macOS builds require Apple hardware; the options stay GitHub's macOS
  runners or a much more expensive Mac host (MacStadium, AWS EC2 Mac). Migrating would not touch
  the expensive line item.
- Jobs are **short and bursty**: a VM would idle most of the month.
- The CPU-heavy part (rewriting the 135 MB DDColor graph) takes **~2.5 seconds**.

## The gap this bug actually exposed: architecture coverage

The Dolce Colore muted-color bug was invisible to x86 CI: float16 tensors behave differently on
native ARM64 kernels (iOS CPU EP, WebGPU) than on x86/WASM, which silently upcast to float32. CI
built and shipped the broken graph while every local check passed.

Fixes, cheapest first:

1. **Add an `ubuntu-24.04-arm` job** that loads the packaged model through ONNX Runtime on ARM64 and
   asserts chroma standard deviation. This catches the whole class of fp16/ARM regressions at ~$0.
   (`build-macos-dolce.yml` already runs the exporter, its graph guard and the chroma runtime check on
   an ARM64 macOS runner, so desktop is covered today; mobile still relies on TestFlight / Play.)
2. **Real-device checks stay on TestFlight and Play internal testing** — that is the verification
   channel for what CI cannot emulate.
3. Only if GPU behaviour itself must be tested (not just ARM64 CPU) does a GPU runner make sense.

## Cheap wins worth doing first

- `actions/cache` the source models keyed by SHA-256, so the 135 MB (DDColor) and Demucs downloads
  happen once per runner image instead of every run.
- Keep artifacts in the private vault rather than public Actions artifacts (already the pattern;
  `purge-artifacts.yml` enforces it).

## Revisit infrastructure when any of these is true

- **More than ~200–300 builds per month** across the fleet, or macOS queue times above a few minutes.
- **GPU work in CI**: model fine-tuning, quantization sweeps, or GPU-execution tests.
- **More than ~10 GB of persistent caches** or artifacts that must survive runner recycling.
- Jobs approaching the **6-hour** limit, or a need for custom hardware (Windows ARM, Android devices).

At that point the usual answer is a **self-hosted runner** (or a GPU cloud such as Runpod/Lambda for
GPU work) — still not a general-purpose GCP compute account.

## What actually gated the 2026-12-02 release

Not compute. The iOS build archived successfully; App Store Connect rejected the upload because the
`2.2.0` train was already approved and closed, so the fix needed a new marketing version
(`2.2.1`, build 8). Store rules, not capacity, are the usual release bottleneck.
