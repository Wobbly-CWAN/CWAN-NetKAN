# CWAN-NetKAN

This repository holds the NetKAN specs behind the Wobbly Life mod catalog (CWAN, built on CKAN). A bot reads each spec, looks up the mod's latest release, and writes the generated `.ckan` file into [CWAN-meta](https://github.com/Wobbly-CWAN/CWAN-meta). The format is the one in the [CKAN spec](https://github.com/KSP-CKAN/CKAN/blob/master/Spec.md), including the `x_netkan_*` fields at the end.

Everything here is CC0-1.0. Anything you submit must be too.

## Submitting a mod

1. Release your mod on GitHub (or SpaceDock, or any URL) as a zip.
2. Add `NetKAN/<Identifier>.netkan` in a pull request. YAML or JSON both work. The identifier must be unique and match the file name.
3. CI inflates the file and validates the result. The inflated `.ckan` is attached to the run as an artifact, so you can check where each file lands.
4. After merge, the publish job runs straight away. New releases of the mod are picked up by the daily run.

Install locations that work for Wobbly Life: `GameRoot`, `BepInEx/plugins` and `BepInEx/patchers`. Use `game_version: any` unless you know the mod breaks on some builds, in which case use `game_version_min` and `game_version_max` (four-part versions such as `1.2.0.0` are fine).

Example, for a mod released from GitHub (not added yet, since ModdingToolkit has no release):

```yaml
# NetKAN/ModdingToolkit.netkan
# identifier: ModdingToolkit
# name: ModdingToolkit
# abstract: Base library for Wobbly Life mods
# license: LGPL-3.0
# game_version: any
# $kref: '#/ckan/github/Wobbly-CWAN/ModdingToolkit'
# x_netkan_github:
#   prereleases: false
# x_netkan_version_edit:
#   find: '^v'
#   replace: ''
#   strict: false
# depends:
#   - name: BepInEx
# recommends:
#   - name: BepInEx-ConfigurationManager
# install:
#   - find: ModdingToolkit
#     install_to: BepInEx/plugins
```

## Workflows

- `inflate-pr.yml` runs on pull requests that touch `NetKAN/**`.
- `inflate-publish.yml` runs daily at 04:17 UTC (to pick up new releases in mod repos), on pushes to `main` that touch `NetKAN/**`, and by hand. The manual run takes an optional `identifier` and a `releases` count (`all` to backfill history). It pushes to CWAN-meta with the SSH deploy key stored as the secret `META_DEPLOY_KEY`.
- The `netkan` binary comes from the latest release of [Wobbly-CWAN/CWAN](https://github.com/Wobbly-CWAN/CWAN/releases).

### The daily run can switch itself off

GitHub disables scheduled workflows in a repository after 60 days without activity. When that happens the daily publish silently stops. Any push to the repository counts as activity. A maintainer can turn the schedule back on from the Actions tab: open "Inflate and publish" and click "Enable workflow". Nothing in this repo works around this on purpose.

## Issues

Wrong metadata, or a mod that installs badly: open an issue here. Client bugs belong in [Wobbly-CWAN/CWAN](https://github.com/Wobbly-CWAN/CWAN/issues).
