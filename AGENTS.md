# MMD Station Project Rules

> Project root: `D:\MOD\BlenderAddonProjects\MMD-Station`. Workspace-wide rules
> live in `..\AGENTS.md`; on conflict, this file wins.

## Localization

- Blender locales `zh_HANS`, `zh_HANT`, `zh_CN` and `zh_TW` use the existing
  Chinese UI; every other locale uses the shared English catalog. Do not add
  per-locale catalogs.
- Add every new user-facing label, tooltip, enum label, status message, warning
  and error to `mmd_station/i18n/catalog.py` in the same change.
- Static RNA and layout strings may keep Chinese source msgids. Runtime-composed
  layout text goes through `i18n.iface()`; operator reports use `i18n.report()`.
- After any UI change run `python -m pytest -q tests/test_i18n_catalog.py`;
  never bypass the coverage gate by excluding a module or string. When changing
  the catalog, translation lifecycle, locale policy or UI boundary helpers, also
  run `tests/i18n_blender_smoke.py` in Blender 4.4.

## Compatibility

- Keep the product and package identity exactly `MMD Station` /
  `mmd_station`, and preserve legacy `surface_proxy.*` operators, Scene
  property names, custom properties and saved `.blend` identifiers.
- When a design or behavior change touches Blender APIs, review cross-version
  compatibility unprompted: prefer the `blender_compat.py` helpers, check API
  availability, signatures, defaults and runtime behavior, and run
  risk-appropriate regressions on the 4.4.x / 4.5 LTS / 5.2.x matrix (update it
  when supported versions change). Passing on one version proves nothing about
  the others; record untested versions and version-specific limits.

## Credentials and private endpoints

- AI translation API keys, tokens, passwords, client secrets and real service
  URLs are local-only: never put them in source, tests, fixtures, docs, logs,
  commits/tags, GitHub metadata, ZIPs or Release assets. `morph_ai_api_url` and
  `morph_ai_api_key` keep empty source defaults; users enter them only in
  Blender preferences.
- Placeholder endpoints under reserved example domains may appear only in tests.
- Before every push run `python tools/security_scan.py --ref HEAD`; never use
  `git push --no-verify`. Every clone used for pushing first runs
  `tools/install_git_hooks.ps1` (sets `core.hooksPath=.githooks`).
- `pack.ps1` runs the same scan on the selected ref or working tree, then scans
  the finished ZIP. A failed scan is a hard stop: no push, tag, upload or
  publish, and the rejected ZIP is deleted.
- If a real credential ever reaches a cloud-accessible object, remove the object
  and its history and revoke or rotate the credential before continuing release
  work.

## Development and release

- The first local change after a stable release reopens development mode
  automatically: run `tools/dev_link.ps1` so
  `%APPDATA%\Blender Foundation\Blender\4.4\scripts\addons\mmd_station` is a
  Junction to this repo's `mmd_station/`; bump `bl_info["version"]` to the next
  patch and set `_version.py` to `PRERELEASE = "dev"`. The panel and the newest
  `DEV_LOG.md` heading both read `vX.Y.(Z+1)-dev`. Bump minor/major only when
  the user asks. Never substitute copying single files into the installed
  add-on.
- At the start of each cycle, reset `RELEASE_NOTES_NEXT.md` to an English
  `## Unreleased` section; merge later work on the same feature or bug into one
  concise user-facing entry.
- Development produces no iterative ZIPs. Only a stable release sets
  `PRERELEASE = None`, packages from its exact tag and attaches that ZIP to the
  matching GitHub Release.
- Local commits are automatic after risk-appropriate validation; push, tag and
  GitHub Release require explicit user approval.
