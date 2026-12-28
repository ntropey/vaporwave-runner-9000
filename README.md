# 🌴 vaporwave-runner-9000

> *"Chill beats, audio DSP experiments, and continuous release pipelines for retro computing engines."*

A shared multi-target automated build and release scaffold for Revisited Labs apps across iOS, Android, macOS, and Windows.

## Workflows

- **iOS (`build-ios.yml`):** GitHub Actions macOS (Apple Silicon), Node 22, pnpm 12, newest Xcode, manual Apple Distribution signing, direct TestFlight / App Store Connect upload.
  - Optional `runner` input switches pools when `macos-latest` is starved: `macos-26`, `macos-15` (Apple Silicon) or `macos-26-intel`, `macos-15-intel` (Intel). Default remains `macos-latest`.
  - `gatitasing` builds the standalone Gatita Sing SwiftUI app from `ntropey/stem-studio` branch `feat/gatita-sing-v3` (project `Apps/GatitaSing/GatitaSing.xcodeproj`, scheme `App`, bundle `com.revisitedlabs.gatitasing`, Apple ID `6849903782`, SKU `Revisitedlabs-stem-gatita`). `PROV_GATITA_SING` is optional; when unset, the workflow auto-provisions the App Store profile via the App Store Connect API.
- **Android (`build-android.yml`):** GitHub Actions Ubuntu, Node 22, pnpm 12, Java 21, signed `.aab` uploaded privately to `ntropey/revisited-builds-private` (`<target_app>-android`).
- **macOS (`build-macos-academic.yml`):** Signed and notarized `.dmg` uploaded privately to `ntropey/revisited-builds-private` (`logisim-<edition>-macos`).
- **macOS Dolce Colore (`build-macos-dolce.yml`):** Signed and notarized `.dmg` for `standard` / `pro`, Apple Silicon PyInstaller bundle with the float32-compute DDColor graph and a static FFmpeg, uploaded privately to `ntropey/revisited-builds-private` (`dolce-colore-macos-<edition>`). Set `runner: dolce-macos` to use the optional self-hosted Apple Silicon Mac; the default remains GitHub-hosted `macos-latest`. See [INFRASTRUCTURE.md](INFRASTRUCTURE.md).
- **Windows (`build-windows.yml`):** GitHub Actions `windows-latest`, Python 3.12 + PyInstaller + Windows SDK `makeappx.exe`, verified `.msix` / `.msixbundle` (and optional portable `.zip`) uploaded privately to `ntropey/revisited-builds-private` (`<target_app>-windows`).
  - Supported `target_app` values: `logisim-lite`, `logisim-academic`, `stem-studio`, `dolce-colore`, `dolce-colore-lite`, `dolce-colore-pro`.
  - Dolce Colore listings are not interchangeable. `dolce-colore` / `dolce-colore-lite` builds the Free base app (`9P0WL34KS498`, identity `31647Ntropey.DolceColore-AIPhotoColorizer`, artifact `DolceColore_Standard_*`, vault release `dolce-colore-windows` or `dolce-colore-lite-windows`). `dolce-colore-pro` is maintenance-only for the hidden legacy Pro listing (`9NWKDZC9VMCN`, identity `31647Ntropey.DolceColore-PhotoColorizerProEdition`, artifact `DolceColore_Pro_*`, vault release `dolce-colore-pro-windows`). Never upload the Pro bundle to the Free base app listing. The durable Pro add-on (`9MZ7G6GTK5B3`) is configured in Partner Center, not packaged as a separate MSIX.
- **CircuitBender 1984 (`build-circuitbender-plugin.yml`):** Builds macOS AU/VST3 `.dmg` and Windows x64 VST3 `.zip`, uploaded privately to `ntropey/revisited-builds-private` (`circuitbender1984-macos`, `circuitbender1984-windows`).
- **ASC Metadata (`set-asc-metadata.yml`):** Applies the app name/subtitle and version keywords/promotional text/What's New directly through the App Store Connect API, with a dry-run mode and character-limit validation.
- **ASC Event (`set-asc-event.yml`):** Creates or updates an in-app event, uploads the 16:9 card and 9:16 details images, and can attach the event to the version review submission.
- **ASC IAP Price (`set-asc-iap-price.yml`):** Schedules a temporary sale price and the regular price that follows it for an in-app purchase.
- **ASC Gatita Sing Metadata (`set-asc-gatita-metadata.yml`):** Upserts the `1.0.0` App Store version and en-US metadata for Gatita Sing (`com.revisitedlabs.gatitasing`, Apple ID `6849903782`).
- **ASC Fleet Snapshot (`check-asc-fleet.yml`):** Queries App Store Connect silently and uploads `asc-fleet-status.json` to private vault release `asc-fleet-status` in `ntropey/revisited-builds-private` (zero app data in public logs).
- **Vault Check & Artifact Purge (`purge-artifacts.yml`):** Verifies `GH_PAT` write access to `ntropey/revisited-builds-private` and purges stray public Actions artifacts (nightly schedule or manual `dry_run` / `delete_all` dispatch).
- **Auto-Retry Starved Runner Jobs (`auto-retry-starved-runners.yml`):** When GitHub cancels a macOS job because no hosted runner was ever acquired ("The job was not acquired by Runner..."), re-runs the cancelled job automatically (up to 6 attempts per run). Real build failures and manual cancellations are left alone.

## Usage

Trigger builds on-demand via GitHub Actions `workflow_dispatch` selecting the target project and branch. Download compiled binaries from private releases in `ntropey/revisited-builds-private` (zero public Actions artifacts).

See [INFRASTRUCTURE.md](INFRASTRUCTURE.md) for measured build times, Actions cost, the ARM64 coverage gap, and when (not) to move to dedicated compute.
