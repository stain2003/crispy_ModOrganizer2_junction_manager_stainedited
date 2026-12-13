"""Core tests without MO2 or Qt; filesystem links are simulated with symlinks."""
import importlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

package = types.ModuleType('JunctionManager')
package.__path__ = [str(Path(__file__).resolve().parents[1] / 'JunctionManager')]
sys.modules['JunctionManager'] = package
library = importlib.import_module('JunctionManager.collection_manager')
config = importlib.import_module('JunctionManager.collection_config')
sync = importlib.import_module('JunctionManager.sync_manager')
storage = importlib.import_module('JunctionManager.storage')


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mods = self.root / 'mods'
        self.mods.mkdir()
        self.source = self.root / 'Collection'
        self.source.mkdir()
        self.cfg = config.Config(self.mods, self.root / 'config')
        self.state = config.empty()
        for name, replacement in (
            ('local_folder', lambda p: Path(p).resolve(strict=True)),
            ('is_directory_link', lambda p: Path(p).is_symlink()),
            ('make_junction', lambda src, dest: Path(dest).symlink_to(src, target_is_directory=True)),
            ('unlink_folder', lambda p: Path(p).unlink())):
            mock = patch.object(storage, name, replacement)
            mock.start()
            self.addCleanup(mock.stop)

    def mod(self, relative, source=None):
        folder = (source or self.source) / relative
        folder.mkdir(parents=True)
        (folder / 'meta.ini').write_text('[General]\n', encoding='utf-8')
        return folder

    def register(self):
        return library.register(self.state, self.source, library.scan(self.source))

    def run_sync(self):
        self.cfg.save(self.state)
        return sync.synchronize(self.mods, self.state, self.cfg.save)

    def test_scan_boundaries(self):
        self.mod('category/A')
        self.mod('category/A/nested')
        self.mod('B')
        self.assertEqual(set(library.scan(self.source)), {'category/A', 'B'})

    def test_toggle_delete_reappearance(self):
        path = self.mod('category/A')
        gid = self.register()
        self.run_sync()
        self.assertTrue((self.mods / 'A').is_symlink())
        item = self.state['collections'][gid]['mods']['category/A']
        item['enabled'] = False
        self.run_sync()
        self.assertFalse(os.path.lexists(self.mods / 'A'))
        self.assertFalse(self.cfg.load()['collections'][gid]['mods']['category/A']['enabled'])
        (path / 'meta.ini').unlink()
        path.rmdir()
        self.run_sync()
        self.assertEqual(self.state['collections'][gid]['mods'], {})
        self.mod('category/A')
        self.run_sync()
        self.assertTrue(self.state['collections'][gid]['mods']['category/A']['enabled'])
        self.assertTrue((self.mods / 'A').is_symlink())

    def test_deleted_source_removes_broken_link(self):
        path = self.mod('A')
        gid = self.register()
        self.run_sync()
        (path / 'meta.ini').unlink()
        path.rmdir()
        self.run_sync()
        self.assertFalse(os.path.lexists(self.mods / 'A'))
        self.assertEqual(self.state['collections'][gid]['mods'], {})

    def test_unavailable_root_preserves_link(self):
        self.mod('A')
        gid = self.register()
        self.run_sync()
        self.source.rename(self.root / 'offline')
        _, unavailable, _ = self.run_sync()
        self.assertIn(gid, unavailable)
        self.assertTrue(os.path.lexists(self.mods / 'A'))

    def test_collision_and_manual_resolution(self):
        self.mod('left/A')
        self.mod('right/A')
        gid = self.register()
        self.run_sync()
        self.assertFalse(os.path.lexists(self.mods / 'A'))
        self.assertEqual(set(sync.inspect(self.mods, self.state).values()), {'Conflict'})
        self.state['collections'][gid]['mods']['right/A']['enabled'] = False
        self.run_sync()
        self.assertTrue(sync.matches(self.mods / 'A', self.source / 'left/A'))

    def test_ordinary_folder_preserved(self):
        self.mod('A')
        self.register()
        ordinary = self.mods / 'A'
        ordinary.mkdir()
        sentinel = ordinary / 'keep.txt'
        sentinel.write_text('keep')
        self.run_sync()
        self.assertEqual(sentinel.read_text(), 'keep')
        self.assertEqual(set(sync.inspect(self.mods, self.state).values()), {'Conflict'})

    def test_retargeted_link_preserved(self):
        self.mod('A')
        gid = self.register()
        self.run_sync()
        other = self.root / 'other'
        other.mkdir()
        (self.mods / 'A').unlink()
        (self.mods / 'A').symlink_to(other, target_is_directory=True)
        self.state['collections'][gid]['mods']['A']['enabled'] = False
        self.run_sync()
        self.assertTrue(sync.matches(self.mods / 'A', other))

    def test_corrupt_configuration_fails_closed(self):
        self.cfg.save(self.state)
        self.cfg.path.write_text('{broken')
        with self.assertRaises(ValueError):
            self.cfg.load()
        with self.assertRaises(ValueError):
            self.cfg.save(self.state)

    def test_standalone_and_overlap(self):
        folder = self.mod('A')
        self.assertIsNone(library.register(self.state, folder, library.scan(folder)))
        with self.assertRaises(ValueError):
            self.register()


if __name__ == '__main__':
    unittest.main()
