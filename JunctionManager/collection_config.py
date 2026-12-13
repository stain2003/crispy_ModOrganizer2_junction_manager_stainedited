# SPDX-License-Identifier: MIT
"""Versioned, per-mods-directory state. A corrupt file never authorizes writes."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import json
import os
import tempfile


def key(path):
    return os.path.normcase(os.path.abspath(path)).casefold()


def empty():
    return {'version': 1, 'collections': {}, 'standalone': {}}


def valid_name(name):
    return (isinstance(name, str) and bool(name) and name not in ('.', '..')
            and not any(c in name for c in '/\\:<>"|?*') and not any(ord(c) < 32 for c in name) and not name.endswith(('.', ' ')))


def validate(state):
    if not isinstance(state, dict) or state.get('version') != 1:
        raise ValueError('Unsupported Collection configuration version.')
    def records(items):
        if not isinstance(items, dict):
            raise ValueError('Invalid Mod records.')
        for identity, item in items.items():
            if not isinstance(identity, str) or not isinstance(item, dict):
                raise ValueError('Invalid Mod identity.')
            if not isinstance(item.get('source'), str) or not Path(item['source']).is_absolute():
                raise ValueError('Invalid source path.')
            if not valid_name(item.get('destination')):
                raise ValueError('Invalid destination name.')
            if any(type(item.get(k)) is not bool for k in ('enabled', 'owned', 'removed')):
                raise ValueError('Invalid Mod flags.')
    records(state.get('standalone'))
    groups = state.get('collections')
    if not isinstance(groups, dict):
        raise ValueError('Invalid Collection records.')
    for identity, group in groups.items():
        if not isinstance(identity, str) or not isinstance(group, dict):
            raise ValueError('Invalid Collection identity.')
        if not isinstance(group.get('name'), str) or not isinstance(group.get('source'), str):
            raise ValueError('Invalid Collection metadata.')
        if not Path(group['source']).is_absolute() or type(group.get('removed')) is not bool:
            raise ValueError('Invalid Collection source.')
        records(group.get('mods'))
        for rel, record in group['mods'].items():
            relative = Path(rel)
            if relative.is_absolute() or relative.drive or '..' in relative.parts or not relative.parts:
                raise ValueError('Invalid relative Mod path.')
            if key(Path(group['source']) / relative) != key(record['source']):
                raise ValueError('Mod source is outside its Collection.')
    return state


class Config:
    def __init__(self, mods, root=None):
        self.mods = key(mods)
        home = Path(root) if root is not None else Path(os.environ.get(
            'LOCALAPPDATA', str(Path.home() / 'AppData/Local'))) / 'JunctionManager' / 'collections'
        self.path = home / (sha256(self.mods.encode('utf-8')).hexdigest() + '.json')

    def load(self):
        try:
            with self.path.open(encoding='utf-8') as stream:
                return validate(json.load(stream))
        except FileNotFoundError:
            if self.path.with_suffix('.bak').exists():
                raise ValueError(f'Configuration missing; backup requires review: {self.path}')
            return empty()
        except (ValueError, OSError) as error:
            raise ValueError(f'Cannot read Collection configuration: {self.path}: {error}') from error

    def _atomic(self, path, data):
        fd, filename = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(filename, path)
        finally:
            if os.path.exists(filename):
                os.unlink(filename)

    def save(self, state):
        validate(state)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            previous = self.path.read_text(encoding='utf-8')
            validate(json.loads(previous))
            self._atomic(self.path.with_suffix('.bak'), previous)
        self._atomic(self.path, json.dumps(state, indent=2, ensure_ascii=False) + '\n')

    @contextmanager
    def transaction(self):
        """Fail rather than competing with a second window or MO2 process."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix('.lock').open('a+b') as stream:
            stream.seek(0, os.SEEK_END)
            if not stream.tell():
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                unlock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                unlock = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            try:
                yield self.load()
            finally:
                stream.seek(0)
                unlock()
