# meikipop/gui/dictionary_settings.py
import copy
import logging
import threading
from typing import List, Optional

from PyQt6.QtCore import QEventLoop, QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGraphicsOpacityEffect,
                             QGroupBox, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                             QProgressDialog, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from meikipop.config.config import config, APP_NAME
from meikipop.dictionary import manager
from meikipop.dictionary.lookup import Lookup
from meikipop.dictionary.manager import DictionaryError, DictionaryInfo
from meikipop.gui.anki_settings import create_button

logger = logging.getLogger(__name__)

VISIBLE_DICTIONARIES = 6  # height of the list, more dictionaries can be scrolled


class DictionaryWorker(QObject):
    """Applies the changes in the background, because importing a dictionary can take minutes."""
    progress = pyqtSignal(str)
    finished = pyqtSignal(object)  # error message or None

    def start(self, lookup: Lookup, infos: List[DictionaryInfo]):
        def run():
            error = None
            try:
                lookup.apply_dictionaries(infos, self.progress.emit)
            except DictionaryError as e:
                error = str(e)
            except Exception:
                logger.exception("Could not apply the dictionary changes.")
                error = "An unexpected error occurred. See the log for details."
            self.finished.emit(error)

        threading.Thread(target=run, daemon=True, name="DictionaryWorker").start()


class DictionarySettings(QWidget):
    def __init__(self, lookup: Lookup):
        super().__init__()
        self._lookup = lookup
        self._saved_infos = manager.load_registry()
        self._infos = copy.deepcopy(self._saved_infos)
        self._removed_infos: List[DictionaryInfo] = []
        self.is_applying = False

        # --- Group 1: Manage Dictionaries ---
        manage_group = QGroupBox("Manage Dictionaries")
        manage_group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        manage_layout = QVBoxLayout(manage_group)

        self._list = QListWidget()
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setToolTip("The order determines the order of the results. Unchecked dictionaries are not used.")
        self._list.currentRowChanged.connect(lambda _: self._update_buttons())
        self._list.itemChanged.connect(self._on_item_changed)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)  # long names are shortened
        row_height = self._list.fontMetrics().height() + 6
        self._list.setFixedHeight(VISIBLE_DICTIONARIES * row_height + 2 * self._list.frameWidth())
        manage_layout.addWidget(self._list)

        self._add_button = create_button("+", "Add Yomitan dictionaries (.zip)")
        self._add_button.clicked.connect(lambda: self._add())
        self._remove_button = create_button("\u2212", "Remove the selected dictionary")
        self._remove_button.clicked.connect(lambda: self._remove())
        self._up_button = create_button("\u25b2", "Move the selected dictionary up")
        self._up_button.clicked.connect(lambda: self._move(-1))
        self._down_button = create_button("\u25bc", "Move the selected dictionary down")
        self._down_button.clicked.connect(lambda: self._move(1))
        self._rename_button = create_button("Rename", "Change the displayed name of the selected dictionary")
        self._rename_button.clicked.connect(lambda: self._rename())
        self._restore_button = create_button("Restore Default", "Download the default dictionary of the app again")
        self._restore_button.clicked.connect(lambda: self._restore_default())

        button_layout = QHBoxLayout()
        for button in (self._add_button, self._remove_button, self._up_button, self._down_button,
                       self._rename_button):
            button_layout.addWidget(button)
        button_layout.addStretch()
        button_layout.addWidget(self._restore_button)
        manage_layout.addLayout(button_layout)

        self._format_combo = QComboBox()
        self._format_combo.addItem("Original formatting", manager.FORMAT_HTML)
        self._format_combo.addItem("Compact text", manager.FORMAT_TEXT)
        self._format_combo.setToolTip("How the definitions of dictionaries that you add from now on are imported")
        self.manage_form_layout = QFormLayout()
        self.manage_form_layout.addRow("Import Format:", self._format_combo)
        manage_layout.addLayout(self.manage_form_layout)

        # no word wrap, because Qt reserves too much space for labels that use it
        info_label = QLabel("Changes are applied when you save.\nImporting large dictionaries can take a while.")
        opacity_effect = QGraphicsOpacityEffect(info_label)
        opacity_effect.setOpacity(0.5)
        info_label.setGraphicsEffect(opacity_effect)
        manage_layout.addWidget(info_label)

        # --- Group 2: Dictionary Behavior ---
        behavior_group = QGroupBox("Dictionary Behavior")
        self.behavior_form_layout = QFormLayout(behavior_group)
        self.combine_check = QCheckBox()
        self.combine_check.setChecked(config.combine_dictionaries)
        self.combine_check.setToolTip(
            "Shows the results of all dictionaries together\nOtherwise each dictionary gets its own tab in the popup")
        self.behavior_form_layout.addRow("Combine Dictionaries:", self.combine_check)

        self.names_check = QCheckBox()
        self.names_check.setChecked(config.display_dictionary_names)
        self.names_check.setToolTip("Shows the names of the dictionaries instead of their numbers in the popup")
        self.behavior_form_layout.addRow("Display Dictionary Names:", self.names_check)

        layout = QVBoxLayout(self)
        layout.addWidget(manage_group)
        layout.addWidget(behavior_group)
        layout.addStretch(1)

        self._refresh_list(0)

    def apply(self) -> bool:
        """Applies the changes and waits until this is done. Returns False if it failed."""
        if self._infos == self._saved_infos:
            return True

        progress_dialog = QProgressDialog("Applying changes...", "", 0, 0, self)
        progress_dialog.setCancelButton(None)
        progress_dialog.setWindowTitle(f"{APP_NAME} Dictionaries")
        progress_dialog.setWindowModality(Qt.WindowModality.WindowModal)
        progress_dialog.setMinimumDuration(0)
        progress_dialog.show()

        errors: List[Optional[str]] = []
        loop = QEventLoop()

        def on_finished(error: Optional[str]):
            errors.append(error)
            loop.quit()

        worker = DictionaryWorker()
        worker.progress.connect(progress_dialog.setLabelText)
        worker.finished.connect(on_finished)
        self.is_applying = True
        try:
            worker.start(self._lookup, self._infos)
            loop.exec()  # keeps the popup and the progress dialog responsive
        finally:
            self.is_applying = False
            progress_dialog.close()
            progress_dialog.deleteLater()

        self._refresh_list(self._list.currentRow())  # some might already be installed
        if errors[0]:
            QMessageBox.warning(self, f"{APP_NAME} Dictionaries", errors[0])
            return False
        self._saved_infos = copy.deepcopy(self._infos)
        return True

    def discard(self):
        """Has to be called if the settings are closed without saving."""
        manager.discard(self._infos + self._removed_infos)

    def _refresh_list(self, current_row: int):
        self._list.blockSignals(True)
        self._list.clear()
        for number, info in enumerate(self._infos, start=1):
            details = "will be added" if info.is_pending else f"{info.entry_count:,} entries"
            if info.revision:
                details = f"{info.revision}, {details}"
            item = QListWidgetItem(f"{number}. {info.display_name} ({details})")
            item.setToolTip(item.text())
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if info.is_enabled else Qt.CheckState.Unchecked)
            self._list.addItem(item)
        self._list.setCurrentRow(min(max(current_row, 0), len(self._infos) - 1))
        self._list.blockSignals(False)
        self._update_buttons()

    def _update_buttons(self):
        row = self._list.currentRow()
        self._remove_button.setEnabled(row >= 0)
        self._rename_button.setEnabled(row >= 0)
        self._up_button.setEnabled(row > 0)
        self._down_button.setEnabled(0 <= row < len(self._infos) - 1)
        self._restore_button.setEnabled(not any(info.is_default for info in self._infos))

    def _on_item_changed(self, item: QListWidgetItem):
        self._infos[self._list.row(item)].is_enabled = item.checkState() == Qt.CheckState.Checked

    def _add(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add Yomitan Dictionaries", "", "Yomitan dictionaries (*.zip)")
        errors = []
        for path in paths:
            try:
                info = manager.read_yomitan_info(path, self._format_combo.currentData())
            except DictionaryError as e:
                errors.append(f"{path}\n{e}")
                continue
            if any((i.title, i.revision) == (info.title, info.revision) for i in self._infos):
                errors.append(f"{path}\n'{info.title}' was already added.")
                continue
            info.name = self._get_unique_name(info.title)
            self._infos.append(info)
        if paths:
            self._refresh_list(len(self._infos) - 1)
        if errors:
            QMessageBox.warning(self, f"{APP_NAME} Dictionaries", "\n\n".join(errors))

    def _remove(self):
        row = self._list.currentRow()
        if row >= 0:
            self._removed_infos.append(self._infos.pop(row))
            self._refresh_list(row)

    def _is_name_used(self, name: str, ignored_info: Optional[DictionaryInfo] = None) -> bool:
        return any(info is not ignored_info and info.display_name.casefold() == name.casefold()
                   for info in self._infos)

    def _get_unique_name(self, title: str) -> str:
        """Returns an empty string if the title can be used as it is."""
        if not self._is_name_used(title):
            return ''
        number = 2
        while self._is_name_used(f"{title} ({number})"):
            number += 1
        return f"{title} ({number})"

    def _rename(self):
        row = self._list.currentRow()
        if row < 0:
            return
        info = self._infos[row]
        name = info.display_name
        while True:
            name, is_accepted = QInputDialog.getText(self, "Rename Dictionary", "Name:", text=name)
            if not is_accepted:
                return
            name = name.strip()
            if not name:
                error = "The name can't be empty."
            elif self._is_name_used(name, ignored_info=info):
                error = f"There is already a dictionary called '{name}'."
            else:
                break
            QMessageBox.warning(self, "Rename Dictionary", error)

        info.name = '' if name == info.title else name
        self._refresh_list(row)

    def _move(self, offset: int):
        row = self._list.currentRow()
        new_row = row + offset
        if row >= 0 and 0 <= new_row < len(self._infos):
            self._infos[row], self._infos[new_row] = self._infos[new_row], self._infos[row]
            self._refresh_list(new_row)

    def _restore_default(self):
        self._infos.insert(0, manager.create_default_info(is_download=True))
        self._refresh_list(0)
