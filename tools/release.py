#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 TheIntroDB
#
"""Regenerate the release artifacts Kodi reads, and check that they are in sync.

Kodi's repository client fetches two files from ``main`` -- ``addons.xml`` and its
``.md5`` -- and downloads the zip those manifests name from the Pages site, which serves
``docs/``. Every one of those has to be regenerated when the add-on version changes, and
each of them has been missed by hand at least once:

- ``addons.xml`` went a language behind ``plugin.video.tidb/addon.xml`` after a manifest
  change that did not rebuild it;
- ``docs/index.html`` named a zip the release had already deleted, and a repository zip
  version that was never built, so both download links returned 404;
- ``README.md`` option B kept pointing at a superseded zip.

The version in ``plugin.video.tidb/addon.xml`` (and ``repository.tidb.repo/addon.xml``) is
the single source of truth: nothing here invents a version number.

Usage::

    python3 tools/release.py check          # exit 1 if any manifest is stale (CI)
    python3 tools/release.py sync           # rewrite manifests, page, README and zips
    python3 tools/release.py build dist/    # only rebuild the two zips, into dist/

``check`` deliberately does not compare the zips in ``docs/``: those are rebuilt at release
time, so between releases the archive is expected to lag the tree. It checks what Kodi
resolves -- the manifests and the names the page offers -- which is what must never drift.
"""
import argparse
import hashlib
import io
import os
import re
import subprocess
import sys
import zipfile

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ADDON_DIR = 'plugin.video.tidb'
REPOSITORY_DIR = 'repository.tidb.repo'
DOCS_DIR = 'docs'
ADDONS_XML = 'addons.xml'
ADDONS_MD5 = 'addons.xml.md5'
INDEX_HTML = os.path.join(DOCS_DIR, 'index.html')
README = 'README.md'
UPDATING = 'UPDATING.md'

XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'

#: ``docs/`` files served next to the zips. Anything not matching the archive families is
#: left alone by the cleanup.
ARCHIVE_FAMILIES = (ADDON_DIR, REPOSITORY_DIR)

#: A zip a page or a README could name, whatever its version.
ARCHIVE_NAME = re.compile(r'(?P<family>%s)-(?P<version>\d+(?:\.\d+)*)\.zip'
                          % '|'.join(re.escape(family) for family in ARCHIVE_FAMILIES))

#: Packaging droppings a release zip must not carry: Kodi reads the first path component as
#: the add-on id, so a macOS ``__MACOSX/._plugin.video.tidb`` entry is noise at best.
JUNK_DIRS = {'__MACOSX', '__pycache__'}
JUNK_FILES = {'.DS_Store'}
JUNK_SUFFIXES = ('.pyc', '.pyo')

#: A fixed timestamp keeps a rebuild byte-identical, so ``sync`` can tell a real change from
#: a new one. Kodi does not read the zip's dates.
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


def version_of(manifest, tree=REPO_DIR):
    """Return the ``version`` attribute of the addon manifest at ``tree/manifest``."""
    path = os.path.join(tree, manifest)
    with open(path, encoding='utf-8') as handle:
        return re.search(r'^\s*version="([^"]+)"', handle.read(), re.MULTILINE).group(1)


def set_manifest_version(text, version):
    """Return ``text`` with the add-on's own ``version`` attribute set to ``version``.

    Only the opening ``<addon ...>`` tag is touched: the manifest also carries
    ``<import addon="xbmc.python" version="3.0.1"/>``, which is Kodi's Python ABI floor and
    must never move with the add-on's version.
    """
    pattern = re.compile(r'(<addon\b[^>]*?\bversion=")([^"]+)(")', re.DOTALL)
    if not pattern.search(text):
        return text
    return pattern.sub(lambda match: '%s%s%s' % (match.group(1), version, match.group(3)),
                       text, count=1)


def set_manifest_news(text, news):
    """Return ``text`` with the ``<news>`` line replaced by ``news`` (single line)."""
    if not news:
        return text
    cleaned = ' '.join(news.split())[:120]
    if not re.search(r'<news[^>]*>[^<]*</news>', text):
        return text
    return re.sub(r'(<news[^>]*>)[^<]*(</news>)',
                  lambda match: '%s%s%s' % (match.group(1), cleaned, match.group(2)),
                  text, count=1)


def manifest_block(directory, tree=REPO_DIR, text=None):
    """Return one ``<addon>`` block: the manifest minus its XML declaration.

    The block keeps a single trailing newline and nothing else, so the root manifest reads
    the same way the hand-built copies always did -- one add-on block per line start. Pass
    ``text`` to build the block from content that is not on disk yet (an unsaved ``<path>``
    rewrite), which is what keeps ``check`` honest: it compares what *would* be written.
    """
    if text is None:
        text = _text(os.path.join(directory, 'addon.xml'), tree)
    if text.lstrip().startswith(XML_DECLARATION):
        text = text.lstrip()[len(XML_DECLARATION):]
    return text.strip('\n') + '\n'


def build_addons_xml(tree=REPO_DIR, plugin_text=None):
    """Return the root manifest Kodi's repo client fetches, as bytes.

    ``addons.xml`` is the XML declaration, ``<addons>``, and the repository and plugin
    manifests verbatim -- no trailing newline, which is how every previous hand-built copy
    was written.
    """
    document = '%s\n<addons>\n%s%s</addons>' % (
        XML_DECLARATION,
        manifest_block(REPOSITORY_DIR, tree),
        manifest_block(ADDON_DIR, tree, plugin_text))
    return document.encode('utf-8')


def rewrite_manifest_path(text, version):
    """Point the manifest's ``<path>`` at the archive this version ships.

    Kodi downloads ``<datadir>`` + the ``<path>`` of the manifest it just fetched from
    ``addons.xml``. Nothing else in the chain reads the version to find the file, so a bump
    that leaves ``<path>`` alone sends every client to the previous release's zip -- which
    the release deletes. That is a silent 404 for every installed user.
    """
    expected = '<path>%s-%s.zip</path>' % (ADDON_DIR, version)
    if not re.search(r'<path>[^<]*</path>', text):
        return text
    return re.sub(r'<path>[^<]*</path>', lambda _match: expected, text, count=1)


def addons_md5(content):
    """Return the ``addons.xml.md5`` Kodi compares against, as bytes."""
    return ('%s\n' % hashlib.md5(content).hexdigest()).encode('ascii')


#: A commit that ships nothing to the user, or that is the release itself.
NOT_SHIPPING = re.compile(r'^(chore\(release\)|chore: release|docs|test|tests|ci|style)'
                          r'(\([^)]*\))?:', re.IGNORECASE)
BREAKING = re.compile(r'(^\w+(\([^)]*\))?!:|^BREAKING[ -]CHANGE)', re.IGNORECASE | re.MULTILINE)
FEATURE = re.compile(r'^feat(\([^)]*\))?:', re.IGNORECASE | re.MULTILINE)


def bump_version(version, part):
    """Return ``version`` raised by ``part`` (``major``, ``minor`` or ``patch``)."""
    numbers = [int(piece) for piece in re.findall(r'\d+', version)[:3]]
    numbers += [0] * (3 - len(numbers))
    index = {'major': 0, 'minor': 1, 'patch': 2}[part]
    numbers[index] += 1
    for below in range(index + 1, 3):
        numbers[below] = 0
    return '.'.join(str(number) for number in numbers)


def classify(commits):
    """Return the smallest version part a list of commit subjects justifies."""
    shipping = [subject for subject in commits if not NOT_SHIPPING.match(subject.strip())]
    if any(BREAKING.search(subject) for subject in shipping):
        return 'major'
    if any(FEATURE.search(subject) for subject in shipping):
        return 'minor'
    return 'patch'


def _git(arguments, tree):
    """Return the stdout of a git command, or "" when git refuses."""
    result = subprocess.run(['git', '-C', tree] + arguments,
                            capture_output=True, text=True, check=False)
    return result.stdout if result.returncode == 0 else ''


def shipping_commits(tree=REPO_DIR, ref=None):
    """Return the commit messages since ``ref`` that touch either add-on folder."""
    revision = '%s..HEAD' % ref if ref else 'HEAD'
    log = _git(['log', '--format=%B%x00', revision, '--', ADDON_DIR, REPOSITORY_DIR], tree)
    return [message.strip() for message in log.split('\0') if message.strip()]


def last_tag(tree=REPO_DIR):
    """Return the most recent ``v*`` tag, or "" when the clone has none."""
    return _git(['describe', '--tags', '--abbrev=0', '--match', 'v*'], tree).strip()


def next_version(tree=REPO_DIR, ref=None, bump=None):
    """Return the version a release drafted now would carry, or None when nothing shipped.

    The tag names the release, so this proposes the number that draft would carry: the
    commits since the last tag decide between patch, minor and major, and a human can still
    edit the tag before publishing.
    """
    if ref is None:
        ref = last_tag(tree)
    commits = shipping_commits(tree, ref)
    if not any(not NOT_SHIPPING.match(message.splitlines()[0]) for message in commits):
        return None
    base = ref.lstrip('v') if re.fullmatch(r'v?\d+(\.\d+)*', ref or '') else \
        version_of(os.path.join(ADDON_DIR, 'addon.xml'), tree)
    return bump_version(base, bump or classify([message.splitlines()[0] for message in commits]))


def _archive_entries(source_dir, tree=REPO_DIR, version=None):
    """Yield ``(name, data)`` for every entry in ``source_dir``, junk skipped, in zip order.

    Directory entries are written too: Kodi does not need them, but the hand-built zips
    carried them and their absence is the only difference a rebuild would otherwise show
    in a ``zipinfo`` comparison.
    """
    root_name = os.path.basename(source_dir.rstrip(os.sep))
    base = os.path.join(tree, source_dir)
    entries = [('%s/' % root_name, None)]
    for current, directories, files in os.walk(base):
        directories[:] = sorted(name for name in directories if name not in JUNK_DIRS)
        for name in directories:
            relative = os.path.relpath(os.path.join(current, name), base).replace(os.sep, '/')
            entries.append(('%s/%s/' % (root_name, relative), None))
        for name in sorted(files):
            if name in JUNK_FILES or name.endswith(JUNK_SUFFIXES):
                continue
            path = os.path.join(current, name)
            relative = os.path.relpath(path, base).replace(os.sep, '/')
            with open(path, 'rb') as handle:
                data = handle.read()
            # The zip is built from a published tag, whose manifest still declares the
            # previous version: rewrite it in here, so the manifest inside the archive is
            # the one the release announces (and the one <path> points at).
            if version and source_dir == ADDON_DIR and relative == 'addon.xml':
                data = rewrite_manifest_path(
                    set_manifest_version(data.decode('utf-8'), version), version).encode('utf-8')
            entries.append(('%s/%s' % (root_name, relative), data))
    return entries


def build_archive(directory, tree=REPO_DIR, version=None):
    """Return the release zip for one add-on folder as bytes.

    The add-on folder itself is the top-level entry, which is what Kodi requires: it takes
    the first path component as the add-on id. A zip of the source tree -- the mistake that
    produces "invalid structure" -- has no such folder at the root.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in _archive_entries(directory, tree, version):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIMESTAMP)
            if data is None:
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = (0o40755 << 16) | 0x10
                archive.writestr(info, b'')
                continue
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def archive_name(directory, tree=REPO_DIR, version=None):
    """Return ``<add-on>-<version>.zip`` for an add-on folder.

    ``version`` overrides the add-on's own version, which is how a release under way names
    files before the manifest that declares the new version has been written.
    """
    if version and directory == ADDON_DIR:
        return '%s-%s.zip' % (directory, version)
    return '%s-%s.zip' % (directory, version_of(os.path.join(directory, 'addon.xml'), tree))


def _rewrite_versions(text, tree=REPO_DIR, version=None):
    """Point every archive name in ``text`` at the version the manifests declare."""
    current = {family: archive_name(family, tree, version) for family in ARCHIVE_FAMILIES}

    def replace(match):
        return current[match.group('family')]

    return ARCHIVE_NAME.sub(replace, text)


def _read(path, tree=REPO_DIR):
    with open(os.path.join(tree, path), 'rb') as handle:
        return handle.read()


def _read_or_none(path, tree=REPO_DIR):
    """Return the file's bytes, or None when it does not exist.

    A generated file that was deleted is drift, not a reason to raise: ``sync`` has to be
    able to put ``addons.xml`` back, which is the state a botched merge leaves behind.
    """
    if not os.path.isfile(os.path.join(tree, path)):
        return None
    return _read(path, tree)


def _text(path, tree=REPO_DIR):
    return _read(path, tree).decode('utf-8')


def planned_changes(tree=REPO_DIR, version=None, news=None):
    """Return ``{relative path: bytes}`` for every text artifact that is out of date.

    Order matters twice over: the plugin manifest is corrected first (its ``<path>`` names
    the archive), and ``addons.xml`` is built from that correction rather than from the file
    on disk, so a single ``sync`` produces a consistent set instead of a second one that
    fixes the first.

    ``version`` makes the release tag authoritative: the manifest is rewritten to it before
    anything is derived, so a release is published, not hand-edited. ``news`` replaces the
    one-line ``<news>`` the add-on manager shows.
    """
    changes = {}

    plugin_manifest = os.path.join(ADDON_DIR, 'addon.xml')
    manifest = _text(plugin_manifest, tree)
    if version:
        manifest = set_manifest_version(manifest, version)
    manifest = set_manifest_news(manifest, news)
    corrected = rewrite_manifest_path(manifest, version or version_of(plugin_manifest, tree))
    if corrected != manifest:
        changes[plugin_manifest] = corrected.encode('utf-8')

    addons_xml = build_addons_xml(tree, corrected)
    if _read_or_none(ADDONS_XML, tree) != addons_xml:
        changes[ADDONS_XML] = addons_xml
    manifest_md5 = addons_md5(addons_xml)
    if _read_or_none(ADDONS_MD5, tree) != manifest_md5:
        changes[ADDONS_MD5] = manifest_md5

    for path in (INDEX_HTML, README):
        current = _text(path, tree)
        rewritten = _rewrite_versions(current, tree, version)
        if rewritten != current:
            changes[path] = rewritten.encode('utf-8')

    return changes


def planned_archives(tree=REPO_DIR, archives_from=None):
    """Return ``{docs path: bytes}`` for the release zips that are out of date.

    Read from the tree as it lies, so this runs *after* ``planned_changes`` has been written:
    the manifest inside the zip has to be the corrected one.

    ``archives_from`` takes a zip that was already built elsewhere -- the release workflow
    builds them from the published *tag*, while the manifests are committed on top of
    ``main`` -- but only when its file name matches the version the tree now declares, so a
    stale prebuilt archive can never be written under a newer name.
    """
    changes = {}
    for family in ARCHIVE_FAMILIES:
        relative = os.path.join(DOCS_DIR, archive_name(family, tree))
        prebuilt = os.path.join(archives_from, os.path.basename(relative)) if archives_from else None
        if prebuilt and os.path.isfile(prebuilt):
            archive = _read(os.path.basename(relative), archives_from)
        else:
            archive = build_archive(family, tree)
        if _read_or_none(relative, tree) != archive:
            changes[relative] = archive
    return changes


def superseded_archives(tree=REPO_DIR):
    """Return the archives in ``docs/`` the current versions have replaced."""
    stale = []
    docs = os.path.join(tree, DOCS_DIR)
    keep = {archive_name(family, tree) for family in ARCHIVE_FAMILIES}
    for name in sorted(os.listdir(docs)):
        match = ARCHIVE_NAME.fullmatch(name)
        if match and name not in keep:
            stale.append(os.path.join(DOCS_DIR, name))
    return stale


def _write(target, content, shown):
    """Write one artifact, creating its directory, and say so."""
    directory = os.path.dirname(target)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with open(target, 'wb') as handle:
        handle.write(content)
    print('updated  %s' % shown)


def sync(tree=REPO_DIR, version=None, news=None, archives_from=None):
    """Rewrite every artifact that drifted, and remove superseded archives."""
    changes = planned_changes(tree, version, news)
    for path, content in sorted(changes.items()):
        _write(os.path.join(tree, path), content, path)
    # Only now: a release zip carries the manifest that was just written.
    archives = planned_archives(tree, archives_from)
    for path, content in sorted(archives.items()):
        _write(os.path.join(tree, path), content, path)
    removed = superseded_archives(tree)
    for path in removed:
        os.remove(os.path.join(tree, path))
        print('removed  %s' % path)
    if not changes and not archives and not removed:
        print('already in sync')
    return changes, archives, removed


def check(tree=REPO_DIR):
    """Report every stale artifact; return 1 when there is one."""
    drift = sorted(planned_changes(tree))
    if not drift:
        print('release artifacts are in sync')
        return 0
    print('release artifacts are out of date:', file=sys.stderr)
    for path in drift:
        print('  %s' % path, file=sys.stderr)
    print('\nRun: python3 tools/release.py sync', file=sys.stderr)
    return 1


def build_all(out_dir, tree=REPO_DIR, version=None):
    """Write both release zips into ``out_dir`` and return their paths.

    ``version`` names the add-on archive for a version the tree does not declare yet and
    stamps that version into the manifest inside it, so a zip built from a published tag is
    the release's archive rather than the previous release's.
    """
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    written = []
    for family in ARCHIVE_FAMILIES:
        path = os.path.join(out_dir, archive_name(family, tree, version))
        with open(path, 'wb') as handle:
            handle.write(build_archive(family, tree, version))
        print('built    %s' % path)
        written.append(path)
    return written


def main(argv=None):
    """Parse the command line and run one subcommand."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--tree', default=REPO_DIR, help='repository root (default: this repo)')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('check', help='exit 1 when a manifest, page or README is stale')
    version = commands.add_parser('version', help="print the add-on version Kodi will see")
    version.add_argument('--family', default=ADDON_DIR,
                         choices=[ADDON_DIR, REPOSITORY_DIR],
                         help='which manifest to read (default: the add-on)')
    sync_cmd = commands.add_parser('sync', help='rewrite stale artifacts and drop superseded zips')
    sync_cmd.add_argument('--version', help="set the add-on version before deriving (a release tag)")
    sync_cmd.add_argument('--news', help='one line for <news>, what the add-on manager shows')
    sync_cmd.add_argument('--archives-from',
                          help='directory of zips built elsewhere to publish instead of rebuilding')
    next_cmd = commands.add_parser('next', help='print the version a draft release would carry')
    next_cmd.add_argument('--since', help='base the bump on this tag (default: the latest v* tag)')
    next_cmd.add_argument('--bump', choices=['major', 'minor', 'patch'],
                          help='force the part instead of reading it from the commits')
    build = commands.add_parser('build', help='rebuild the two release zips only')
    build.add_argument('out_dir', help='directory to write the zips into')
    build.add_argument('--version', help='stamp this version into the add-on manifest and name')
    arguments = parser.parse_args(argv)

    if arguments.command == 'check':
        return check(arguments.tree)
    if arguments.command == 'next':
        proposed = next_version(arguments.tree, arguments.since, arguments.bump)
        if proposed is None:
            print('nothing to release since %s'
                  % (arguments.since or last_tag(arguments.tree) or 'the beginning'),
                  file=sys.stderr)
            return 3
        print(proposed)
        return 0
    if arguments.command == 'version':
        print(version_of(os.path.join(arguments.family, 'addon.xml'), arguments.tree))
        return 0
    if arguments.command == 'sync':
        sync(arguments.tree, arguments.version, arguments.news, arguments.archives_from)
        return 0
    build_all(arguments.out_dir, arguments.tree, arguments.version)
    return 0


if __name__ == '__main__':
    sys.exit(main())
