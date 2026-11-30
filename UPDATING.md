### Releasing a new version of the add-on

One action: publish the draft release. Nothing is bumped by hand — no version in any file.

1. Merge whatever is going in. The **Release draft** workflow then opens a draft release whose tag is
   the next version, worked out from the commits since the last tag: `feat:` → minor, a `!` or
   `BREAKING CHANGE` → major, anything else that touches the add-on → patch. If a draft already
   exists, or nothing since the last tag touched `plugin.video.tidb/`, it does nothing.
2. Review it. The tag is what names the release, so edit it here if the proposal is not what you
   want (e.g. promoting a patch to a minor for a big translation drop). Edit the notes; the first
   line of the body that is not a heading becomes the `<news>` line the add-on manager shows.
3. **Publish.** The **Release** workflow works from two trees, which is deliberate:

   - **the archives are built from the tagged commit** — `plugin.video.tidb-<version>.zip` is the
     code the tag identifies, even if `main` has moved on since the draft was opened, and the
     manifest inside it is stamped with the new version;
   - **the manifests, page and README are regenerated on top of current `main`**: the tag's version
     goes into `plugin.video.tidb/addon.xml`, plus `<path>`, `<news>`, `docs/index.html` and
     `README.md`; `addons.xml` and `addons.xml.md5` are rebuilt from the manifests; the superseded
     zip is deleted and the new archive takes its place in `docs/`.

   Then it runs the test suite, commits all of that to `main` as `chore(release): v<version>`, asks
   GitHub Pages for a build (a push made with `GITHUB_TOKEN` does not start one by itself), attaches
   both archives to the release, and finally polls `https://theintrodb.github.io/kodi-addon/` until
   both zips answer 200 (up to 6 minutes). A commit that landed on `main` after the tag is preserved:
   only the files listed above are written.

   A tag older than the published version is refused: Kodi compares versions numerically, so a
   backwards tag strands every client. Re-running it for the same tag is safe (everything is
   idempotent) — that is the repair path after a Pages hiccup.

Kodi detects the update by fetching `addons.xml` from `main`, comparing the version there with the
one the installed add-on declares, then downloading `<datadir>` + the `<path>` of that manifest from
the Pages site. That is why `<path>`, the root manifest and the zip in `docs/` are generated
together: a `<path>` left at the previous version, or a deleted zip that the page still offers, is a
404 for every installed user, and the add-on manager shows nothing at all.

### Doing it by hand

Same result, no release (useful before a merge, or to repair `main`):

```bash
python3 tools/release.py check                       # list what is stale; exit 1 if anything is
python3 tools/release.py sync                        # rewrite it, and drop the superseded zip
python3 tools/release.py sync --version 2.4.0        # ...including the manifest version (a tag)
python3 tools/release.py next                        # the version a draft would propose
python3 tools/release.py build dist/                 # just the two zips, into dist/
```

`check` runs in the test suite (`tests/test_release_tool.py`), so a manifest edited without the
accompanying artifacts fails CI with that exact command in the message. It deliberately does not
compare the zips in `docs/`: between releases the published archive lags the tree until the next
release rebuilds it.
