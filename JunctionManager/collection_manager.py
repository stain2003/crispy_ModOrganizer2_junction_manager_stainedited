# SPDX-License-Identifier: MIT
"""Discover Mod boundaries without following nested reparse points."""
from pathlib import Path
import os
import stat
import uuid
from . import storage
from .collection_config import key, valid_name


def reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def entries(folder):
    # An inaccessible subtree is a failed scan, not an empty subtree.
    with os.scandir(folder) as listing:
        return [(Path(entry.path), entry.stat(follow_symlinks=False)) for entry in listing]


def scan(root, stop=None):
    root = Path(root)
    info = root.lstat()
    if reparse(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError(f'Not an ordinary source directory: {root}')
    found = {}
    pending = [root]
    while pending:
        storage.checkpoint(stop)
        folder = pending.pop()
        info = folder.lstat()
        if reparse(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError(f'Directory changed during scan: {folder}')
        children = entries(folder)
        if any(p.name.casefold() == 'meta.ini' and stat.S_ISREG(s.st_mode)
               and not reparse(s) for p, s in children):
            rel = folder.relative_to(root).as_posix()
            if any(k.casefold() == rel.casefold() for k in found):
                raise ValueError(f'Ambiguous Mod path: {folder}')
            found[rel] = folder
            continue
        pending.extend(p for p, s in children if stat.S_ISDIR(s.st_mode) and not reparse(s))
    return dict(sorted(found.items(), key=lambda item: item[0].casefold()))


def record(source, enabled=True, destination=None, owned=False):
    source = Path(source)
    destination = destination or source.name
    if not valid_name(destination):
        raise ValueError(f'Invalid Mod folder name: {destination}')
    return dict(source=str(source), destination=destination, enabled=enabled,
                owned=owned, removed=False)


def overlaps(a, b):
    a, b = Path(key(a)), Path(key(b))
    return a == b or a in b.parents or b in a.parents


def all_records(state):
    for identity, group in state['collections'].items():
        for rel, item in group['mods'].items():
            yield (identity, rel), item
    for identity, item in state['standalone'].items():
        yield (None, identity), item


def get_record(state, ref):
    group, identity = ref
    return state['standalone'][identity] if group is None else state['collections'][group]['mods'][identity]


def assert_new_source(state, source, ignore_group=None, ignore_ref=None):
    for identity, group in state['collections'].items():
        if identity != ignore_group and overlaps(source, group['source']):
            raise ValueError(f'Overlapping Collection source: {group["source"]}')
    for ref, item in all_records(state):
        if ref[0] is None and ref != ignore_ref and overlaps(source, item['source']):
            raise ValueError(f'Overlapping standalone source: {item["source"]}')


def register(state, source, discovered, enabled=True):
    assert_new_source(state, source)
    if '.' in discovered:
        identity = key(source)
        state['standalone'][identity] = record(source, enabled)
        return None
    if not discovered:
        raise ValueError(f'No Mod containing meta.ini found: {source}')
    identity = uuid.uuid4().hex
    state['collections'][identity] = dict(name=Path(source).name, source=str(source),
        removed=False, mods={rel: record(path, enabled) for rel, path in discovered.items()})
    return identity


def reconcile_members(group, discovered):
    # Match relative paths case-insensitively, but never resurrect deleted flags.
    old = {rel.casefold(): (rel, item) for rel, item in group['mods'].items()}
    for rel, path in discovered.items():
        previous = old.get(rel.casefold())
        if previous and not previous[1]['removed']:
            prior, item = previous
            if prior != rel:
                del group['mods'][prior]
            item['source'] = str(path)
            group['mods'][rel] = item
        elif previous:
            # A failed deletion must finish before a new lifecycle can begin.
            continue
        else:
            group['mods'][rel] = record(path)
    current = {rel.casefold() for rel in discovered}
    for rel, item in group['mods'].items():
        if rel.casefold() not in current:
            item['removed'] = True
