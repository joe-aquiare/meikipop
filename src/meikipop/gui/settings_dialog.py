# meikipop/gui/settings_dialog.py
from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QColor, QIcon, QFontDatabase
from PyQt6.QtWidgets import (QWidget, QDialog, QFormLayout, QComboBox,
                             QSpinBox, QCheckBox, QPushButton, QColorDialog, QVBoxLayout, QHBoxLayout,
                             QGroupBox, QDialogButtonBox, QLabel, QSlider, QDoubleSpinBox,
                             QTabWidget, QSizePolicy, QFontComboBox, QLineEdit, QMessageBox, QScrollArea, QFrame, QStyle,
                             QAbstractSpinBox)

from meikipop.dictionary.anki import anki_words, set_configured_decks
from meikipop.dictionary.lookup import Lookup
from meikipop.config.config import config, APP_NAME, IS_WINDOWS
from meikipop.gui.anki_settings import AnkiSettings
from meikipop.gui.dictionary_settings import DictionarySettings
from meikipop.gui.input import InputLoop, NO_HOTKEY, SELECTION_KEYS
from meikipop.gui.popup import (get_max_popup_height, get_max_popup_width, MIN_MAX_POPUP_HEIGHT, MIN_MAX_POPUP_WIDTH,
                                Popup)
from meikipop.ocr.ocr import OcrProcessor

THEMES = {
    "Nazeka": {
        "color_background": "#2E2E2E", "color_foreground": "#F0F0F0",
        "color_highlight_word": "#88D8FF", "color_highlight_reading": "#90EE90",
        "background_opacity": 245,
    },
    "Celestial Indigo": {
        "color_background": "#281E50", "color_foreground": "#EAEFF5",
        "color_highlight_word": "#D4C58A", "color_highlight_reading": "#B5A2D4",
        "background_opacity": 245,
    },
    "Neutral Slate": {
        "color_background": "#5D5C5B", "color_foreground": "#EFEBE8",
        "color_highlight_word": "#A3B8A3", "color_highlight_reading": "#A3B8A3",
        "background_opacity": 245,
    },
    "Academic": {
        "color_background": "#FDFBF7", "color_foreground": "#212121",
        "color_highlight_word": "#8C2121", "color_highlight_reading": "#005A9C",
        "background_opacity": 245,
    },
    "Jisho": {
        "color_background": "#2A2A29", "color_foreground": "#EEEDE9",
        "color_highlight_word": "#9CBDDB", "color_highlight_reading": "#8ABB80",
        "background_opacity": 245,
    },
    "Custom": {}
}


WINDOW_HEIGHT = 600  # the content of the tabs can be scrolled


class IgnoreWheelFilter(QObject):
    """Prevents values from being changed by accident while scrolling through a tab."""

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and not watched.hasFocus():
            event.ignore()  # scrolls the tab instead
            return True
        return False


class SettingsDialog(QDialog):
    def __init__(self, ocr_processor: OcrProcessor, popup_window: Popup, input_loop: InputLoop, lookup: Lookup,
                 tray_icon, parent=None):
        super().__init__(parent)
        self.ocr_processor = ocr_processor
        self.popup_window = popup_window
        self.input_loop = input_loop
        self.tray_icon = tray_icon
        self.lookup = lookup

        self.setWindowTitle(f"{APP_NAME} Settings")
        self.setWindowIcon(QIcon("icon.ico"))
        self.setMinimumWidth(400)
        self.setFixedHeight(WINDOW_HEIGHT)

        # Keep track of all form layouts to unify their spacing later
        self.form_layouts = []

        # Main vertical layout for the Dialog
        main_layout = QVBoxLayout(self)

        # Create the Tab Widget
        self.tabs = QTabWidget()

        # ==========================================
        # TAB 1: General
        # ==========================================
        self.tab_general = QWidget()
        self.tab_general_layout = QVBoxLayout(self.tab_general)

        # --- Group 1: Core Settings ---
        core_group = QGroupBox("Core Settings")
        core_layout = QFormLayout()
        self.form_layouts.append(core_layout)

        self.ocr_provider_combo = QComboBox()
        self.ocr_provider_combo.addItems(self.ocr_processor.available_providers.keys())
        self.ocr_provider_combo.setCurrentText(config.ocr_provider)
        self.ocr_provider_combo.currentTextChanged.connect(self._update_glens_state)
        self._set_expanding(self.ocr_provider_combo)
        core_layout.addRow("OCR Provider:", self.ocr_provider_combo)

        # Google Lens specific option
        self.glens_compression_check_label = QLabel("Google Lens Compression:")
        self.glens_compression_check = QCheckBox()
        self.glens_compression_check.setChecked(config.glens_low_bandwidth)
        self.glens_compression_check.setToolTip(
            "Compresses screenshots before sending them to Google Lens\nSignificantly improves ocr latency on slow internet connections, but slightly worsens ocr accuracy and system load"
        )
        core_layout.addRow(self.glens_compression_check_label, self.glens_compression_check)

        self.max_lookup_spin = QSpinBox()
        self.max_lookup_spin.setRange(5, 100)
        self.max_lookup_spin.setValue(config.max_lookup_length)
        core_layout.addRow("Max Lookup Length:", self.max_lookup_spin)

        if IS_WINDOWS:
            self.magpie_check = QCheckBox()
            self.magpie_check.setChecked(config.magpie_compatibility)
            self.magpie_check.setToolTip("Enable transformations for compatibility with Magpie game scaler.")
            core_layout.addRow("Magpie Compatibility:", self.magpie_check)

        core_group.setLayout(core_layout)
        self.tab_general_layout.addWidget(core_group)

        # --- Group 2: Hotkeys ---
        hotkeys_group = QGroupBox("Hotkeys")
        hotkeys_layout = QFormLayout()
        self.form_layouts.append(hotkeys_layout)

        if IS_WINDOWS:
            self.consume_hotkeys_check = QCheckBox()
            self.consume_hotkeys_check.setChecked(config.consume_hotkey_inputs)
            self.consume_hotkeys_check.setToolTip(
                "Prevents other applications from receiving the keys below while the popup is open\n"
                "and the scan hotkey is held. The scan hotkey itself is never consumed.")
            hotkeys_layout.addRow("Consume Hotkey Inputs:", self.consume_hotkeys_check)

        self.hotkey_combo = QComboBox()
        self.hotkey_combo.addItems(
            [NO_HOTKEY, 'ctrl', 'shift', 'alt', 'ctrl+shift', 'ctrl+alt', 'shift+alt', 'ctrl+shift+alt'])
        self.hotkey_combo.setCurrentText(config.hotkey)
        self._set_expanding(self.hotkey_combo)
        self.hotkey_combo.setToolTip(
            "Without a scan hotkey, popups only appear in auto scan mode with 'Show Popup without Scan Hotkey' enabled\nand the other hotkeys don't work")
        hotkeys_layout.addRow("Scan:", self.hotkey_combo)

        # these only work while the scan hotkey is held
        self.selection_up_combo = self._create_selection_key_combo(config.hotkey_selection_up)
        self.selection_up_combo.setToolTip("Selects the previous entry in the popup\nOnly works while holding the scan hotkey")
        hotkeys_layout.addRow("Up:", self.selection_up_combo)

        self.selection_down_combo = self._create_selection_key_combo(config.hotkey_selection_down)
        self.selection_down_combo.setToolTip("Selects the next entry in the popup\nOnly works while holding the scan hotkey")
        hotkeys_layout.addRow("Down:", self.selection_down_combo)

        self.selection_copy_combo = self._create_selection_key_combo(config.hotkey_selection_copy)
        self.selection_copy_combo.setToolTip("Copies the word of the selected entry to the clipboard\nOnly works while holding the scan hotkey")
        hotkeys_layout.addRow("Copy:", self.selection_copy_combo)

        self.selection_dictionary_combo = self._create_selection_key_combo(config.hotkey_selection_jisho)
        self.selection_dictionary_combo.setToolTip("Opens the word of the selected entry in your browser\nOnly works while holding the scan hotkey")
        hotkeys_layout.addRow("Open Dictionary:", self.selection_dictionary_combo)

        self.dictionary_url_edit = QLineEdit(config.dictionary_url)
        self.dictionary_url_edit.setToolTip("Website to open, {{word}} is replaced with the word of the selected entry")
        hotkeys_layout.addRow("Dictionary URL:", self.dictionary_url_edit)

        self.selection_anki_combo = self._create_selection_key_combo(config.hotkey_selection_anki)
        self.selection_anki_combo.setToolTip(
            "Opens the notes of the selected entry in the Anki browser, if it is marked with a \u2605\n"
            "Only works while holding the scan hotkey")
        hotkeys_layout.addRow("Anki Browser:", self.selection_anki_combo)

        self.tab_left_combo = self._create_selection_key_combo(config.hotkey_tab_left)
        self.tab_left_combo.setToolTip(
            "Shows the results of the previous dictionary, if dictionaries are not combined\n"
            "Only works while holding the scan hotkey")
        hotkeys_layout.addRow("Tab Left:", self.tab_left_combo)

        self.tab_right_combo = self._create_selection_key_combo(config.hotkey_tab_right)
        self.tab_right_combo.setToolTip(
            "Shows the results of the next dictionary, if dictionaries are not combined\n"
            "Only works while holding the scan hotkey")
        hotkeys_layout.addRow("Tab Right:", self.tab_right_combo)

        hotkeys_group.setLayout(hotkeys_layout)
        self.tab_general_layout.addWidget(hotkeys_group)

        # --- Group 3: Auto Scan Mode ---
        auto_group = QGroupBox("Auto Scan Mode")
        auto_layout = QFormLayout()
        self.form_layouts.append(auto_layout)

        self.auto_scan_check = QCheckBox()
        self.auto_scan_check.setChecked(config.auto_scan_mode)
        self.auto_scan_check.setToolTip(
            "Permanently ocr screen region\nImproves perceived latency, but worsens system load")
        self.auto_scan_check.toggled.connect(self._update_auto_scan_state)
        auto_layout.addRow("Enable Auto Scan:", self.auto_scan_check)

        self.auto_scan_mouse_move_check_label = QLabel("Only Scan on Mouse Move:")
        self.auto_scan_mouse_move_check = QCheckBox()
        self.auto_scan_mouse_move_check.setChecked(config.auto_scan_on_mouse_move)
        self.auto_scan_mouse_move_check.setToolTip(
            "Prevents auto ocr to occur, if mouse is not moved\nCan reduce system load, but worsen perceived latency")
        auto_layout.addRow(self.auto_scan_mouse_move_check_label, self.auto_scan_mouse_move_check)

        self.auto_scan_interval_spin_label = QLabel("Scan Interval (Cooldown):")
        self.auto_scan_interval_spin = QDoubleSpinBox()
        self.auto_scan_interval_spin.setRange(0.0, 60.0)
        self.auto_scan_interval_spin.setDecimals(1)
        self.auto_scan_interval_spin.setSingleStep(0.1)
        self.auto_scan_interval_spin.setValue(config.auto_scan_interval_seconds)
        self.auto_scan_interval_spin.setSuffix(" s")
        self.auto_scan_interval_spin.setToolTip(
            "Prevents auto ocr to occur with a high frequency\nCan reduce system load, but worsens perceived latency")
        auto_layout.addRow(self.auto_scan_interval_spin_label, self.auto_scan_interval_spin)

        self.auto_scan_no_hotkey_check_label = QLabel("Show Popup without Scan Hotkey:")
        self.auto_scan_no_hotkey_check = QCheckBox()
        self.auto_scan_no_hotkey_check.setChecked(config.auto_scan_mode_lookups_without_hotkey)
        auto_layout.addRow(self.auto_scan_no_hotkey_check_label, self.auto_scan_no_hotkey_check)

        auto_group.setLayout(auto_layout)
        self.tab_general_layout.addWidget(auto_group)

        # --- Group 4: Popup Behavior ---
        behavior_group = QGroupBox("Popup Behavior")
        behavior_layout = QFormLayout()
        self.form_layouts.append(behavior_layout)

        self.popup_position_combo = QComboBox()
        self.popup_position_combo.addItems(["Flip Both", "Flip Vertically", "Flip Horizontally", "Visual Novel Mode"])
        self.popup_mode_map = {
            "Flip Both": "flip_both",
            "Flip Vertically": "flip_vertically",
            "Flip Horizontally": "flip_horizontally",
            "Visual Novel Mode": "visual_novel_mode"
        }
        current_friendly_name = next(
            (k for k, v in self.popup_mode_map.items() if v == config.popup_position_mode), "Flip Vertically"
        )
        self.popup_position_combo.setCurrentText(current_friendly_name)
        self._set_expanding(self.popup_position_combo)
        behavior_layout.addRow("Position Mode:", self.popup_position_combo)

        self.compact_check = QCheckBox()
        self.compact_check.setChecked(config.compact_mode)
        behavior_layout.addRow("Compact Mode:", self.compact_check)

        behavior_group.setLayout(behavior_layout)
        self.tab_general_layout.addWidget(behavior_group)
        self.tab_general_layout.addStretch()

        # ==========================================
        # TAB 2: Popup Content
        # ==========================================
        self.tab_content = QWidget()
        self.tab_content_layout = QVBoxLayout(self.tab_content)

        # --- Group 1: Vocab Entry Content ---
        vocab_group = QGroupBox("Vocab Entry Content")
        vocab_layout = QFormLayout()
        self.form_layouts.append(vocab_layout)

        self.show_glosses_check = QCheckBox()
        self.show_glosses_check.setChecked(config.show_all_glosses)
        vocab_layout.addRow("Show All Glosses:", self.show_glosses_check)

        self.show_deconj_check = QCheckBox()
        self.show_deconj_check.setChecked(config.show_deconjugation)
        vocab_layout.addRow("Show Deconjugation:", self.show_deconj_check)

        self.show_pitch_accent_check = QCheckBox()
        self.show_pitch_accent_check.setChecked(config.show_pitch_accent)
        self.show_pitch_accent_check.setToolTip("Draws a line above kana with a high pitch and below kana with a low pitch")
        vocab_layout.addRow("Show Pitch Accent:", self.show_pitch_accent_check)

        self.show_pos_check = QCheckBox()
        self.show_pos_check.setChecked(config.show_pos)
        vocab_layout.addRow("Show Part of Speech:", self.show_pos_check)

        self.show_tags_check = QCheckBox()
        self.show_tags_check.setChecked(config.show_tags)
        vocab_layout.addRow("Show Tags:", self.show_tags_check)

        self.show_frequency_check = QCheckBox()
        self.show_frequency_check.setChecked(config.show_frequency)
        vocab_layout.addRow("Show Frequency:", self.show_frequency_check)

        self.show_jlpt_check = QCheckBox()
        self.show_jlpt_check.setChecked(config.show_jlpt_level)
        vocab_layout.addRow("Show JLPT Level:", self.show_jlpt_check)

        self.mark_common_check = QCheckBox()
        self.mark_common_check.setChecked(config.mark_common_words)
        self.mark_common_check.setToolTip("Marks common words with a pill and allows to dim uncommon words")
        self.mark_common_check.toggled.connect(self._update_common_words_state)
        vocab_layout.addRow("Mark Common Words:", self.mark_common_check)

        self.common_threshold_spin_label = QLabel("Common Word Threshold:")
        self.common_threshold_spin = QSpinBox()
        self.common_threshold_spin.setRange(1, 999_999)
        self.common_threshold_spin.setSingleStep(1000)
        self.common_threshold_spin.setGroupSeparatorShown(True)
        self.common_threshold_spin.setValue(config.common_word_threshold)
        self.common_threshold_spin.setToolTip(
            "Words with a frequency number below this are marked as common")
        vocab_layout.addRow(self.common_threshold_spin_label, self.common_threshold_spin)

        self.dim_uncommon_check_label = QLabel("Dim Uncommon Words:")
        self.dim_uncommon_check = QCheckBox()
        self.dim_uncommon_check.setChecked(config.dim_uncommon_words)
        self.dim_uncommon_check.setToolTip(
            "Dims words that are above the uncommon word threshold or have no frequency data")
        self.dim_uncommon_check.toggled.connect(self._update_common_words_state)
        vocab_layout.addRow(self.dim_uncommon_check_label, self.dim_uncommon_check)

        self.uncommon_threshold_spin_label = QLabel("Uncommon Word Threshold:")
        self.uncommon_threshold_spin = QSpinBox()
        self.uncommon_threshold_spin.setRange(1, 999_999)
        self.uncommon_threshold_spin.setSingleStep(10_000)
        self.uncommon_threshold_spin.setGroupSeparatorShown(True)
        self.uncommon_threshold_spin.setValue(config.uncommon_word_threshold)
        self.uncommon_threshold_spin.setToolTip("Words with a frequency number above this are dimmed")
        vocab_layout.addRow(self.uncommon_threshold_spin_label, self.uncommon_threshold_spin)

        self.dimmed_opacity_spin_label = QLabel("Dimmed Opacity:")
        self.dimmed_opacity_spin = QSpinBox()
        self.dimmed_opacity_spin.setRange(10, 100)
        self.dimmed_opacity_spin.setSingleStep(5)
        self.dimmed_opacity_spin.setSuffix(" %")
        self.dimmed_opacity_spin.setValue(config.dimmed_opacity_percent)
        vocab_layout.addRow(self.dimmed_opacity_spin_label, self.dimmed_opacity_spin)

        vocab_group.setLayout(vocab_layout)
        self.tab_content_layout.addWidget(vocab_group)

        # --- Group 2: Kanji Entry Content ---
        kanji_group = QGroupBox("Kanji Entry Content")
        kanji_layout = QFormLayout()
        self.form_layouts.append(kanji_layout)

        self.show_kanji_check = QCheckBox()
        self.show_kanji_check.setChecked(config.show_kanji)
        self.show_kanji_check.toggled.connect(self._update_kanji_options_state)
        kanji_layout.addRow("Show Kanji Entries:", self.show_kanji_check)

        self.show_examples_check = QCheckBox()
        self.show_examples_check.setChecked(config.show_examples)
        kanji_layout.addRow("Show Examples:", self.show_examples_check)

        self.show_components_check = QCheckBox()
        self.show_components_check.setChecked(config.show_components)
        kanji_layout.addRow("Show Components:", self.show_components_check)

        kanji_group.setLayout(kanji_layout)
        self.tab_content_layout.addWidget(kanji_group)

        # --- Group 3: Heisig Kanji ---
        heisig_group = QGroupBox("Heisig Kanji")
        heisig_layout = QFormLayout()
        self.form_layouts.append(heisig_layout)

        self.show_heisig_check = QCheckBox()
        self.show_heisig_check.setChecked(config.show_heisig)
        self.show_heisig_check.setToolTip(
            "Shows the Remembering the Kanji keywords and frame numbers\nof the selected word on the right side of the popup")
        heisig_layout.addRow("Show Heisig Sidebar:", self.show_heisig_check)

        heisig_group.setLayout(heisig_layout)
        self.tab_content_layout.addWidget(heisig_group)

        # --- Group 4: Anki ---
        self.anki_settings = AnkiSettings()
        self.form_layouts.append(self.anki_settings.form_layout)
        self.tab_content_layout.addWidget(self.anki_settings)
        self.tab_content_layout.addStretch()

        # ==========================================
        # TAB 3: Popup Appearance
        # ==========================================
        self.tab_appearance = QWidget()
        self.tab_appearance_layout = QVBoxLayout(self.tab_appearance)

        # --- Group 1: Theme ---
        theme_group = QGroupBox("Theme")
        theme_layout = QFormLayout()
        self.form_layouts.append(theme_layout)

        self.theme_combo = QComboBox()
        self.theme_combo.addItems(THEMES.keys())
        self.theme_combo.setCurrentText(config.theme_name if config.theme_name in THEMES else "Custom")
        self.theme_combo.currentTextChanged.connect(self._apply_theme)
        self._set_expanding(self.theme_combo)
        theme_layout.addRow("Preset:", self.theme_combo)

        self.opacity_slider_container = QWidget()
        opacity_layout = QHBoxLayout(self.opacity_slider_container)
        opacity_layout.setContentsMargins(0, 0, 0, 0)
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(50, 255)
        self.opacity_slider.setValue(config.background_opacity)
        self.opacity_label = QLabel(f"{config.background_opacity}")
        self.opacity_label.setMinimumWidth(30)
        self.opacity_slider.valueChanged.connect(lambda val: self.opacity_label.setText(str(val)))
        self.opacity_slider.valueChanged.connect(self._mark_as_custom)
        opacity_layout.addWidget(self.opacity_slider)
        opacity_layout.addWidget(self.opacity_label)
        theme_layout.addRow("Background Opacity:", self.opacity_slider_container)

        theme_group.setLayout(theme_layout)
        self.tab_appearance_layout.addWidget(theme_group)

        # --- Group 2: Typography ---
        typo_group = QGroupBox("Typography")
        typo_layout = QFormLayout()
        self.form_layouts.append(typo_layout)

        self.font_family_combo = QFontComboBox()
        self.font_family_combo.setWritingSystem(QFontDatabase.WritingSystem.Japanese)
        self._set_expanding(self.font_family_combo)
        default_font_name = self.font().family()
        if self.font_family_combo.findText(default_font_name) == -1:
            self.font_family_combo.insertItem(0, default_font_name)
        target_font_name = config.font_family if config.font_family else default_font_name
        index = self.font_family_combo.findText(target_font_name)
        if index != -1:
            self.font_family_combo.setCurrentIndex(index)
        else:
            self.font_family_combo.setCurrentText(default_font_name)
        typo_layout.addRow("Font Family:", self.font_family_combo)

        self.font_size_header_spin = QSpinBox()
        self.font_size_header_spin.setRange(8, 72)
        self.font_size_header_spin.setValue(config.font_size_header)
        typo_layout.addRow("Font Size (Header):", self.font_size_header_spin)

        self.font_size_def_spin = QSpinBox()
        self.font_size_def_spin.setRange(8, 72)
        self.font_size_def_spin.setValue(config.font_size_definitions)
        typo_layout.addRow("Font Size (Definitions):", self.font_size_def_spin)

        typo_group.setLayout(typo_layout)
        self.tab_appearance_layout.addWidget(typo_group)

        # --- Group 3: Colors ---
        color_group = QGroupBox("Colors")
        color_layout = QFormLayout()
        self.form_layouts.append(color_layout)

        self.color_widgets = {}
        color_settings_map = {"Background": "color_background", "Foreground": "color_foreground",
                              "Highlight Word": "color_highlight_word", "Highlight Reading": "color_highlight_reading"}
        for name, key in color_settings_map.items():
            btn = QPushButton(getattr(config, key))
            btn.clicked.connect(lambda _, k=key, b=btn: self.pick_color(k, b))
            self.color_widgets[key] = btn
            color_layout.addRow(f"{name}:", btn)

        color_group.setLayout(color_layout)
        self.tab_appearance_layout.addWidget(color_group)

        # --- Group 4: Misc. ---
        misc_group = QGroupBox("Misc.")
        misc_layout = QFormLayout()
        self.form_layouts.append(misc_layout)

        self.max_popup_width_spin = QSpinBox()
        self.max_popup_width_spin.setRange(MIN_MAX_POPUP_WIDTH, 10_000)
        self.max_popup_width_spin.setSingleStep(50)
        self.max_popup_width_spin.setSuffix(" px")
        self.max_popup_width_spin.setValue(get_max_popup_width())
        self.max_popup_width_spin.setToolTip("Longer lines are wrapped. Popups with less text are still narrower.")
        misc_layout.addRow("Max Popup Width:", self.max_popup_width_spin)

        self.max_popup_height_spin = QSpinBox()
        self.max_popup_height_spin.setRange(MIN_MAX_POPUP_HEIGHT, 10_000)
        self.max_popup_height_spin.setSingleStep(50)
        self.max_popup_height_spin.setSuffix(" px")
        self.max_popup_height_spin.setValue(get_max_popup_height())
        self.max_popup_height_spin.setToolTip("If there are more results, they scroll while moving the selection.")
        misc_layout.addRow("Max Popup Height:", self.max_popup_height_spin)

        self.animations_check = QCheckBox()
        self.animations_check.setChecked(config.animations)
        self.animations_check.setToolTip("Enables all animations of the popup")
        misc_layout.addRow("Animations:", self.animations_check)

        misc_group.setLayout(misc_layout)
        self.tab_appearance_layout.addWidget(misc_group)
        self.tab_appearance_layout.addStretch()

        # ==========================================
        # TAB 4: Dictionaries
        # ==========================================
        self.dictionary_settings = DictionarySettings(self.lookup)
        self.form_layouts += [self.dictionary_settings.manage_form_layout,
                              self.dictionary_settings.behavior_form_layout]

        # Add tabs to main layout
        self.ignore_wheel_filter = IgnoreWheelFilter(self)
        self.tab_general_scroll = self._add_scrollable_tab(self.tab_general, "General")
        self.tab_content_scroll = self._add_scrollable_tab(self.tab_content, "Popup Content")
        self.tab_appearance_scroll = self._add_scrollable_tab(self.tab_appearance, "Popup Appearance")
        self.dictionary_settings_scroll = self._add_scrollable_tab(self.dictionary_settings, "Dictionaries")
        main_layout.addWidget(self.tabs)

        # Buttons
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save_and_accept)
        buttons.rejected.connect(self.reject)
        main_layout.addWidget(buttons)

        # Calculate Layout Alignment
        self._finalize_layout_styling()

        # there is no horizontal scroll bar, so the tabs have to be wide enough for their content
        for scroll_area in (self.tab_general_scroll, self.tab_content_scroll, self.tab_appearance_scroll,
                            self.dictionary_settings_scroll):
            scroll_area.setMinimumWidth(scroll_area.widget().minimumSizeHint().width()
                                        + scroll_area.verticalScrollBar().sizeHint().width())

        # Initialize UI States
        self._update_color_buttons()
        self._update_auto_scan_state(self.auto_scan_check.isChecked())
        self._update_glens_state(self.ocr_provider_combo.currentText())
        self._update_kanji_options_state(self.show_kanji_check.isChecked())
        self._update_common_words_state()

    def _add_scrollable_tab(self, tab: QWidget, title: str) -> QScrollArea:
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setWidget(tab)
        # no border and no own background, which setWidget enables
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.viewport().setAutoFillBackground(False)
        tab.setAutoFillBackground(False)

        # some styles draw the scroll bar on top of the content, so keep the space below it empty
        scroll_bar = scroll_area.verticalScrollBar()
        scroll_bar_width = scroll_bar.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, scroll_bar)
        margins = tab.layout().contentsMargins()
        margins.setRight(max(margins.right(), scroll_bar_width + 4))
        tab.layout().setContentsMargins(margins)

        for widget_type in (QAbstractSpinBox, QComboBox, QSlider):
            for widget in tab.findChildren(widget_type):
                widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                widget.installEventFilter(self.ignore_wheel_filter)
        self.tabs.addTab(scroll_area, title)
        return scroll_area

    def _set_expanding(self, widget):
        """Helper to let a widget expand horizontally"""
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _create_selection_key_combo(self, current_key):
        combo = QComboBox()
        combo.addItems([NO_HOTKEY, *SELECTION_KEYS])
        combo.setCurrentIndex(combo.findText(current_key.lower()))  # stays empty if the key is not supported
        self._set_expanding(combo)
        return combo

    def _finalize_layout_styling(self):
        """ Sets all label columns to that width to align the controls perfectly"""
        max_label_width = 0

        # Pass 1: Measure largest label
        for layout in self.form_layouts:
            for i in range(layout.rowCount()):
                item = layout.itemAt(i, QFormLayout.ItemRole.LabelRole)
                if item and item.widget():
                    max_label_width = max(max_label_width, item.widget().sizeHint().width())

        # Add a little padding to be safe
        max_label_width += 5

        # Pass 2: Apply width and standard styling
        for layout in self.form_layouts:
            # Important: AllNonFixedFieldsGrow ensures combo boxes fill the space
            layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
            layout.setHorizontalSpacing(15)  # Unified gap size

            for i in range(layout.rowCount()):
                item = layout.itemAt(i, QFormLayout.ItemRole.LabelRole)
                if item and item.widget():
                    item.widget().setMinimumWidth(max_label_width)

    def _update_auto_scan_state(self, is_checked):
        """Grays out auto scan options if the main toggle is off."""
        self.auto_scan_interval_spin.setEnabled(is_checked)
        self.auto_scan_no_hotkey_check.setEnabled(is_checked)
        self.auto_scan_mouse_move_check.setEnabled(is_checked)
        self.auto_scan_interval_spin_label.setEnabled(is_checked)
        self.auto_scan_no_hotkey_check_label.setEnabled(is_checked)
        self.auto_scan_mouse_move_check_label.setEnabled(is_checked)

    def _update_glens_state(self, current_provider):
        """Grays out Google Lens options if another provider is selected."""
        is_glens = "Google Lens (remote)" in current_provider
        self.glens_compression_check.setEnabled(is_glens)
        self.glens_compression_check_label.setEnabled(is_glens)

    def _update_kanji_options_state(self, is_checked):
        """Enables/Disables kanji specific sub-options."""
        self.show_examples_check.setEnabled(is_checked)
        self.show_components_check.setEnabled(is_checked)
        self.lookup.clear_cache()

    def _update_common_words_state(self):
        """Grays out the common word options that currently have no effect."""
        is_marking = self.mark_common_check.isChecked()
        is_dimming = is_marking and self.dim_uncommon_check.isChecked()
        for widget in (self.common_threshold_spin, self.common_threshold_spin_label,
                       self.dim_uncommon_check, self.dim_uncommon_check_label):
            widget.setEnabled(is_marking)
        for widget in (self.uncommon_threshold_spin, self.uncommon_threshold_spin_label,
                       self.dimmed_opacity_spin, self.dimmed_opacity_spin_label):
            widget.setEnabled(is_dimming)

    def _mark_as_custom(self):
        if self.theme_combo.currentText() != "Custom":
            self.theme_combo.setCurrentText("Custom")

    def _apply_theme(self, theme_name):
        if theme_name in THEMES and theme_name != "Custom":
            theme_data = THEMES[theme_name]
            for key, value in theme_data.items():
                setattr(config, key, value)
            self._update_color_buttons()
            self.opacity_slider.setValue(config.background_opacity)

    def _update_color_buttons(self):
        for key, btn in self.color_widgets.items():
            color_hex = getattr(config, key)
            btn.setText(color_hex)
            q_color = QColor(color_hex)
            text_color = "#000000" if q_color.lightness() > 127 else "#FFFFFF"
            btn.setStyleSheet(f"background-color: {color_hex}; color: {text_color};")

    def pick_color(self, key, btn):
        color = QColorDialog.getColor(QColor(getattr(config, key)), self)
        if color.isValid():
            setattr(config, key, color.name())
            self._update_color_buttons()
            self._mark_as_custom()

    def reject(self):
        if self.dictionary_settings.is_applying:
            return
        self.dictionary_settings.discard()
        super().reject()

    def save_and_accept(self):
        selection_keys = [combo.currentText() for combo in
                          (self.selection_up_combo, self.selection_down_combo, self.selection_copy_combo,
                           self.selection_dictionary_combo, self.selection_anki_combo,
                           self.tab_left_combo, self.tab_right_combo)]
        used_keys = [key for key in selection_keys if key != NO_HOTKEY]
        if '' in used_keys or len(set(used_keys)) < len(used_keys):
            self.tabs.setCurrentWidget(self.tab_general_scroll)
            QMessageBox.warning(self, f"{APP_NAME} Settings",
                                "Please choose a different key for each hotkey except Scan.")
            return

        dictionary_url = self.dictionary_url_edit.text().strip()
        if not dictionary_url.lower().startswith(('http://', 'https://')) or '{{word}}' not in dictionary_url:
            self.tabs.setCurrentWidget(self.tab_general_scroll)
            QMessageBox.warning(self, f"{APP_NAME} Settings",
                                "The dictionary URL has to start with http:// or https:// and contain {{word}}.")
            return

        anki_decks = self.anki_settings.get_decks()
        if anki_decks is None:
            self.tabs.setCurrentWidget(self.tab_content_scroll)
            QMessageBox.warning(self, f"{APP_NAME} Settings", "Please select a deck and a field for each Anki deck.")
            return

        # this can take a while and fail, so do it before anything else is changed
        if not self.dictionary_settings.apply():
            self.tabs.setCurrentWidget(self.dictionary_settings_scroll)
            return

        # Update OCR Provider
        selected_provider = self.ocr_provider_combo.currentText()
        if selected_provider != config.ocr_provider:
            self.ocr_processor.switch_provider(selected_provider)

        # Update all other config values
        config.hotkey = self.hotkey_combo.currentText()
        (config.hotkey_selection_up, config.hotkey_selection_down, config.hotkey_selection_copy,
         config.hotkey_selection_jisho, config.hotkey_selection_anki,
         config.hotkey_tab_left, config.hotkey_tab_right) = selection_keys
        config.dictionary_url = dictionary_url
        config.glens_low_bandwidth = self.glens_compression_check.isChecked()
        config.max_lookup_length = self.max_lookup_spin.value()
        config.auto_scan_mode = self.auto_scan_check.isChecked()
        config.auto_scan_interval_seconds = self.auto_scan_interval_spin.value()
        config.auto_scan_mode_lookups_without_hotkey = self.auto_scan_no_hotkey_check.isChecked()
        config.auto_scan_on_mouse_move = self.auto_scan_mouse_move_check.isChecked()

        if IS_WINDOWS:
            config.magpie_compatibility = self.magpie_check.isChecked()
            config.consume_hotkey_inputs = self.consume_hotkeys_check.isChecked()
        config.max_popup_width = self.max_popup_width_spin.value()
        config.max_popup_height = self.max_popup_height_spin.value()
        config.compact_mode = self.compact_check.isChecked()
        config.animations = self.animations_check.isChecked()
        config.show_all_glosses = self.show_glosses_check.isChecked()
        config.show_deconjugation = self.show_deconj_check.isChecked()
        config.show_pitch_accent = self.show_pitch_accent_check.isChecked()
        config.show_pos = self.show_pos_check.isChecked()
        config.show_tags = self.show_tags_check.isChecked()
        config.show_frequency = self.show_frequency_check.isChecked()
        config.show_jlpt_level = self.show_jlpt_check.isChecked()
        config.mark_common_words = self.mark_common_check.isChecked()
        config.common_word_threshold = self.common_threshold_spin.value()
        config.dim_uncommon_words = self.dim_uncommon_check.isChecked()
        config.uncommon_word_threshold = self.uncommon_threshold_spin.value()
        config.dimmed_opacity_percent = self.dimmed_opacity_spin.value()
        config.show_kanji = self.show_kanji_check.isChecked()
        config.show_examples = self.show_examples_check.isChecked()
        config.show_components = self.show_components_check.isChecked()
        config.show_heisig = self.show_heisig_check.isChecked()

        selected_friendly_name = self.popup_position_combo.currentText()
        config.popup_position_mode = self.popup_mode_map.get(selected_friendly_name, "flip_vertically")
        config.theme_name = self.theme_combo.currentText()
        config.background_opacity = self.opacity_slider.value()
        config.font_family = self.font_family_combo.currentFont().family()
        config.font_size_header = self.font_size_header_spin.value()
        config.font_size_definitions = self.font_size_def_spin.value()
        config.combine_dictionaries = self.dictionary_settings.combine_check.isChecked()
        config.display_dictionary_names = self.dictionary_settings.names_check.isChecked()
        config.anki_enabled = self.anki_settings.enabled_check.isChecked()
        config.show_anki_status = self.anki_settings.show_status_check.isChecked()
        set_configured_decks(anki_decks)
        config.save()

        # Tell the live components to re-apply settings
        anki_words.reload()
        self.input_loop.reapply_settings()
        self.popup_window.reapply_settings()
        self.tray_icon.reapply_settings()
        self.lookup.clear_cache()
        self.ocr_processor.shared_state.hit_scan_queue.trigger()  # look up the current word again
        self.ocr_processor.shared_state.screenshot_trigger_event.set()

        self.dictionary_settings.discard()  # dictionaries that were removed again before saving worked
        self.accept()