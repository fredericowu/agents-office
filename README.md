# agents-office

The engine behind a watch-only 3D office for AI agents at work: the hub and reducer that turn run
events into a live scene, the world document and its validator, sealed push ingest
(X-Wing hybrid KEM + ChaCha20-Poly1305), and the bundled browser frontend.

Status: private, pre-release. Licensed under Apache-2.0.

```bash
pip install -e ".[test]"
pytest
```

## Layout

- `agents_office/` is the package. Modules are imported by path (`agents_office.hub`, `.world`,
  `.static`, `.scope`, `.seal`); the package root re-exports nothing, so importing `seal` never pulls in the hub.
- `agents_office/testing/` is the contract suite a consumer runs against its own `Source`, ingest auth and seed.
- `tests/` holds the engine's own tests, including the seal golden vectors and the X-Wing vectors.

## CI

`.github/workflows/test.yml` runs the suite on four GitHub-hosted platforms: `ubuntu-24.04` (Linux x64),
`ubuntu-24.04-arm` (Linux arm64), `macos-15` (macOS arm64) and `macos-15-intel` (macOS x64). Each leg asserts the
platform it ran on and installs with `--only-binary=:all:`, so a missing wheel fails instead of compiling.

## Source of truth

This repository is produced from the application that embeds it; the application vendors it back by tag.
Change it through that flow rather than editing a vendored copy.
