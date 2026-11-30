# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TheIntroDB
#
"""Unit tests for the download links Kodi users are sent to.

Nothing here starts the add-on. ``docs/`` is the GitHub Pages root, so the site and the
README both promise that a file named in them exists in the same commit — and a release
that deletes the previous zip is exactly the moment those names go stale. It has happened:
the 2.2.1 bump left ``index.html`` naming ``plugin.video.tidb-2.2.1.zip`` while ``docs/``
held 2.2.2, and the repo-zip link named a ``2.2.2`` that was never built, so both download
links on the page returned 404 and the report came back as "install from the link crashes".

Three things are pinned:

- every local ``href``/``src`` in ``docs/index.html`` is a file inside ``docs/``;
- the two archives that page offers are the ones whose versions the manifests declare, so a
  version bump without a rebuild (or a rebuild without updating the page) fails here;
- every ``theintrodb.github.io/kodi-addon/<file>`` link in ``README.md`` is one of those
  files — Option B was left naming a deleted zip once already.
"""
import os
import re
import unittest
import urllib.parse
import xml.etree.ElementTree as ElementTree

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS_DIR = os.path.join(REPO_DIR, 'docs')
INDEX_HTML = os.path.join(DOCS_DIR, 'index.html')
README = os.path.join(REPO_DIR, 'README.md')
ADDON_XML = os.path.join(REPO_DIR, 'plugin.video.tidb', 'addon.xml')
REPOSITORY_XML = os.path.join(REPO_DIR, 'repository.tidb.repo', 'addon.xml')

#: The published prefix both the Pages site and the README link through.
PAGES_BASE = 'https://theintrodb.github.io/kodi-addon/'

#: One reference out of an ``<a href>``, ``<link href>``, ``<img src>`` or ``<script src>``.
REFERENCE = re.compile(r'(?:href|src)\s*=\s*"([^"]+)"', re.IGNORECASE)

#: A download link in the README written as a full Pages URL inside a markdown link.
README_PAGES_LINK = re.compile(
    re.escape(PAGES_BASE) + r'(?P<name>[A-Za-z0-9._-]+\.zip)')


def _manifest_version(path):
    """Return the ``version`` attribute of the add-on manifest at ``path``."""
    return ElementTree.parse(path).getroot().get('version')


def _index_references():
    """Return the local (non-URL, non-anchor) references the page makes."""
    with open(INDEX_HTML, encoding='utf-8') as handle:
        candidates = REFERENCE.findall(handle.read())
    local = []
    for reference in candidates:
        target = reference.strip()
        if not target or target.startswith(('#', '/', 'data:', 'mailto:')):
            continue
        if '://' in target or target.startswith('//'):
            continue
        local.append(urllib.parse.unquote(target))
    return local


def _docs_file(name):
    """Return the path for ``name`` under ``docs/``, or None when it does not exist."""
    path = os.path.join(DOCS_DIR, name)
    return path if os.path.isfile(path) else None


class DownloadPageTest(unittest.TestCase):
    """The Pages landing page offers only files that were actually shipped."""

    def test_every_link_on_the_page_resolves(self):
        references = _index_references()
        self.assertTrue(references, 'docs/index.html names no download')
        missing = [name for name in references if _docs_file(name) is None]
        self.assertEqual(
            [], missing,
            'docs/index.html links to files that are not in docs/: %s '
            '(a deleted release zip leaves the page at a 404)' % ', '.join(missing))

    def test_the_page_stays_a_directory_listing(self):
        """Kodi's file manager parses this page as a listing, so it has to stay bare.

        It is what `https://theintrodb.github.io/kodi-addon/` answers when someone adds that
        URL as a source in Kodi and browses it. A styled page — `<html>`, `<body>`, CSS, a
        wrapper element — is still valid HTML for a browser and stops being a source that
        shows the zips, so the shape is pinned here rather than left to taste.
        """
        with open(INDEX_HTML, encoding='utf-8') as handle:
            text = handle.read()
        for forbidden in ('<style', '<script', '<body', '<html', '<div', '<table', '<ul'):
            self.assertNotIn(
                forbidden, text.lower(),
                'docs/index.html carries %s: Kodi reads this page as a directory listing and '
                'stops offering the zips when it is a styled page' % forbidden)
        links = [line.strip() for line in text.splitlines()
                 if line.strip() and not line.strip().startswith(('<!--', '<!DOCTYPE'))]
        self.assertEqual(len(links), len(_index_references()),
                         'docs/index.html has content that is not a download link')
        for line in links:
            self.assertRegex(line, r'^<a href="[^"]+">[^<]+</a>$',
                             'docs/index.html line is not a plain download link: %r' % line)

    def test_page_offers_the_version_each_manifest_declares(self):
        addon_version = _manifest_version(ADDON_XML)
        repository_version = _manifest_version(REPOSITORY_XML)
        references = _index_references()
        self.assertIn(
            'plugin.video.tidb-%s.zip' % addon_version, references,
            'docs/index.html does not offer the add-on zip for the declared version %s'
            % addon_version)
        self.assertIn(
            'repository.tidb.repo-%s.zip' % repository_version, references,
            'docs/index.html does not offer the repository zip for the declared version '
            '%s' % repository_version)

    def test_page_does_not_offer_a_superseded_addon_zip(self):
        addon_version = _manifest_version(ADDON_XML)
        superseded = [
            name for name in _index_references()
            if name.startswith('plugin.video.tidb-') and not name.endswith(
                'plugin.video.tidb-%s.zip' % addon_version)]
        self.assertEqual(
            [], superseded,
            'docs/index.html still offers %s; the add-on manifest declares %s'
            % (', '.join(superseded), addon_version))


class ReadmeDownloadLinksTest(unittest.TestCase):
    """The installation steps point at files the site serves."""

    def test_every_pages_link_in_the_readme_resolves(self):
        with open(README, encoding='utf-8') as handle:
            names = set(README_PAGES_LINK.findall(handle.read()))
        self.assertTrue(names, 'README.md links to no download on %s' % PAGES_BASE)
        missing = sorted(name for name in names if _docs_file(name) is None)
        self.assertEqual(
            [], missing,
            'README.md links to files that are not in docs/: %s' % ', '.join(missing))

    def test_readme_offers_the_current_addon_zip(self):
        with open(README, encoding='utf-8') as handle:
            names = set(README_PAGES_LINK.findall(handle.read()))
        expected = 'plugin.video.tidb-%s.zip' % _manifest_version(ADDON_XML)
        self.assertIn(
            expected, names,
            'README.md does not link the add-on zip for the declared version %s' % expected)


if __name__ == '__main__':
    unittest.main()
