### Releasing a new version of the add-on

The version in `plugin.video.tidb/addon.xml` is the single source of truth. Everything else in the
chain — the zip name, the `<path>` Kodi downloads, the root manifest, the download page, the README —
is generated from it by `tools/release.py`, so the only value a human types is the version itself.

1. Bump `version` in `plugin.video.tidb/addon.xml` and set `<news lang="en_GB">` to one line about
   the release. Bump `repository.tidb.repo/addon.xml` too if the repository add-on itself changed.
2. Merge to `main`. The **Release draft** workflow opens a draft release `v<version>` with GitHub's
   generated notes. (It skips silently when a release for that version already exists.)
3. Review the notes and **publish** the draft. The **Release** workflow then:
   - rebuilds `docs/plugin.video.tidb-<version>.zip` and the repository zip, with `__MACOSX/`,
     `.DS_Store` and `__pycache__` skipped;
   - rewrites `<path>` in the manifest, both download links in `README.md` and both on
     `docs/index.html`, and deletes the previous release zip;
   - rebuilds `addons.xml` and `addons.xml.md5` from the two manifests;
   - commits all of that to `main` as `chore(release): v<version>`, and attaches both archives to
     the release;
   - waits for `https://theintrodb.github.io/kodi-addon/` to serve both zips with a 200 before it
     reports success.

Kodi detects the update by fetching `addons.xml` from `main`, comparing the version there with the
one the installed add-on declares, then downloading `<datadir>` + the `<path>` of that manifest from
the Pages site — which is why `<path>`, the root manifest and the zip in `docs/` all have to be
regenerated together. `UPDATING.md` used to list that as six manual steps; each of them has been
missed at least once, and a missed `<path>` or a deleted zip is a 404 for every installed user.

### Doing it by hand

Same result, no release (useful before a merge, or to repair `main`):

```bash
python3 tools/release.py check        # list what is stale; exit 1 if anything is
python3 tools/release.py sync         # rewrite it, and drop the superseded zip
python3 tools/release.py build dist/  # just the two zips, into dist/
```

`check` runs in the test suite (`tests/test_release_tool.py`), so a version bump that arrives
without the generated files fails CI with that exact command in the message. It deliberately does
not compare the zips in `docs/`: between releases the published archive is expected to lag the tree
until the next release rebuilds it.
