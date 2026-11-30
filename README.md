# 🌴 vaporwave-runner-9000

> *"Chill beats, audio DSP experiments, and continuous release pipelines for retro computing engines."*

A shared multi-target automated build and release scaffold for Revisited Labs apps across iOS, Android, macOS, and Windows.

## Workflows

- **iOS (`build-ios.yml`):** GitHub Actions macOS (Apple Silicon), Node 22, pnpm 12, newest Xcode, manual Apple Distribution signing, direct TestFlight / App Store Connect upload.
- **Android (`build-android.yml`):** GitHub Actions Ubuntu, Node 22, pnpm 12, Java 21, signed `.aab` bundle artifacts.
- **macOS (`build-macos-academic.yml`):** Signed and notarized `.dmg` artifacts for LogicSim Academic / Pro.
- **Windows (`build-windows.yml`):** GitHub Actions `windows-latest`, Python 3.12 + PyInstaller + Windows SDK `makeappx.exe`, verified `.msix` / `.msixbundle` (and optional portable `.zip`) artifacts.
  - Supported `target_app` values: `logisim-lite`, `logisim-pro`, `logisim-academic`, `stem-studio`, `dolce-colore-lite`, `dolce-colore-pro`.

## Usage

Trigger builds on-demand via GitHub Actions `workflow_dispatch` selecting the target project and branch.
