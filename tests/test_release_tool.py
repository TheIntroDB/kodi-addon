# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TheIntroDB
#
"""Unit tests for ``tools/release.py``, the thing that keeps a release honest.

The release workflow runs it, but so does this suite: ``test_release_artifacts_are_in_sync``
is the gate that turns "someone bumped ``addon.xml`` and forgot ``addons.xml``" into a red
CI run instead of a Kodi client that never sees the update. Nothing here starts Kodi or
touches the network; ``docs/`` and the manifests are read from the checkout.
"""
import contextlib
import importlib.util
import io
import os
import shutil
import tempfile
import unittest
import zipfile

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELEASE_PY = os.path.join(REPO_DIR, 'tools', 'release.py')

_spec = importlib.util.spec_from_file_location('tidb_release', RELEASE_PY)
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)


class ArtifactSyncTest(unittest.TestCase):
    """``python3 tools/release.py check`` is what CI should have run."""

    def test_release_artifacts_are_in_sync(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = release.check(REPO_DIR)
        self.assertEqual(
            0, status,
            'addons.xml / addons.xml.md5 / docs/index.html / README.md do not match the '
            'versions in the add-on manifests; run: python3 tools/release.py sync')

    def test_root_manifest_carries_both_manifests(self):
        document = release.build_addons_xml(REPO_DIR).decode('utf-8')
        self.assertTrue(document.startswith(release.XML_DECLARATION))
        for family in release.ARCHIVE_FAMILIES:
            version = release.version_of(os.path.join(family, 'addon.xml'), REPO_DIR)
            self.assertIn('<addon id="%s"' % family, document)
            self.assertIn('version="%s"' % version, document)

    def test_checksum_is_the_md5_of_the_bytes_it_is_handed(self):
        # A fixed fixture with a digest worked out independently of the function under test
        # (`printf ... | md5sum`), including the trailing newline Kodi's file carries.
        manifest = (b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                    b'<addons>\n</addons>')
        self.assertEqual(b'46e63fb9d03e9b5ba6e538808a8a5d31\n', release.addons_md5(manifest))

    def test_the_shipped_checksum_describes_the_shipped_manifest(self):
        self.assertEqual(
            release.addons_md5(release._read('addons.xml', REPO_DIR)),
            release._read('addons.xml.md5', REPO_DIR))


class MissingArtifactTest(unittest.TestCase):
    """A deleted generated file must be restorable, not a traceback."""

    def setUp(self):
        self.tree = tempfile.mkdtemp(prefix='tidb-release-')
        for relative in ('plugin.video.tidb/addon.xml', 'repository.tidb.repo/addon.xml',
                         'docs/index.html', 'README.md'):
            target = os.path.join(self.tree, relative)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, 'wb') as handle:
                handle.write(release._read(relative, REPO_DIR))

    def tearDown(self):
        shutil.rmtree(self.tree, ignore_errors=True)

    def test_a_missing_root_manifest_is_planned(self):
        changes = release.planned_changes(self.tree)
        self.assertIn('addons.xml', changes)
        self.assertIn('addons.xml.md5', changes)

    def test_a_missing_checksum_is_planned(self):
        with open(os.path.join(self.tree, 'addons.xml'), 'wb') as handle:
            handle.write(release.build_addons_xml(self.tree))
        changes = release.planned_changes(self.tree)
        self.assertNotIn('addons.xml', changes)
        self.assertIn('addons.xml.md5', changes)

    def test_sync_restores_them(self):
        with contextlib.redirect_stdout(io.StringIO()):
            release.sync(self.tree)
        self.assertTrue(os.path.isfile(os.path.join(self.tree, 'addons.xml')))
        self.assertTrue(os.path.isfile(os.path.join(self.tree, 'addons.xml.md5')))
        self.assertEqual([], list(release.planned_changes(self.tree)))


class ArchiveTest(unittest.TestCase):
    """A release zip is shaped the way Kodi requires, and carries nothing else."""

    def _entries(self, family):
        archive = zipfile.ZipFile(io.BytesIO(release.build_archive(family, REPO_DIR)))
        return archive, archive.namelist()

    def test_every_entry_sits_under_the_addon_folder(self):
        for family in release.ARCHIVE_FAMILIES:
            _archive, names = self._entries(family)
            outside = [name for name in names if not name.startswith('%s/' % family)]
            self.assertEqual(
                [], outside,
                '%s zip has entries outside %s/ — Kodi takes the first path component as the '
                'add-on id and rejects the zip otherwise' % (family, family))

    def test_packaging_junk_is_not_shipped(self):
        for family in release.ARCHIVE_FAMILIES:
            _archive, names = self._entries(family)
            junk = [name for name in names
                    if '__MACOSX' in name or '__pycache__' in name
                    or name.endswith(('.DS_Store', '.pyc', '.pyo'))]
            self.assertEqual([], junk, '%s zip carries packaging junk: %s' % (family, junk))

    def test_the_addon_manifest_is_at_the_root(self):
        for family in release.ARCHIVE_FAMILIES:
            archive, _names = self._entries(family)
            self.assertIn('%s/addon.xml' % family, archive.namelist())
            manifest = archive.read('%s/addon.xml' % family).decode('utf-8')
            self.assertIn('version="%s"' % release.version_of(
                os.path.join(family, 'addon.xml'), REPO_DIR), manifest)

    def test_a_zip_can_be_built_for_the_release_version(self):
        # The archive is built from the tagged commit, whose manifest still declares the
        # previous version; the zip has to carry the version the release announces.
        current = release.version_of(os.path.join('plugin.video.tidb', 'addon.xml'), REPO_DIR)
        target = release.bump_version(current, 'minor')
        archive = zipfile.ZipFile(io.BytesIO(release.build_archive('plugin.video.tidb',
                                                                  REPO_DIR, target)))
        manifest = archive.read('plugin.video.tidb/addon.xml').decode('utf-8')
        self.assertIn('version="%s"' % target, manifest)
        self.assertIn('<path>plugin.video.tidb-%s.zip</path>' % target, manifest)
        self.assertIn('<import addon="xbmc.python" version="3.0.1"/>', manifest)
        # Everything else comes from the tree unchanged.
        self.assertEqual(
            release._read('plugin.video.tidb/resources/settings.xml', REPO_DIR),
            archive.read('plugin.video.tidb/resources/settings.xml'))

    def test_a_rebuild_is_byte_identical(self):
        for family in release.ARCHIVE_FAMILIES:
            self.assertEqual(
                release.build_archive(family, REPO_DIR),
                release.build_archive(family, REPO_DIR),
                '%s zip is not reproducible, so sync cannot tell a rebuild from a change' % family)


class VersionBumpTest(unittest.TestCase):
    """The draft release proposes a version; a human only has to approve it."""

    def test_bump_parts(self):
        self.assertEqual('2.2.3', release.bump_version('2.2.2', 'patch'))
        self.assertEqual('2.3.0', release.bump_version('2.2.2', 'minor'))
        self.assertEqual('3.0.0', release.bump_version('2.2.2', 'major'))
        self.assertEqual('1.10.0', release.bump_version('1.9.9', 'minor'))
        self.assertEqual('2.0.0', release.bump_version('1.9.9', 'major'))

    def test_conventional_commits_choose_the_part(self):
        self.assertEqual('patch', release.classify(['fix: a typo']))
        self.assertEqual('minor', release.classify(['feat: a style']))
        self.assertEqual('major', release.classify(['feat!: drop Kodi 20']))
        self.assertEqual(
            'patch', release.classify(['chore: tidy', 'docs: readme', 'ci: matrix',
                                       'test: cover it']))

    def test_the_release_commit_itself_is_not_a_reason_to_release(self):
        self.assertEqual('patch', release.classify(['chore(release): v2.2.2']))

    def test_breaking_change_in_the_body_counts(self):
        self.assertEqual('major', release.classify(['refactor: split\n\nBREAKING CHANGE: plugin id']))


class ManifestVersionTest(unittest.TestCase):
    """`sync --version` makes the release tag the source of truth."""

    MANIFEST = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<addon id="plugin.video.tidb"\n'
                '       name="TheIntroDB Kodi Addon"\n'
                '       version="2.2.2"\n'
                '       provider-name="TheIntroDB">\n'
                '    <requires>\n'
                '        <import addon="xbmc.python" version="3.0.1"/>\n'
                '    </requires>\n'
                '        <path>plugin.video.tidb-2.2.2.zip</path>\n'
                '        <news lang="en_GB">v2.2.2 - Add more translations</news>\n'
                '</addon>\n')

    def test_the_addon_version_moves(self):
        updated = release.set_manifest_version(self.MANIFEST, '2.3.0')
        self.assertIn('version="2.3.0"', updated)
        self.assertNotIn('version="2.2.2"', updated)

    def test_the_python_abi_floor_does_not(self):
        updated = release.set_manifest_version(self.MANIFEST, '2.3.0')
        self.assertIn('<import addon="xbmc.python" version="3.0.1"/>', updated)

    def test_news_is_one_line(self):
        updated = release.set_manifest_news(self.MANIFEST, 'v2.3.0 -\n  Faster\nlookups')
        self.assertIn('<news lang="en_GB">v2.3.0 - Faster lookups</news>', updated)


class ManifestPathTest(unittest.TestCase):
    """``<path>`` is the only thing that tells Kodi which zip to download."""

    def test_path_names_the_declared_archive(self):
        with open(os.path.join(REPO_DIR, 'plugin.video.tidb', 'addon.xml'),
                  encoding='utf-8') as handle:
            manifest = handle.read()
        version = release.version_of(os.path.join('plugin.video.tidb', 'addon.xml'), REPO_DIR)
        self.assertIn(
            '<path>plugin.video.tidb-%s.zip</path>' % version, manifest,
            '<path> and the version disagree: Kodi downloads <datadir> + <path>, so a bump '
            'that leaves <path> alone sends every client to the previous release')

    def test_the_rewrite_follows_the_version(self):
        text = '<addon id="plugin.video.tidb">\n    <path>plugin.video.tidb-1.0.0.zip</path>\n'
        self.assertIn('<path>plugin.video.tidb-9.9.9.zip</path>',
                      release.rewrite_manifest_path(text, '9.9.9'))

    def test_a_manifest_without_a_path_is_left_alone(self):
        text = '<addon id="repository.tidb.repo">\n</addon>'
        self.assertEqual(text, release.rewrite_manifest_path(text, '9.9.9'))


class VersionRewriteTest(unittest.TestCase):
    """The page and the README follow the manifests, not the other way round."""

    def test_superseded_versions_are_rewritten(self):
        addon = release.archive_name('plugin.video.tidb', REPO_DIR)
        repository = release.archive_name('repository.tidb.repo', REPO_DIR)
        text = ('<a href="plugin.video.tidb-0.0.1.zip">x</a>'
                '<a href="repository.tidb.repo-0.0.2.zip">y</a>')
        rewritten = release._rewrite_versions(text, REPO_DIR)
        self.assertIn(addon, rewritten)
        self.assertIn(repository, rewritten)
        self.assertNotIn('0.0.1', rewritten)

    def test_unrelated_links_are_left_alone(self):
        text = '<a href="https://github.com/TheIntroDB/kodi-addon">repo</a>'
        self.assertEqual(text, release._rewrite_versions(text, REPO_DIR))


if __name__ == '__main__':
    unittest.main()
