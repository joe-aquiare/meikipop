# meikipop/gui/anki_settings.py
import logging
import threading
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QSizePolicy, QToolButton,
                             QVBoxLayout, QWidget)

from meikipop.config.config import config
from meikipop.dictionary import anki

logger = logging.getLogger(__name__)

BUTTON_MIN_WIDTH = 26


def create_button(text: str, tooltip: str) -> QToolButton:
    """Creates a button that is exactly as high as a dropdown."""
    combo = QComboBox()
    combo.ensurePolished()

    button = QToolButton()
    button.setText(text)
    button.setToolTip(tooltip)
    button.setFixedHeight(combo.sizeHint().height())
    button.setMinimumWidth(BUTTON_MIN_WIDTH)
    return button


class AnkiLoader(QObject):
    """Talks to anki in the background to not block the gui. Emits None instead of the result if that fails."""
    decks_loaded = pyqtSignal(object)
    fields_loaded = pyqtSignal(str, object)

    def load_decks(self):
        self._run(anki.get_deck_names, self.decks_loaded.emit)

    def load_fields(self, deck: str):
        self._run(lambda: anki.get_field_names(deck), lambda fields: self.fields_loaded.emit(deck, fields))

    @staticmethod
    def _run(load, emit):
        def run():
            try:
                result = load()
            except anki.AnkiError as e:
                logger.info(e)
                result = None
            try:
                emit(result)
            except RuntimeError:
                pass  # the settings got closed in the meantime

        threading.Thread(target=run, daemon=True, name="AnkiLoader").start()


class NoWheelComboBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()  # scrolls the tab instead of changing the value by accident


class AnkiDeckRow(QWidget):
    deck_changed = pyqtSignal(str)
    remove_clicked = pyqtSignal()

    def __init__(self, deck: str = '', field: str = ''):
        super().__init__()
        self.deck_combo = self._create_combo("Select a deck")
        self.field_combo = self._create_combo("Select a field")
        # already show the configured values, because anki might not be running
        self._set_items(self.deck_combo, [], deck)
        self._set_items(self.field_combo, [], field)
        self.deck_combo.currentTextChanged.connect(self._on_deck_changed)

        remove_button = create_button("\u2212", "Remove this deck")
        remove_button.clicked.connect(lambda: self.remove_clicked.emit())

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.deck_combo, 1)
        layout.addWidget(self.field_combo, 1)
        layout.addWidget(remove_button)

    @property
    def deck(self) -> str:
        return self.deck_combo.currentText()

    @property
    def field(self) -> str:
        return self.field_combo.currentText()

    def set_decks(self, decks: List[str]):
        self._set_items(self.deck_combo, decks, self.deck)

    def set_fields(self, fields: List[str]):
        self._set_items(self.field_combo, fields, self.field)

    def _on_deck_changed(self, deck: str):
        self._set_items(self.field_combo, [], '')
        self.deck_changed.emit(deck)

    @staticmethod
    def _create_combo(placeholder: str) -> QComboBox:
        combo = NoWheelComboBox()
        combo.setPlaceholderText(placeholder)
        # long deck names should not make the settings wider
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(12)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return combo

    @staticmethod
    def _set_items(combo: QComboBox, items: List[str], selected: str):
        """Keeps the selected item, even if it doesn't exist in anki (anymore)."""
        if selected and selected not in items:
            items = [selected, *items]
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(items)
        combo.setCurrentIndex(items.index(selected) if selected else -1)
        combo.blockSignals(False)


class AnkiSettings(QGroupBox):
    def __init__(self):
        super().__init__("Anki")
        self._rows: List[AnkiDeckRow] = []
        self._decks: List[str] = []
        self._fields: Dict[str, List[str]] = {}

        self._loader = AnkiLoader(self)
        self._loader.decks_loaded.connect(self._on_decks_loaded)
        self._loader.fields_loaded.connect(self._on_fields_loaded)

        self.enabled_check = QCheckBox()
        self.enabled_check.setChecked(config.anki_enabled)
        self.enabled_check.setToolTip(
            "Marks words that exist in your decks with a \u2605\nAnki has to be running with the AnkiConnect add-on")
        self.enabled_check.toggled.connect(self._on_enabled_toggled)

        self.form_layout = QFormLayout()
        self.form_layout.addRow("Enable AnkiConnect:", self.enabled_check)

        self.show_status_check = QCheckBox()
        self.show_status_check.setChecked(config.show_anki_status)
        self.show_status_check.setToolTip("Shows in the bottom bar of the popup whether Anki can be reached")
        self._show_status_label = QLabel("Show AnkiConnect Status:")
        self.form_layout.addRow(self._show_status_label, self.show_status_check)

        self._rows_layout = QVBoxLayout()

        self._add_button = create_button("+", "Add another deck")
        self._add_button.clicked.connect(lambda: self._add_row())
        self._reload_button = create_button("Reload", "Load the available decks and fields from Anki again")
        self._reload_button.clicked.connect(lambda: self._load())
        self._status_label = QLabel()
        self._status_label.setWordWrap(True)

        button_layout = QHBoxLayout()
        button_layout.addWidget(self._add_button)
        button_layout.addWidget(self._reload_button)
        button_layout.addWidget(self._status_label, 1)

        self._decks_widget = QWidget()
        decks_layout = QVBoxLayout(self._decks_widget)
        decks_layout.setContentsMargins(0, 0, 0, 0)
        decks_layout.addLayout(self._rows_layout)
        decks_layout.addLayout(button_layout)

        layout = QVBoxLayout(self)
        layout.addLayout(self.form_layout)
        layout.addWidget(self._decks_widget)

        for deck, field in anki.get_configured_decks():
            self._add_row(deck, field)
        self._on_enabled_toggled(config.anki_enabled)

    def get_decks(self) -> Optional[List[Tuple[str, str]]]:
        """Returns the selected decks and fields or None if a selection is incomplete. Empty rows are ignored."""
        rows = [(row.deck, row.field) for row in self._rows if row.deck or row.field]
        if any(not deck or not field for deck, field in rows):
            return None
        return list(dict.fromkeys(rows))

    def _on_enabled_toggled(self, is_enabled: bool):
        for widget in (self._decks_widget, self.show_status_check, self._show_status_label):
            widget.setEnabled(is_enabled)
        if is_enabled:
            if not self._rows:
                self._add_row()
            self._load()

    def _load(self):
        self._status_label.setText("Loading...")
        self._fields = {}
        self._loader.load_decks()

    def _add_row(self, deck: str = '', field: str = ''):
        row = AnkiDeckRow(deck, field)
        row.set_decks(self._decks)
        row.deck_changed.connect(self._load_fields)
        row.remove_clicked.connect(lambda: self._remove_row(row))
        self._rows.append(row)
        self._rows_layout.addWidget(row)

    def _remove_row(self, row: AnkiDeckRow):
        self._rows.remove(row)
        self._rows_layout.removeWidget(row)
        row.hide()
        row.deleteLater()

    def _load_fields(self, deck: str):
        if deck in self._fields:
            self._show_fields(deck)
        elif deck:
            self._status_label.setText("Loading...")
            self._loader.load_fields(deck)

    def _show_fields(self, deck: str):
        for row in self._rows:
            if row.deck == deck:
                row.set_fields(self._fields[deck])

    def _on_decks_loaded(self, decks: Optional[List[str]]):
        if decks is None:
            self._show_connection_error()
            return
        self._status_label.setText("")
        self._decks = decks
        for row in self._rows:
            row.set_decks(decks)
        for deck in {row.deck for row in self._rows}:
            self._load_fields(deck)

    def _on_fields_loaded(self, deck: str, fields: Optional[List[str]]):
        if fields is None:
            self._show_connection_error()
            return
        self._status_label.setText("" if fields else f"There are no notes in '{deck}'.")
        self._fields[deck] = fields
        self._show_fields(deck)

    def _show_connection_error(self):
        self._status_label.setText("Couldn't connect. Is Anki running with the AnkiConnect add-on?")
