#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later

"""Build an installable calibre plugin ZIP from the public source files."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_FILES = (
    '__init__.py',
    'action.py',
    'login.js',
    'plugin-import-name-forum_watches.txt',
    'scan.js',
)


def build(destination):
    files = {name: (ROOT / 'plugin' / name).read_bytes() for name in PLUGIN_FILES}
    files['LICENSE'] = (ROOT / 'LICENSE').read_bytes()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, 'w') as archive:
        for name, contents in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, contents, compress_type=ZIP_DEFLATED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist' / 'Forum Watches.zip')
    options = parser.parse_args()
    build(options.output)
    print(options.output.resolve())


if __name__ == '__main__':
    main()
