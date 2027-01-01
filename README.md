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

## PC Game Pass (IL2CPP) builds

The PC Game Pass edition of Wobbly Life runs IL2CPP code with BepInEx 6, so a code mod needs a separate build for it. Each code mod then has two catalog entries: `<Identifier>` for Steam and `<Identifier>-IL2CPP` for Game Pass. CWAN shows only the one that fits the player's install.

You don't write the second netkan. Release a zip named `<Identifier>-IL2CPP-<version>.zip` next to the Steam zip (WobblyCWAN.Sdk's `CwanPack` makes both). Your plugin must have a hard dependency on the toolkit, `[BepInDependency(ModdingToolkitPlugin.PluginGuid, MyPluginInfo.TOOLKIT_MIN)]`, and your netkan must depend on `ModdingToolkit`: on Game Pass the toolkit keeps modded saves away from the player's Xbox cloud saves. Once a maintainer has tested the zip on Game Pass, they add this to your netkan:

    x_cwan_il2cpp: true

or a mapping when the Game Pass entry needs different game versions or a different abstract:

    x_cwan_il2cpp:
      game_version_min: '1.2'
      game_version_max: '1.2'

The build generates the Game Pass netkan from yours: the same files and fields, the `-IL2CPP` zip, and dependencies on `BepInEx-IL2CPP`, `ModdingToolkit-IL2CPP` (0.4.10 or later) and `WobblyLife-IL2CPP`. Your `asset_match` must look like `<Name>-[0-9][^/]*\.zip$`. Run `python3 -I scripts/editions.py expand --netkan-dir NetKAN --out /tmp/out` to see the result.

A mod with no code (maps, assets, outfits) has one entry for both editions. Nothing is generated for it. If it needs a code mod, for example the toolkit, write the `any_of` over both ids yourself, with no edition dependency:

    depends:
      - any_of:
          - name: ModdingToolkit
            min_version: 0.4.9
          - name: ModdingToolkit-IL2CPP
            min_version: 0.4.10

CWAN installs whichever of the two fits the player's game. Game Pass toolkits start at 0.4.10. A plain `depends: ModdingToolkit` would hide your mod from Game Pass players.

## Changing a version that is already published

Every run makes the entry of a mod's newest release again from its `.netkan`. Texts, tags, `suggests` and game versions may change at any time. The published version keeps its `depends`, `recommends`, `conflicts`, `provides`, `replaced_by`, `install`, `install_size` and download: CWAN shows a change there as an update to the same version, and CWAN 1.36.5-cwan.13 and older offer that update again and again. The run prints a warning that starts with "Kept as published", and the change takes effect with your next release.

When a new version needs other dependencies, publish the release on GitHub first, then push the `.netkan` change right away. If the daily run gets in between, the new version is published with the old dependencies and keeps them.

If a zip is replaced under the same version, the run fails: the catalog has the old checksum, so the mod can't be installed. Put the old zip back or release a new version.

If a published entry has to change because the mod can't be installed or breaks the game, run "Inflate and publish" by hand with `allow_change` set to `<Identifier>=<version>`, for example `MapOverlay=0.3.0 MapOverlay-IL2CPP=0.3.0`. Name the Game Pass entry too. It works for that one run, which is enough. Release a new version soon after, so players with an older CWAN get rid of the repeated update.

## Delisting

A delisted mod keeps its `NetKAN/<Identifier>.netkan`, with the contents replaced by a stub, so the identifier stays taken:

```yaml
identifier: AlphaMod
status: delisted
reason: author
since: 2026-12-23
```

`reason` is `author` (the default) or `harmful`, and `since` is optional. Nothing else may be in the file except comments. The publish job then removes every version from CWAN-meta and lists the mod in CWAN-meta's `delisted.json`, and the images job removes its pictures from CWAN-media. Git history keeps all of it.

Delisting `<Identifier>` also delists its Game Pass entry `<Identifier>-IL2CPP`: you write one stub, and `delisted.json` lists both. To delist only the Game Pass entry, leave the mod's `.netkan` alone and add a stub `NetKAN/<Identifier>-IL2CPP.netkan` with `identifier: <Identifier>-IL2CPP`. Players who have a delisted mod are told, so a stub is not the way to take back an entry that was published by mistake.

A stub with a mistake in it stops both jobs before they change anything, for every mod, until it is fixed.

To delist:

1. The request comes from the account that publishes the mod. Otherwise ask for proof. A harmful mod needs no request.
2. Replace the contents of the `.netkan` with the stub, on GitHub's website or with `python3 scripts/delist.py mark <Identifier>` (add `--reason harmful` for a harmful mod). Commit to `main`.
3. Wait for "Inflate and publish" and "Publish mod images" to go green. Check that `CWAN-meta/<Identifier>/` is gone and `delisted.json` has the mod.
4. If you edited on the website, delete `media/<Identifier>/`. Clear the bot's downloaded copies: `gh cache delete --all -R Wobbly-CWAN/CWAN-NetKAN`.
5. If `mark` or the pull request check named mods that depend on it, tell their authors.
6. Reply in the issue and close it. For a harmful mod, also report it to GitHub and post a notice where players will see it, since CWAN itself may not tell them.

To relist:

1. The same account asks. After a harmful delisting, review the mod again first.
2. Restore the old file: `git log -- NetKAN/<Identifier>.netkan`, then `git checkout <commit before the stub> -- NetKAN/<Identifier>.netkan`. Do the same for `media/<Identifier>/` if it had one. Commit and push to `main`.
3. The bot publishes the newest release and its pictures.
4. Bring the older versions back from CWAN-meta's history, after step 3 is green (before that, the bot would delete them again). In an up-to-date CWAN-meta clone (`git pull` first): `git log --diff-filter=D --oneline -- <Identifier>/`, take the newest commit (listed first), then `git checkout <that commit>^ -- <Identifier>/`, commit and push. Do the same for `<Identifier>-IL2CPP/` if it had a Game Pass entry. Don't use a manual run with `releases` for this: it gives old versions today's requirements.

## Images (icon and screenshots)

A mod can have an icon and up to 5 screenshots. CWAN looks for them in this order and uses the first source that applies:

1. `media/<Identifier>/` in this repository. If this folder exists it is the whole source for that mod, and the mod's own repository is not asked. It holds `icon.png` (or `icon.jpg`, `icon.jpeg`, `icon.webp`, `icon.bmp`) and a `screenshots/` folder. Images placed directly in `media/<Identifier>/` other than the icon are ignored (the build prints a warning). If the folder has no image files but has a `links.yml`, the images are fetched from the URLs in it.
2. For mods whose `$kref` points at a `Wobbly-CWAN/<repo>` repository (and with no `media/<Identifier>/` folder): `icon.*` in the repo root and the files in its `screenshots/` folder, on the default branch.
3. Otherwise the mod has no images.

The Game Pass twin of a mod (`<Identifier>-IL2CPP`, from `x_cwan_il2cpp`) gets the same images, copied into its own folder by the build. Don't add a `media/<Identifier>-IL2CPP/` folder.

File rules:

- Icon: square and at least 128 px. It is padded to a square if it is not, and resized to a 128x128 PNG.
- Screenshots: the first 5 that convert, by file name in plain character order, are used. Name them `01-`, `02-` and so on. Each becomes a JPEG (quality 85) that fits inside 1280x720. Smaller images are not enlarged.
- PNG, JPEG, WebP and BMP work, and GIF for screenshots (first frame only). Anything else in those folders, such as a README, is ignored. Files over 25 MB and images over 40 megapixels are skipped.
- Only add images you are allowed to share. Adding them is how you agree to CWAN keeping and serving a converted copy. Images aren't covered by this repository's CC0-1.0 licence: each keeps the licence of the place it came from (see CWAN-media's [NOTICE](https://github.com/Wobbly-CWAN/CWAN-media/blob/main/NOTICE)).

`links.yml` format, for images that live elsewhere (https only, 25 MB max per file):

```yaml
icon: https://example.com/icon.png
screenshots:
  - https://example.com/one.png
  - https://example.com/two.png
```

CWAN keeps its own converted copy in [Wobbly-CWAN/CWAN-media](https://github.com/Wobbly-CWAN/CWAN-media) and serves it from GitHub Pages, so the client never loads images straight from a mod's repository.

To see what your images will look like, run `python scripts/media.py prepare <your-image-folder> <output-folder>` (needs Pillow: `pip install -r scripts/requirements.txt`). It writes an `icon.png` of up to 256 px and `screenshots/*.jpg` at quality 90, which you can commit as they are. The indexer then makes the 128 px icon and quality 85 screenshots from them. Pull requests that touch `media/**`, `NetKAN/**` or `scripts/**` also get a `media-preview` artifact with the converted images. It only holds images that are not already in CWAN-media.

Changes in a mod's own repository go live on the next daily run (04:47 UTC) or when a maintainer runs "Publish mod images" by hand. Changes under `media/` go live when the pull request is merged.

## Manual

A mod can have a manual. Set `resources.manual` in its `.netkan` to an `https://` address. CWAN shows it as a Manual link, and the website shows a Manual button on the mod's page.

If the address is a folder of Markdown pages in the mod's own GitHub repository, such as `https://github.com/<owner>/<repo>/tree/HEAD/docs`, the website also shows those pages itself, under the mod's page. The rules:

- The start page is `README.md` in that folder. Other `.md` files in the folder are the other pages. Their order is the order of the links on the start page, then by file name.
- The website reads the folder at the tag of the mod's newest release in the catalog, once a day. A manual change shows up after the next release.
- Up to 30 pages of 200 KB each, and 40 pictures of 5 MB each. Pictures must be in the folder or one folder below it (PNG, JPEG, WebP, GIF). The website serves its own resized copies.
- HTML in the pages is shown as text. Pictures from other places are left out. Links to other websites must be `https://`.
- Each page says that the mod's author wrote it, and links to the file on GitHub.

Any other address (a wiki, another website) gets the button only. Only add text and pictures you're allowed to share: adding the address is how you agree to CWAN showing a copy on the website. Delisting the mod removes it.

## Workflows

- `inflate-pr.yml` runs on pull requests that touch `NetKAN/**`.
- `inflate-publish.yml` runs daily at 04:17 UTC (to pick up new releases in mod repos), on pushes to `main` that touch `NetKAN/**`, and by hand. The manual run takes an optional `identifier` and a `releases` count (`all` to backfill history). It pushes to CWAN-meta with the SSH deploy key stored as the secret `META_DEPLOY_KEY`.
- `media-publish.yml` ("Publish mod images") runs daily at 04:47 UTC, on pushes to `main` that touch `NetKAN/**`, `media/**` or `scripts/**`, and by hand. It converts images and pushes them to CWAN-media with the SSH deploy key stored as the secret `MEDIA_DEPLOY_KEY`.
- `media-preview.yml` runs the tests and a trial image build on pull requests that touch `media/**`, `NetKAN/**` or `scripts/**`.
- The `netkan` binary comes from the latest release of [Wobbly-CWAN/CWAN](https://github.com/Wobbly-CWAN/CWAN/releases).

### The daily run can switch itself off

GitHub disables scheduled workflows in a repository after 60 days without activity. When that happens the daily publishes silently stop. Any push to the repository counts as activity. A maintainer can turn the schedule back on from the Actions tab: open "Inflate and publish" (and "Publish mod images", which has the same problem) and click "Enable workflow". This repository deliberately has no workaround, so a maintainer has to turn it back on.

## Issues

Wrong metadata, or a mod that installs badly: open an issue here. Client bugs belong in [Wobbly-CWAN/CWAN](https://github.com/Wobbly-CWAN/CWAN/issues).
