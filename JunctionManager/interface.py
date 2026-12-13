# SPDX-License-Identifier: MIT
"""Small native Qt interface. Filesystem work runs off the UI thread."""
from pathlib import Path
import threading
import os

from PyQt6.QtCore import Qt, QThread, QTimer, QUrl, QEvent, QSize, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QIcon, QKeySequence, QShortcut, QColor, QPalette
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QTreeWidget, QTreeWidgetItem, QHeaderView, QAbstractItemView, QInputDialog,
    QFileDialog, QMessageBox, QStyledItemDelegate, QMenu, QStyle)
from . import storage, collection_manager as library, sync_manager as sync
from .collection_config import Config, key
from .localization import tr
from .help_dialog import mo2_action


class BackgroundWork(QThread):
    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action
        self.stop = threading.Event()
        self.value = None
        self.problem = None

    def run(self):
        try:
            self.value = self.action(self.stop)
        except Exception as error:
            self.problem = str(error)


class InspectPath(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        field = QLineEdit(parent)
        field.setReadOnly(True)
        return field

    def setEditorData(self, editor, index):
        editor.setText(index.data() or '')
        QTimer.singleShot(0, lambda: editor.home(False))

    def setModelData(self, editor, model, index):
        return


class FittedTable(QTreeWidget):
    """Fit columns until a user resizes them; preserve that manual choice."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(5)
        self.automatic_widths = True
        self.fitting = False
        self.header().sectionResized.connect(self.width_changed)
        self.viewport().installEventFilter(self)
        self.header().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.header().customContextMenuRequested.connect(self.header_menu)

    def width_changed(self, section, before, after):
        if not self.fitting:
            self.automatic_widths = False

    def eventFilter(self, watched, event):
        if watched is self.viewport() and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self.fit_columns)
        return super().eventFilter(watched, event)

    def fit_columns(self):
        if not self.automatic_widths: return
        available = self.viewport().width()
        self.fitting = True
        try:
            widths = [int(available * fraction) for fraction in (.28, .12, .08, .25)]
            widths.append(available - sum(widths))
            for column, width in enumerate(widths):
                self.setColumnWidth(column, max(45, width))
        finally:
            self.fitting = False

    def header_menu(self, point):
        menu = QMenu(self)
        reset = menu.addAction(tr('Fit columns to window'))
        if menu.exec(self.header().mapToGlobal(point)) == reset:
            self.automatic_widths = True
            self.fit_columns()


class FolderWindow(QWidget):
    def __init__(self, organizer, parent=None, mods_directory=None):
        super().__init__(parent)
        self.organizer = organizer
        self.mods = storage.location(mods_directory or organizer.modsPath())
        self.job = None
        self.records = []
        self.config = Config(self.mods)
        self.snapshot = None
        self.unavailable = set()
        self.errors = {}
        self.rendering = False
        self.expansion = {}
        self.config_error = None
        self.setWindowTitle('Junction Manager')
        self.setWindowIcon(QIcon(str(Path(__file__).parent / 'assets/app.svg')))
        self.resize(1040, 560)
        self.setAcceptDrops(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 6, 10, 6)
        outer.setSpacing(6)
        target_row = QHBoxLayout()
        self.target_label = QLabel()
        target_row.addWidget(self.target_label)
        target = QLineEdit(str(self.mods))
        target.setReadOnly(True)
        target.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        target_row.addWidget(target)
        outer.addLayout(target_row)
        toolbar = QHBoxLayout()
        self.actions = {}
        for text, action in [('Add folder…', self.pick_source), ('Auto Link…', self.compare), ('Refresh', self.synchronize)]:
            button = QPushButton(tr(text))
            button.clicked.connect(action)
            self.actions[text] = button
            toolbar.addWidget(button)
        self.refresh_source = None
        self.actions['Refresh'].setObjectName('action_Refresh')
        self.actions['Refresh'].setIconSize(QSize(16, 16))
        self.bind_refresh_icon()
        toolbar.addStretch()
        self.query = QLineEdit()
        self.query.setPlaceholderText('Filter names or paths')
        self.query.textChanged.connect(self.populate)
        toolbar.addWidget(self.query)
        outer.addLayout(toolbar)
        drop_hint = QLabel('Drop Mod or Collection folders here')
        self.drop_hint = drop_hint
        drop_hint.setStyleSheet('color: #888; font-size: 9pt;')
        outer.addWidget(drop_hint)
        self.rows = FittedTable(self)
        self.rows.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.rows.setMinimumHeight(340)
        self.rows.setStyleSheet('QTreeWidget::item { padding-top: 0px; padding-bottom: 0px; }')
        self.rows.setHorizontalHeaderLabels(['Collection / Mod', 'State', 'Link', 'MO2 location', 'Original folder'])
        self.rows.setUniformRowHeights(True)
        self.rows.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rows.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.rows.setAlternatingRowColors(True)
        self.rows.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.rows.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.rows.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.rows.itemDoubleClicked.connect(self.inspect_path)
        self.rows.header().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.rows.header().sectionHandleDoubleClicked.connect(self.rows.resizeColumnToContents)
        for column in (3, 4):
            self.rows.setItemDelegateForColumn(column, InspectPath(self.rows))
        self.rows.itemSelectionChanged.connect(self.enable_actions)
        self.rows.itemChanged.connect(self.toggle_item)
        self.rows.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.rows.customContextMenuRequested.connect(self.context_menu)
        outer.addWidget(self.rows, 1)
        operations = QHBoxLayout()
        for text, action in [('Open source', lambda: self.open_selected(True)),
                             ('Show in MO2 folder', lambda: self.open_selected(False)),
                             ('Relink…', self.relink), ('Remove link', self.remove)]:
            button = QPushButton(tr(text))
            button.clicked.connect(action)
            self.actions[text] = button
            operations.addWidget(button)
        operations.addStretch()
        self.cancel_button = QPushButton('Cancel operation')
        self.cancel_button.clicked.connect(self.cancel)
        self.cancel_button.hide()
        operations.addWidget(self.cancel_button)
        outer.addLayout(operations)
        self.status = QLabel()
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.key_handlers = [QShortcut(QKeySequence(key), self, activated=handler) for key, handler in (
            ('Ctrl+T', lambda: self.open_selected(False)), ('Ctrl+S', lambda: self.open_selected(True)),
            ('F5', self.synchronize), ('Delete', self.remove))]
        for shortcut in self.key_handlers:
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.reload()
        self.retranslate()
        self.rows.automatic_widths = True
        QTimer.singleShot(0, self.rows.fit_columns)

    @pyqtSlot()
    def follow_refresh_icon(self):
        symbol = self.refresh_source.icon() if self.refresh_source is not None else QIcon()
        if symbol.isNull():
            symbol = self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload)
        self.actions['Refresh'].setIcon(symbol)

    def bind_refresh_icon(self):
        source = mo2_action(self, 'action_Refresh')
        if source is not self.refresh_source:
            if self.refresh_source is not None:
                self.refresh_source.changed.disconnect(self.follow_refresh_icon)
            self.refresh_source = source
            if source is not None:
                source.changed.connect(self.follow_refresh_icon)
        self.follow_refresh_icon()

    def retranslate(self):
        self.target_label.setText(tr('MO2 mods folder'))
        for source, button in self.actions.items():
            button.setText(tr(source))
        self.query.setPlaceholderText(tr('Filter names or paths'))
        self.drop_hint.setText(tr('Drop one or more mod folders anywhere in this window'))
        self.cancel_button.setText(tr('Cancel operation'))
        self.rows.setHorizontalHeaderLabels([tr(text) for text in ('Collection / Mod', 'State', 'Link', 'MO2 location', 'Original folder')])
        if self.job is None:
            self.reload()

    def inspect_path(self, item, column):
        if column in (3, 4) and item.text(column):
            dialog = QInputDialog(self)
            dialog.setWindowTitle(tr('Original folder'))
            dialog.setLabelText(tr('Copy path'))
            dialog.setTextValue(item.text(column))
            field = dialog.findChild(QLineEdit)
            if field:
                field.setReadOnly(True)
            dialog.exec()

    def selected(self):
        return [item.data(0, Qt.ItemDataRole.UserRole) for item in self.rows.selectedItems()
                if item.data(0, Qt.ItemDataRole.UserRole) is not None]

    def enable_actions(self):
        busy, selected = self.job is not None, self.selected()
        blocked = busy or self.config_error is not None
        for text, button in self.actions.items():
            needs = text in ('Open source', 'Show in MO2 folder', 'Relink…', 'Remove link')
            button.setEnabled(not blocked and (bool(selected) if needs else True))
        self.actions['Open source'].setEnabled(not busy and bool(selected))
        self.actions['Show in MO2 folder'].setEnabled(not busy)
        self.rows.setEnabled(not blocked)
        self.actions['Relink…'].setEnabled(not blocked and len(selected) == 1
            and selected[0][0] in ('group', 'legacy', 'standalone'))

    def reload(self):
        """View only: startup, language changes and worker completion never sync."""
        if self.job is not None:
            return
        try:
            self.snapshot = self.config.load()
            self.config_error = None
            self.records = storage.discover(self.mods)
            self.populate()
        except (OSError, ValueError) as error:
            self.config_error = str(error)
            self.status.setText(str(error))
            self.enable_actions()

    def populate(self):
        if self.snapshot is None:
            return
        self.rendering = True
        self.rows.blockSignals(True)
        try:
            for i in range(self.rows.topLevelItemCount()):
                node = self.rows.topLevelItem(i)
                self.expansion[node.data(0, Qt.ItemDataRole.UserRole)] = node.isExpanded()
            self.rows.clear()
            state = self.snapshot
            statuses = sync.inspect(self.mods, state, self.unavailable, self.errors)
            query = self.query.text().casefold()
            owned = {(item['destination'].casefold(), key(item['source']))
                     for _, item in library.all_records(state) if item['owned']}
            legacy = [entry for entry in self.records
                      if (entry.destination.name.casefold(), key(entry.source)) not in owned]
            def group_node(label, ref, source, items, extras=()):
                group_match = query in (label + source).casefold()
                visible = [(ref2, item) for ref2, item in items
                           if group_match or query in (item['source'] + item['destination']).casefold()]
                visible_extra = [entry for entry in extras if group_match or query in
                                 (str(entry.source) + str(entry.destination)).casefold()]
                if query and not visible and not visible_extra and not group_match:
                    return
                ready = sum(statuses[r] == 'Ready' for r, _ in items)
                parent = QTreeWidgetItem([label, f'{ready + len(extras)}/{len(items) + len(extras)}', '', '', source])
                parent.setData(0, Qt.ItemDataRole.UserRole, ref)
                parent.setFlags(parent.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if items and not extras:
                    enabled = sum(item['enabled'] and not item['removed'] for _, item in items)
                    parent.setFlags(parent.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    parent.setCheckState(2, Qt.CheckState.Checked if enabled == len(items) else
                        Qt.CheckState.PartiallyChecked if enabled else Qt.CheckState.Unchecked)
                self.rows.addTopLevelItem(parent)
                for identity, item in visible:
                    status = statuses[identity]
                    tag = ('standalone', identity[1]) if identity[0] is None else ('member', *identity)
                    child = QTreeWidgetItem([item['destination'], tr(status), '',
                        str(self.mods / item['destination']), item['source']])
                    child.setData(0, Qt.ItemDataRole.UserRole, tag)
                    child.setFlags((child.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsEditable)
                    child.setCheckState(2, Qt.CheckState.Checked if item['enabled'] and not item['removed'] else Qt.CheckState.Unchecked)
                    if status == 'Ready':
                        child.setForeground(1, QColor('#62b985'))
                    elif status in ('Conflict', 'Error', 'Unavailable'):
                        child.setForeground(1, QColor('#d28a55'))
                    for col in (0, 3, 4):
                        child.setToolTip(col, child.text(col))
                    if identity in self.errors:
                        child.setToolTip(1, self.errors[identity])
                    parent.addChild(child)
                for entry in visible_extra:
                    child = QTreeWidgetItem([entry.destination.name, tr('Ready') if entry.available else tr('Unavailable'),
                        '', str(entry.destination), str(entry.source)])
                    child.setData(0, Qt.ItemDataRole.UserRole, ('legacy', str(entry.destination), str(entry.source)))
                    child.setFlags(child.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    child.setToolTip(4, 'Existing unmanaged link; use Remove or Relink explicitly.')
                    parent.addChild(child)
                parent.setExpanded(bool(query) or self.expansion.get(ref, True))
            for gid, group in sorted(state['collections'].items(), key=lambda pair: pair[1]['name'].casefold()):
                items = [((gid, rel), item) for rel, item in group['mods'].items()]
                group_node(group['name'], ('group', gid), group['source'], items)
            group_node(tr('Non-Collection'), ('noncollection',), '',
                [((None, ident), item) for ident, item in state['standalone'].items()], legacy)
            self.status.setText(f'{len(state["collections"])} Collections · {len(statuses)} managed Mods · '
                f'{sum(v == "Ready" for v in statuses.values())} linked · {len(legacy)} existing links')
        finally:
            self.rows.blockSignals(False)
            self.rendering = False
        self.enable_actions()

    @staticmethod
    def record_ref(tag):
        if tag[0] == 'member':
            return (tag[1], tag[2])
        if tag[0] == 'standalone':
            return (None, tag[1])
        return None

    def refs_for(self, state, tags):
        result = set()
        for tag in tags:
            if tag[0] == 'group':
                result.update((tag[1], rel) for rel in state['collections'][tag[1]]['mods'])
            elif tag[0] == 'noncollection':
                result.update((None, identity) for identity in state['standalone'])
            elif self.record_ref(tag):
                result.add(self.record_ref(tag))
        return result

    def operation(self, label, edit=None, scan_groups=(), scope=None):
        if self.job or self.config_error:
            return
        self.errors = {}
        def execute(stop):
            with self.config.transaction() as state:
                notes = []
                if edit:
                    notes = edit(state, stop) or []
                    self.config.save(state)
                result, unavailable, errors = sync.synchronize(self.mods, state, self.config.save, stop,
                    scan_groups=None if scan_groups is None else set(scan_groups), scope=scope)
                return notes + result, unavailable, errors
        def complete(value):
            notes, unavailable, self.errors = value
            self.unavailable = (self.unavailable - set(scan_groups or ())) | unavailable if scan_groups is not None else unavailable
            self.reload()
            self.changed(notes)
        self.start(label, execute, complete)

    def synchronize(self):
        self.operation(tr('Synchronizing Collections…'), scan_groups=None)

    def toggle_item(self, item, column):
        if self.rendering or self.job or self.config_error or column != 2:
            return
        tag = item.data(0, Qt.ItemDataRole.UserRole)
        if not tag or tag[0] == 'legacy':
            return
        enabled = item.checkState(2) == Qt.CheckState.Checked
        scope = self.refs_for(self.snapshot, [tag])
        def edit(state, stop):
            for ref in self.refs_for(state, [tag]):
                entry = library.get_record(state, ref)
                if not entry['removed']:
                    entry['enabled'] = enabled
        self.operation(tr('Updating links…'), edit, scope=scope)

    def context_menu(self, point):
        node = self.rows.itemAt(point)
        if not node or self.job or self.config_error:
            return
        tag = node.data(0, Qt.ItemDataRole.UserRole)
        if not tag:
            return
        self.rows.clearSelection()
        node.setSelected(True)
        menu = QMenu(self)
        actions = {}
        def add(label, callback):
            actions[menu.addAction(tr(label))] = callback
        add('Open source', lambda: self.open_selected(True))
        if tag[0] == 'group':
            add('Refresh Collection', lambda: self.operation(tr('Synchronizing Collections…'),
                scan_groups=(tag[1],), scope={tag[1]}))
            add('Rename Collection', lambda: self.rename_group(tag[1]))
            add('Relink Collection', self.relink)
            add('Remove Collection', self.remove)
        elif tag[0] in ('member', 'standalone'):
            add('Resolve Conflict…', lambda: self.resolve_conflict(tag))
            add('Show in MO2 folder', lambda: self.open_selected(False))
            if tag[0] == 'standalone':
                add('Relink…', self.relink)
            add('Remove link', self.remove)
        elif tag[0] == 'legacy':
            add('Relink…', self.relink)
            add('Remove link', self.remove)
        selected = menu.exec(self.rows.viewport().mapToGlobal(point))
        if selected in actions:
            actions[selected]()

    def rename_group(self, gid):
        name, ok = QInputDialog.getText(self, tr('Rename Collection'), tr('Collection name'),
            text=self.snapshot['collections'][gid]['name'])
        if ok and name.strip():
            def edit(state, stop):
                state['collections'][gid]['name'] = name.strip()
            self.operation(tr('Updating Collection…'), edit, scope=set())

    def resolve_conflict(self, tag):
        ref = self.record_ref(tag)
        selected = library.get_record(self.snapshot, ref)
        name = selected['destination'].casefold()
        candidates = [(r, item) for r, item in library.all_records(self.snapshot)
                      if item['destination'].casefold() == name and not item['removed']]
        if len(candidates) < 2:
            QMessageBox.information(self, tr('Resolve Conflict…'),
                tr('Inspect the destination manually. Ordinary folders and unmanaged links are never overwritten.'))
            return
        options = [item['source'] for _, item in candidates] + [tr('Disable all')]
        choice, ok = QInputDialog.getItem(self, tr('Resolve Conflict…'), tr('Choose the source to link'), options, 0, False)
        if not ok:
            return
        winner = candidates[options.index(choice)][0] if choice != options[-1] else None
        refs = {r for r, _ in candidates}
        def edit(state, stop):
            for r in refs:
                library.get_record(state, r)['enabled'] = r == winner
        self.operation(tr('Updating links…'), edit, scope=refs)

    def start(self, label, action, completed=None):
        if self.job is not None:
            return
        self.status.setText(label)
        worker = BackgroundWork(action, self)
        self.job = worker
        self.cancel_button.show()
        self.rows.setEnabled(False)
        self.enable_actions()
        def finished():
            self.job = None
            self.cancel_button.hide()
            self.rows.setEnabled(True)
            self.reload()
            if worker.problem:
                if self.mods.resolve() == storage.location(self.organizer.modsPath()).resolve():
                    self.organizer.refresh()
                self.status.setText(worker.problem)
            elif completed:
                completed(worker.value)
            elif worker.value:
                self.status.setText('\n'.join(worker.value))
            worker.deleteLater()
        worker.finished.connect(finished)
        worker.start()

    def cancel(self):
        if self.job:
            self.job.stop.set()
            self.status.setText(tr('Stopping after the current filesystem operation…'))

    def changed(self, results):
        if self.mods.resolve() == storage.location(self.organizer.modsPath()).resolve():
            self.organizer.refresh()
        self.status.setText('\n'.join(results[-6:]) if results else tr('No folders changed.'))

    def pick_source(self):
        if self.job or self.config_error: return
        chosen = QFileDialog.getExistingDirectory(self, tr('Select a Source folder'))
        if chosen:
            self.add([Path(chosen)])

    def add(self, folders):
        if self.job or self.config_error:
            return
        # Scan first; preview before any configuration or link changes.
        def scan_import(stop):
            result = []
            for folder in folders:
                storage.checkpoint(stop)
                if library.reparse(Path(folder).lstat()):
                    raise ValueError(f'Linked source folders are not imported: {folder}')
                source = storage.local_folder(folder)
                storage.separate(source, self.mods)
                discovered = library.scan(source, stop)
                if not discovered:
                    raise ValueError(f'No Mod containing meta.ini found: {source}')
                result.append((source, discovered))
            return result
        def preview(imports):
            count = sum(len(found) for _, found in imports)
            dialog = QMessageBox(self)
            dialog.setWindowTitle(tr('Import Collection'))
            dialog.setText(f'{count} Mods · {len(imports)} source folder(s)\n' +
                '\n'.join(f'{source}: {len(found)}' for source, found in imports[:12]))
            enabled = dialog.addButton(tr('Import and enable'), QMessageBox.ButtonRole.AcceptRole)
            disabled = dialog.addButton(tr('Register only'), QMessageBox.ButtonRole.ActionRole)
            dialog.addButton(QMessageBox.StandardButton.Cancel)
            dialog.exec()
            if dialog.clickedButton() not in (enabled, disabled):
                return
            activate = dialog.clickedButton() == enabled
            scope = set()
            def edit(state, stop):
                for source, found in imports:
                    storage.checkpoint(stop)
                    gid = library.register(state, source, found, activate)
                    if gid is None:
                        ref = (None, key(source))
                        scope.add(ref)
                        records = [library.get_record(state, ref)]
                    else:
                        scope.add(gid)
                        records = state['collections'][gid]['mods'].values()
                    # Explicit import adopts existing exact links only; never a different target.
                    for item in records:
                        if sync.matches(self.mods / item['destination'], item['source']):
                            item['owned'] = True
            self.operation(tr('Importing Mods…'), edit, scope=scope)
        self.start(tr('Scanning Mod folders…'), scan_import, preview)

    def compare(self):
        if self.job or self.config_error: return
        chosen = QFileDialog.getExistingDirectory(self, tr('Select the parent folder containing mods to use as Source'))
        if not chosen: return
        def confirm(result):
            matches, notes = result
            if not matches:
                self.status.setText(tr('No identical same-name mod folders found.') + '\n' + '\n'.join(notes[:4]))
                return
            names = '\n'.join(source.name for source, _ in matches[:10])
            if len(matches) > 10: names += f'\n…and {len(matches) - 10} more'
            if QMessageBox.question(self, tr('Replace duplicate copies?'),
                    tr('{count} identical mod folders found:\n\n{names}\n\nReplace these MO2 copies with junctions to the originals? Each folder is checked again before replacement.').format(count=len(matches), names=names)) != QMessageBox.StandardButton.Yes:
                return
            def apply(stop):
                results = []
                for source, destination in matches:
                    if stop.is_set():
                        results.append(tr('Stopped. Completed conversions were kept.'))
                        break
                    try:
                        results.append(storage.convert_duplicate(source, destination, stop))
                    except storage.Stopped:
                        results.append(tr('Stopped. Current folder was left unchanged.'))
                        break
                    except Exception as error:
                        results.append(f'{source.name}: {error}')
                return notes[:3] + results
            self.start(tr('Replacing verified duplicate copies…'), apply, self.changed)
        self.start(tr('Comparing folder contents…'), lambda stop: storage.find_duplicates(chosen, self.mods, stop), confirm)

    def open_selected(self, source):
        if self.job:
            return
        if not source:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.mods)))
            return
        for tag in self.selected():
            if tag[0] == 'group':
                path = Path(self.snapshot['collections'][tag[1]]['source'])
            elif tag[0] == 'legacy':
                path = Path(tag[2])
            elif self.record_ref(tag):
                path = Path(library.get_record(self.snapshot, self.record_ref(tag))['source'])
            else:
                continue
            if path.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            else:
                self.status.setText(f'Folder is unavailable: {path}')

    def relink(self):
        if self.job or self.config_error or len(self.selected()) != 1:
            return
        tag = self.selected()[0]
        if tag[0] not in ('group', 'standalone', 'legacy'):
            return
        chosen = QFileDialog.getExistingDirectory(self, tr('Select a new Source folder'))
        if not chosen:
            return
        if tag[0] == 'legacy':
            def legacy(stop):
                if not sync.matches(Path(tag[1]), tag[2]):
                    raise ValueError('Original link changed; refresh before relinking.')
                storage.change_source(Path(tag[1]), chosen)
                return ['Updated source.']
            self.start(tr('Changing source…'), legacy, self.changed)
            return
        def execute(stop):
            new = storage.local_folder(chosen)
            storage.separate(new, self.mods)
            found = library.scan(new, stop)
            with self.config.transaction() as state:
                if tag[0] == 'group':
                    gid = tag[1]
                    group = state['collections'][gid]
                    if '.' in found or not found:
                        raise ValueError('Choose a Collection containing Mods.')
                    library.assert_new_source(state, new, ignore_group=gid)
                    old = group['mods']
                    # Validate every old link before making any changes.
                    for item in old.values():
                        if item['owned'] and os.path.lexists(self.mods / item['destination']) and not sync.matches(self.mods / item['destination'], item['source']):
                            raise ValueError('A destination changed; resolve the conflict first.')
                    for item in old.values():
                        storage.checkpoint(stop)
                        sync.remove_owned(self.mods, item)
                        self.config.save(state)
                    prior = {rel.casefold(): item['enabled'] for rel, item in old.items() if not item['removed']}
                    group['source'] = str(new)
                    group['mods'] = {rel: library.record(path, prior.get(rel.casefold(), True)) for rel, path in found.items()}
                    scope = {gid}
                else:
                    ref = self.record_ref(tag)
                    if '.' not in found:
                        raise ValueError('Choose a Mod containing meta.ini.')
                    item = library.get_record(state, ref)
                    library.assert_new_source(state, new, ignore_ref=ref)
                    sync.remove_owned(self.mods, item)
                    self.config.save(state)
                    item['source'] = str(new)
                    scope = {ref}
                self.config.save(state)
                return sync.synchronize(self.mods, state, self.config.save, stop, scan_groups=set(), scope=scope)
        def complete(value):
            notes, self.unavailable, self.errors = value
            self.reload()
            self.changed(notes)
        self.start(tr('Changing source…'), execute, complete)

    def remove(self):
        if self.job or self.config_error:
            return
        tags = self.selected()
        if not tags:
            return
        if QMessageBox.question(self, tr('Remove directory links?'),
                tr('Remove selected links or Collections? Original files stay in place.')) != QMessageBox.StandardButton.Yes:
            return
        scope = self.refs_for(self.snapshot, tags)
        def edit(state, stop):
            notes = []
            for tag in tags:
                storage.checkpoint(stop)
                if tag[0] == 'group':
                    group = state['collections'][tag[1]]
                    group['removed'] = True
                    for item in group['mods'].values():
                        item['removed'] = True
                elif tag[0] == 'standalone':
                    library.get_record(state, self.record_ref(tag))['removed'] = True
                elif tag[0] == 'member':
                    library.get_record(state, self.record_ref(tag))['enabled'] = False
                elif tag[0] == 'noncollection':
                    for item in state['standalone'].values():
                        item['removed'] = True
                elif tag[0] == 'legacy':
                    path = Path(tag[1])
                    if path.parent != self.mods or not sync.matches(path, tag[2]):
                        notes.append(f'Changed link preserved: {path}')
                    else:
                        storage.unlink_folder(path)
                        notes.append(f'Removed: {path.name}')
            return notes
        self.operation(tr('Removing directory links…'), edit, scope=scope)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not self.job and not self.config_error and urls and all(url.isLocalFile() and Path(url.toLocalFile()).is_dir() for url in urls):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.job or self.config_error: return
        folders = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if folders and all(path.is_dir() for path in folders):
            event.acceptProposedAction()
            self.add(folders)

    def closeEvent(self, event):
        if self.job:
            self.cancel()
            event.ignore()
        else:
            super().closeEvent(event)
