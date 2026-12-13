# SPDX-License-Identifier: MIT
"""Reconcile desired links; never remove an unowned or changed destination."""
from collections import defaultdict
from pathlib import Path
import os
from . import storage
from .collection_config import key, valid_name
from .collection_manager import all_records, scan, reconcile_members, reparse


def destination(mods, item):
    if not valid_name(item['destination']):
        raise ValueError('Invalid destination name.')
    return Path(mods) / item['destination']


def target_key(path):
    # Windows readlink returns a substitution path with an extended prefix.
    text = os.fspath(path)
    if text.startswith('\\\\?\\UNC\\'):
        text = '\\\\' + text[8:]
    elif text.startswith('\\\\?\\') or text.startswith('\\??\\'):
        text = text[4:]
    return key(text)


def matches(path, source):
    if not storage.is_directory_link(path):
        return False
    try:
        raw = Path(os.readlink(path))
        if not raw.is_absolute():
            raw = path.parent / raw
        return target_key(raw) == target_key(source)
    except (OSError, ValueError):
        return False


def source_available(source):
    try:
        path = Path(source)
        return path.is_dir() and not reparse(path.lstat()) and key(path.resolve()) == key(path)
    except OSError:
        return False


def state_for(mods, item, unavailable=False):
    path = destination(mods, item)
    present = os.path.lexists(path)
    correct = present and matches(path, item['source'])
    if present and (not correct or not item['owned']):
        return 'Conflict' if item['enabled'] or item['owned'] else 'Disabled'
    if unavailable or not source_available(item['source']):
        return 'Unavailable'
    if item['removed'] or not item['enabled']:
        return 'Pending' if present else 'Disabled'
    return 'Ready' if correct else 'Pending'


def remove_owned(mods, item):
    path = destination(mods, item)
    if not os.path.lexists(path):
        item['owned'] = False
        return
    if not item['owned']:
        return
    if not matches(path, item['source']):
        raise ValueError(f'Conflict: destination changed; preserved {path}')
    storage.unlink_folder(path)
    item['owned'] = False


class ConfigWriteError(Exception):
    pass


def synchronize(mods, state, save, stop=None, scan_groups=None, scope=None):
    """Caller holds config lock. None scans all groups; empty set scans none.
    Scope restricts filesystem operations, but collision analysis sees all records.
    """
    mods = storage.local_folder(mods)
    persist = save
    def save(state):
        try:
            persist(state)
        except Exception as error:
            raise ConfigWriteError(str(error)) from error
    notes = []
    unavailable = set()
    errors = {}
    groups = state['collections']
    for gid, group in groups.items():
        storage.checkpoint(stop)
        if group['removed'] or (scan_groups is not None and gid not in scan_groups):
            continue
        try:
            storage.separate(Path(group['source']), mods)
            discovered = scan(group['source'], stop)
            if '.' in discovered:
                raise ValueError('Collection root is now a single Mod; re-import explicitly.')
            reconcile_members(group, discovered)
            save(state)
        except storage.Stopped:
            raise
        except (OSError, ValueError) as error:
            unavailable.add(gid)
            notes.append(f'{group["name"]}: {error}')
    def allowed(ref):
        return ref[0] not in unavailable and (scope is None or ref in scope or ref[0] in scope)
    # First release disabled/deleted claims, then create desired links.
    for ref, item in list(all_records(state)):
        storage.checkpoint(stop)
        if not allowed(ref) or not (item['removed'] or not item['enabled']):
            continue
        try:
            remove_owned(mods, item)
            if item['removed']:
                if ref[0] is None:
                    del state['standalone'][ref[1]]
                else:
                    del groups[ref[0]]['mods'][ref[1]]
                notes.append(f'Removed: {item["destination"]}')
            save(state)
        except (OSError, ValueError) as error:
            errors[ref] = str(error)
            notes.append(f'{item["destination"]}: {error}')
    for gid in list(groups):
        if groups[gid]['removed'] and not groups[gid]['mods']:
            del groups[gid]
            save(state)
    claims = defaultdict(list)
    for ref, item in all_records(state):
        if item['enabled'] and not item['removed']:
            claims[item['destination'].casefold()].append((ref, item))
    for candidates in claims.values():
        storage.checkpoint(stop)
        for ref, item in candidates:
            if not allowed(ref):
                continue
            path = destination(mods, item)
            try:
                if not source_available(item['source']):
                    continue
                if ref[0] is not None and not (Path(item['source']) / 'meta.ini').is_file():
                    continue
                storage.separate(Path(item['source']), path)
                if os.path.lexists(path):
                    if item['owned'] and matches(path, item['source']):
                        continue
                    notes.append(f'Conflict: {path.name}')
                    continue
                if len(candidates) != 1:
                    notes.append(f'Conflict: {path.name}')
                    continue
                # Persist creation intent while the destination is absent. A
                # subsequent scan can recognize an exact link after interruption.
                item['owned'] = True
                save(state)
                try:
                    storage.make_junction(item['source'], path)
                except Exception:
                    if not matches(path, item['source']):
                        item['owned'] = False
                        save(state)
                    raise
                notes.append(f'Linked: {path.name}')
            except (OSError, ValueError, RuntimeError) as error:
                errors[ref] = str(error)
                notes.append(f'{path.name}: {error}')
    return notes, unavailable, errors


def inspect(mods, state, unavailable=(), errors=None):
    errors = errors or {}
    claims = defaultdict(int)
    for _, item in all_records(state):
        if item['enabled'] and not item['removed']:
            claims[item['destination'].casefold()] += 1
    result = {}
    for ref, item in all_records(state):
        status = state_for(mods, item, ref[0] in unavailable)
        if status == 'Pending' and item['enabled'] and claims[item['destination'].casefold()] > 1:
            status = 'Conflict'
        if ref in errors:
            status = 'Conflict' if errors[ref].startswith('Conflict:') else 'Error'
        result[ref] = status
    return result
