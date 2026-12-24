# meikipop/gui/popup.py
import logging
import math
import queue
import re
import threading
from html import escape
from typing import Callable, List, Optional
from urllib.parse import quote

from PyQt6.QtCore import QEasingCurve, QObject, QTimer, QPoint, QRectF, QSize, QUrl, QVariantAnimation
from PyQt6.QtCore import Qt
from PyQt6.QtGui import (QAbstractTextDocumentLayout, QColor, QCursor, QDesktopServices, QFont, QFontMetrics,
                         QImage, QPainter, QPainterPath, QPalette, QTextCharFormat, QTextCursor, QTextDocument)
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QApplication

from meikipop.config.config import config, IS_MACOS
from meikipop.dictionary.anki import AnkiError, anki_words, open_browser
from meikipop.dictionary.customdict import DEFAULT_FREQ
from meikipop.dictionary.heisig import HeisigKanji, get_heisig_kanji
from meikipop.dictionary.jlpt import get_jlpt_level
from meikipop.dictionary.lookup import DictionaryEntry, KanjiEntry, ResultPage
from meikipop.dictionary.pitch_accent import get_pitch_accent, get_pitch_levels, load_pitch_accents, split_morae
from meikipop.gui.input import NO_HOTKEY
from meikipop.gui.loading_cursor import LoadingCursor
from meikipop.gui.magpie_manager import magpie_manager

# macOS-specific imports for focus management
if IS_MACOS:
    try:
        import Quartz
    except ImportError:
        Quartz = None

logger = logging.getLogger(__name__)

# Used for every gap in the popup: between text and entry area, around separators and next to the popup border
MARGIN = 5
SEPARATOR_THICKNESS = 1
SEPARATOR_SIZE = MARGIN + SEPARATOR_THICKNESS + MARGIN

# opacity (0-255) of the background behind the selected entry
SELECTION_ALPHA = 40
SELECTION_COPIED_ALPHA = 120
COPY_ANIMATION_MS = 350
SELECTION_MOVE_MS = 50
KEY_HINT_FADE_MS = 50
HEISIG_ANIMATION_MS = 100
FADE_IN_MS = 100

PILL_IMAGE = 'pill'

NO_RESULTS_TEXT = "No results."

HEISIG_BOX_SIZE = 100

# numbers in the corners of entries and heisig boxes
CORNER_NUMBER_SIZE = 11
CORNER_NUMBER_OPACITY = 0.5

COPIED_MESSAGE = "Copied dictionary entry."
NO_ANKI_NOTES_MESSAGE = "No Anki notes were found for this entry."
ANKI_ERROR_MESSAGE = "Could not connect to Anki."
STATUS_MESSAGES = (COPIED_MESSAGE, NO_ANKI_NOTES_MESSAGE, ANKI_ERROR_MESSAGE)
STATUS_MESSAGE_MS = 2000
STATUS_OPACITY = 0.5

ANKI_STATUS_TEXT = "AnkiConnect \u2b24"
ANKI_OFFLINE_OPACITY = 0.1

FETCHING_MESSAGE = "Fetching results..."
FETCHING_MIN_OPACITY = 0.4
FETCHING_MAX_OPACITY = 0.8
FETCHING_PULSE_MS = 2000  # from the lowest to the highest opacity and back


class Animation:
    """
    Calls the setter with values from start to end. All animations should use this class, because it respects the
    animations setting: if they are disabled, the setter is directly called with the end value.
    """

    def __init__(self, parent: QObject, duration_ms: int, start: float, end: float, setter: Callable,
                 easing: QEasingCurve.Type = QEasingCurve.Type.OutCubic, is_endless: bool = False):
        self._start = start
        self._end = end
        self._setter = setter
        self._animation = QVariantAnimation(parent)
        self._animation.setDuration(duration_ms)
        self._animation.setStartValue(start)
        self._animation.setEndValue(end)
        self._animation.setEasingCurve(easing)
        self._animation.setLoopCount(-1 if is_endless else 1)
        self._animation.valueChanged.connect(setter)

    def start(self):
        self._animation.stop()
        if config.animations:
            self._setter(self._start)
            self._animation.start()
        else:
            self._setter(self._end)

    def stop(self):
        self._animation.stop()


MIN_MAX_POPUP_WIDTH = 300
MIN_MAX_POPUP_HEIGHT = 200


def get_max_popup_width() -> int:
    """Uses 40% of the screen until the user chooses a width."""
    width = config.max_popup_width or int(QApplication.primaryScreen().geometry().width() * 0.4)
    return max(width, MIN_MAX_POPUP_WIDTH)


def get_max_popup_height() -> int:
    """Uses the height of the screen until the user chooses a height."""
    height = config.max_popup_height or QApplication.primaryScreen().geometry().height()
    return max(height, MIN_MAX_POPUP_HEIGHT)


BLOCK_TAG_REGEX = re.compile(r'<(div|p|br|ul|ol|li|table|tr)\b', re.IGNORECASE)


def format_gloss(gloss: str) -> str:
    """Html ignores line breaks in plain text. Glosses with their own layout don't rely on them."""
    if '\n' not in gloss or BLOCK_TAG_REGEX.search(gloss):
        return gloss
    separator = ' ' if config.compact_mode else '<br>'
    return separator.join(line.strip() for line in gloss.splitlines() if line.strip())


def get_word(entry) -> str:
    return entry.character if isinstance(entry, KanjiEntry) else entry.written_form


def is_common_word(entry: DictionaryEntry) -> bool:
    """Lower frequency ranks are more common. Words without frequency data have the highest possible rank."""
    return entry.freq < config.common_word_threshold


def is_uncommon_word(entry: DictionaryEntry) -> bool:
    is_unknown = entry.freq >= DEFAULT_FREQ
    return (is_unknown or entry.freq > config.uncommon_word_threshold) and not is_common_word(entry)


def get_entry_opacity(entry) -> float:
    if not config.mark_common_words or not config.dim_uncommon_words:
        return 1.0
    if isinstance(entry, KanjiEntry) or not is_uncommon_word(entry):
        return 1.0
    return config.dimmed_opacity_percent / 100


def get_anki_marker(entry) -> str:
    if get_word(entry) not in anki_words:
        return ''
    return (f' <span style="color:{config.color_highlight_reading}; '
            f'font-size:{config.font_size_definitions}px;">\u2605</span>')


def get_key_hint(is_in_anki: bool) -> str:
    """Describes the hotkeys that can be used for the selected entry."""
    if config.hotkey == NO_HOTKEY:
        return ''
    keys = {'copy': config.hotkey_selection_copy, 'dictionary': config.hotkey_selection_jisho}
    if is_in_anki:
        keys['anki'] = config.hotkey_selection_anki
    return ', '.join(f'{name} [{key.lower()}]' for name, key in keys.items() if key != NO_HOTKEY)


def get_sidebar_kanji(entry) -> List[HeisigKanji]:
    return get_heisig_kanji(get_word(entry)) if config.show_heisig else []


def create_document(html: str, font: Optional[QFont] = None) -> QTextDocument:
    """All text of the popup goes through this, so it always looks the same."""
    document = QTextDocument()
    document.setDocumentMargin(0)
    document.setDefaultFont(font or QFont(config.font_family))
    document.setHtml(html)
    return document


def draw_document(document: QTextDocument, painter: QPainter):
    context = QAbstractTextDocumentLayout.PaintContext()
    context.palette.setColor(QPalette.ColorRole.Text, QColor(config.color_foreground))
    document.documentLayout().draw(painter, context)


class Pill:
    """
    Qt's rich text doesn't support rounded corners. The html only contains an invisible image that reserves the space
    and the pill is drawn on top of it, slightly above the baseline of the surrounding text.

    The text is cut out of the pill, so it always has the color of the background, even if the pill is dimmed.
    """
    PADDING_X = 5
    PADDING_Y = 4
    OFFSET_Y = -2

    def __init__(self, text: str, color: str, pixel_ratio: float):
        font_size = config.font_size_definitions - 2  # same as the frequency
        document = create_document(f'<span style="font-size:{font_size}px;">{text}</span>')
        self.width = math.ceil(document.idealWidth()) + 2 * self.PADDING_X  # also triggers the layout for the next line
        ascent = document.firstBlock().layout().lineAt(0).ascent()

        font = QFont(config.font_family)
        font.setPixelSize(font_size)
        # based on the height of lowercase letters, so all pills have the same height regardless of their text
        x_height = round(QFontMetrics(font).xHeight())
        self.height = x_height + 2 * self.PADDING_Y
        self._baseline = x_height + self.PADDING_Y
        self.html = f'<img src="{PILL_IMAGE}" width="{self.width}" height="1">'

        self._image = QImage(math.ceil(self.width * pixel_ratio), math.ceil(self.height * pixel_ratio),
                             QImage.Format.Format_ARGB32_Premultiplied)
        self._image.setDevicePixelRatio(pixel_ratio)
        self._image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(self._image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(QRectF(0, 0, self.width, self.height), 2, 2)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        painter.translate(self.PADDING_X, self._baseline - ascent)
        draw_document(document, painter)
        painter.end()

    def draw(self, painter: QPainter, x: float, baseline: float):
        painter.drawImage(QPoint(round(x), round(baseline) + self.OFFSET_Y - self._baseline), self._image)


def elide_text(text: str, font_size: int, max_width: int) -> str:
    font = QFont(config.font_family)
    font.setPixelSize(font_size)
    return QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, max(max_width, 0))


def render_section_label(label: str) -> str:
    """The number or name of a dictionary, above the definitions of this dictionary."""
    # looks like the numbers in the corners, but text inside of html can't be translucent
    foreground, background = QColor(config.color_foreground), QColor(config.color_background)
    red, green, blue = (round(background_part + (foreground_part - background_part) * CORNER_NUMBER_OPACITY)
                        for foreground_part, background_part in ((foreground.red(), background.red()),
                                                                 (foreground.green(), background.green()),
                                                                 (foreground.blue(), background.blue())))
    return (f'<div style="font-size:{CORNER_NUMBER_SIZE}px; color:rgb({red}, {green}, {blue});">'
            f'\u2261 {escape(label)}</div>')


def get_utf16_length(text: str) -> int:
    """Qt counts positions in utf-16 units."""
    return len(text.encode('utf-16-le')) // 2


class PitchLine:
    """
    A line like a square wave, that is above kana with a high pitch and below kana with a low pitch.
    Also spaces out the kana, which is done for words without a known accent as well.
    """
    LETTER_SPACING = 2
    OFFSET_X = -1

    def __init__(self, entry: DictionaryEntry, accent: Optional[int]):
        self.kana = entry.reading or entry.written_form
        # position of the kana in the text of the entry, which starts with 'word [reading]' or just with 'word'
        self.position = get_utf16_length(f'{entry.written_form} [') if entry.reading else 0
        self._accent = accent
        self._font_size = config.font_size_header - (2 if entry.reading else 0)
        self.color = QColor(config.color_highlight_reading if entry.reading else config.color_highlight_word)
        self.color.setAlpha(128)

    def space_out_kana(self, document: QTextDocument):
        cursor = QTextCursor(document)
        cursor.setPosition(self.position)
        cursor.setPosition(self.position + get_utf16_length(self.kana), QTextCursor.MoveMode.KeepAnchor)
        char_format = QTextCharFormat()
        char_format.setFontLetterSpacingType(QFont.SpacingType.AbsoluteSpacing)
        char_format.setFontLetterSpacing(self.LETTER_SPACING)
        cursor.mergeCharFormat(char_format)

    def layout(self, document: QTextDocument) -> List[QRectF]:
        """Returns the horizontal and vertical parts of the line. They don't overlap, because the line is translucent."""
        if self._accent is None:
            return []
        parts = []
        morae = split_morae(self.kana)
        levels = get_pitch_levels(len(morae), self._accent)
        block = document.findBlock(self.position)
        origin = block.layout().position()
        position = self.position - block.position()
        previous_line_number = None

        for i, mora in enumerate(morae):
            line = block.layout().lineForTextPosition(position)
            if not line.isValid():
                return []
            left = round(origin.x() + line.cursorToX(position)[0]) + self.OFFSET_X
            position += get_utf16_length(mora)
            right = round(origin.x() + line.cursorToX(position)[0]) + self.OFFSET_X
            baseline = origin.y() + line.y() + line.ascent()
            high = round(baseline - self._font_size * 0.88) - 2
            low = round(baseline + self._font_size * 0.12) + 2

            parts.append(QRectF(left, high if levels[i] else low, right - left, 1))
            if i > 0 and levels[i] != levels[i - 1] and line.lineNumber() == previous_line_number:
                parts.append(QRectF(left, high + 1 if levels[i] else high, 1, low - high))
            if i == len(morae) - 1 and self._accent == len(morae):
                parts.append(QRectF(right, high, 1, low - high + 1))  # the pitch drops after the word
            previous_line_number = line.lineNumber()
        return parts


class EntryContent:
    """
    The laid out text of a dictionary entry.

    Lines contain blank space above and below their glyphs, which differs between fonts and font sizes. To get
    even margins, top and height describe the area that is actually covered by glyphs.
    """

    def __init__(self, html: str, pills: Optional[List[Pill]] = None,
                 pitch_line: Optional[PitchLine] = None, index: Optional[int] = None):
        self.document = create_document(html)
        self._pitch_line = pitch_line
        self._pitch_line_parts: List[QRectF] = []
        if self._pitch_line:
            self._pitch_line.space_out_kana(self.document)
        self._pills = pills or []  # in the same order as in the html
        self._pill_positions: List[tuple[float, float]] = []
        if self._pills:
            image = QImage(1, 1, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            self.document.addResource(QTextDocument.ResourceType.ImageResource.value, QUrl(PILL_IMAGE), image)
        # width the text needs to fit without additional line breaks
        self.natural_width = math.ceil(self.document.idealWidth())
        self.top = 0
        self.height = 0

        # number in the top right corner, the first line of text has to leave space for it
        self._index_document = None
        self._index_width = 0
        self._width = 0
        if index is not None:
            self._index_document = create_document(f'<div style="font-size:{CORNER_NUMBER_SIZE}px;">{index}</div>')
            self._index_width = math.ceil(self._index_document.idealWidth())
            self.natural_width = max(self.natural_width, self._get_first_line_width() + self._get_index_space())

    def set_width(self, width: int, pixel_ratio: float):
        self._width = width
        self.document.setTextWidth(width)
        if self._index_document and self._get_first_line_width() + self._get_index_space() > width:
            self.document.setTextWidth(width - self._get_index_space())
        self._pill_positions = self._find_pills()
        if self._pitch_line:
            self._pitch_line_parts = self._pitch_line.layout(self.document)
        self.top, self.height = self._measure_glyph_area(width, pixel_ratio)

    def draw(self, painter: QPainter):
        draw_document(self.document, painter)
        for pill, (x, baseline) in zip(self._pills, self._pill_positions):
            pill.draw(painter, x, baseline)
        for part in self._pitch_line_parts:
            painter.fillRect(part, self._pitch_line.color)

    def draw_index(self, painter: QPainter):
        if self._index_document:
            painter.save()
            painter.translate(self._width - self._index_width, self.top - 1)
            draw_document(self._index_document, painter)
            painter.restore()

    def get_key_hint_offset(self, hint: 'EntryContent') -> Optional[int]:
        """
        Returns how far the key hint has to be moved to the left from the bottom right corner to not cover the index,
        or None if it would cover the last line of text.
        """
        # there is only space for one below the other if there are at least two lines of text
        offset = self._get_index_space() if self.height < CORNER_NUMBER_SIZE + MARGIN + hint.height else 0
        free_width = self._width - self._get_last_line_width() - 2 * MARGIN - offset
        return offset if hint.natural_width <= free_width else None

    def _get_last_line_width(self) -> int:
        block = self.document.lastBlock()
        while block.isValid() and not block.text().strip():
            block = block.previous()
        if not block.isValid():
            return 0
        layout = block.layout()
        return math.ceil(layout.lineAt(layout.lineCount() - 1).naturalTextWidth())

    def _get_index_space(self) -> int:
        return self._index_width + 2 * MARGIN

    def _get_first_line_width(self) -> int:
        block = self.document.firstBlock()
        while block.isValid() and not block.text().strip():
            block = block.next()
        return math.ceil(block.layout().lineAt(0).naturalTextWidth()) if block.isValid() else 0

    def _find_pills(self) -> List[tuple[float, float]]:
        """Returns the left edge and the baseline of the space that is reserved for each pill."""
        positions = []
        text = self.document.toRawText()
        index = -1
        for _ in self._pills:
            index = text.find('\ufffc', index + 1)  # placeholder character of images
            if index == -1:
                break
            position = get_utf16_length(text[:index])
            block = self.document.findBlock(position)
            position_in_block = position - block.position()
            line = block.layout().lineForTextPosition(position_in_block)
            if not line.isValid():
                break
            origin = block.layout().position()
            positions.append((origin.x() + line.cursorToX(position_in_block)[0],
                              origin.y() + line.y() + line.ascent()))
        return positions

    def _measure_glyph_area(self, width: int, pixel_ratio: float) -> tuple[int, int]:
        document_height = math.ceil(self.document.size().height())
        image_height = document_height + 10  # the pitch line can be lower than the last line of text
        image = QImage(math.ceil(width * pixel_ratio), math.ceil(image_height * pixel_ratio),
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(pixel_ratio)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        self.draw(painter)
        painter.end()

        image = image.convertToFormat(QImage.Format.Format_Alpha8)
        alpha = image.constBits().asstring(image.sizeInBytes())
        stride, row_width, row_count = image.bytesPerLine(), image.width(), image.height()

        def has_glyphs(row):  # ignores faint antialiasing
            return max(alpha[row * stride:row * stride + row_width]) > 64

        first = next((row for row in range(row_count) if has_glyphs(row)), None)
        if first is None:
            return 0, document_height
        last = next(row for row in reversed(range(row_count)) if has_glyphs(row))

        top = math.floor(first / pixel_ratio)
        return top, math.ceil((last + 1) / pixel_ratio) - top


class EntryWidget(QWidget):
    """A single dictionary entry, with an optional separator above."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._content = None
        self._opacity = 1.0
        self.separator_height = 0
        self.total_height = 0

    @property
    def content(self) -> Optional[EntryContent]:
        return self._content

    def set_content(self, content: EntryContent, has_separator: bool, opacity: float):
        self._content = content
        self._opacity = opacity
        self.separator_height = SEPARATOR_SIZE if has_separator else 0
        self.total_height = self.separator_height + content.height + 2 * MARGIN
        self.setFixedHeight(self.total_height)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        if self.separator_height:
            painter.fillRect(0, MARGIN, self.width(), SEPARATOR_THICKNESS, QColor("#555"))
        painter.setOpacity(self._opacity)
        if self._content:
            painter.translate(MARGIN, self.separator_height + MARGIN - self._content.top)
            self._content.draw(painter)
            painter.setOpacity(CORNER_NUMBER_OPACITY)  # not affected by dimming
            self._content.draw_index(painter)
        painter.end()


class EntryList(QWidget):
    """Contains the entries and draws the highlight of the selected one behind them."""
    CORNER_RADIUS = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._highlight_alpha = SELECTION_ALPHA
        self._is_highlight_visible = True
        # top and bottom of the highlight
        self._start = (0.0, 0.0)
        self._target = (0.0, 0.0)
        self._current = (0.0, 0.0)

        self._move_animation = Animation(self, SELECTION_MOVE_MS, 0.0, 1.0, self._set_move_progress)

        # shown in the bottom right corner of the highlight and moves with it
        self._key_hint: Optional[EntryContent] = None
        self._key_hint_offset = 0
        self._key_hint_opacity = 1.0
        self._key_hint_animation = Animation(self, KEY_HINT_FADE_MS, 0.0, 1.0, self._set_key_hint_opacity,
                                             QEasingCurve.Type.Linear)

    def move_highlight(self, top: float, bottom: float, animate: bool):
        self._move_animation.stop()
        self._start = self._current  # might be in the middle of the previous move
        self._target = (top, bottom)
        if animate:
            self._move_animation.start()
        else:
            self._set_move_progress(1.0)

    def set_highlight_visible(self, is_visible: bool):
        self._is_highlight_visible = is_visible
        self.update()

    def set_highlight_alpha(self, alpha: int):
        self._highlight_alpha = alpha
        self.update()

    def set_key_hint(self, key_hint: Optional[EntryContent], offset: int = 0):
        self._key_hint = key_hint
        self._key_hint_offset = offset
        self.update()

    def fade_in_key_hint(self):
        self._key_hint_animation.start()

    def _set_key_hint_opacity(self, opacity: float):
        self._key_hint_opacity = opacity
        self.update()

    def _set_move_progress(self, progress: float):
        top, bottom = (start + (target - start) * progress for start, target in zip(self._start, self._target))
        self._current = (top, bottom)
        self.update()

    def paintEvent(self, event):
        if not self._is_highlight_visible:
            return
        top, bottom = self._current
        color = QColor(config.color_highlight_word)
        color.setAlpha(self._highlight_alpha)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(0, top, self.width(), bottom - top), self.CORNER_RADIUS, self.CORNER_RADIUS)
        if self._key_hint:
            painter.setOpacity(self._key_hint_opacity)
            painter.translate(self.width() - MARGIN - self._key_hint_offset - self._key_hint.natural_width,
                              bottom - MARGIN - self._key_hint.height - self._key_hint.top)
            self._key_hint.draw(painter)
        painter.end()


class EntryViewport(QWidget):
    """Shows a part of the entry list. Only scrolls when the selection is moved, there is no scroll bar or mouse wheel."""

    def __init__(self, entry_list: EntryList):
        super().__init__()
        self._entry_list = entry_list
        self._entry_list.setParent(self)
        self._entry_list.show()  # together with this widget, changing the parent can hide it
        self._content_height = 0
        self._visible_height = 0
        self._start_offset = 0.0
        self._target_offset = 0.0
        self._offset = 0.0
        self._animation = Animation(self, SELECTION_MOVE_MS, 0.0, 1.0, self._set_progress)

    def set_heights(self, content_height: int, visible_height: int):
        self._content_height = content_height
        self._visible_height = visible_height
        self._scroll_to(0, animate=False)

    def show_entry(self, top: int, bottom: int, animate: bool, is_moving_up: bool):
        """Scrolls to the entry, so that it is in the center if possible. The first and last entries are at the edges."""
        if bottom - top > self._visible_height:
            offset = bottom - self._visible_height if is_moving_up else top
        else:
            offset = (top + bottom - self._visible_height) / 2
        self._scroll_to(offset, animate)

    def scroll_within_entry(self, top: int, bottom: int, is_moving_up: bool) -> bool:
        """
        Entries that are higher than the visible area need multiple key presses to be read completely.
        Returns False if there is nothing left to scroll in this direction.
        """
        if bottom - top <= self._visible_height:
            return False
        step = self._visible_height / 2
        if is_moving_up:
            offset = max(self._target_offset - step, top)
        else:
            offset = min(self._target_offset + step, bottom - self._visible_height)
        if (offset >= self._target_offset) if is_moving_up else (offset <= self._target_offset):
            return False
        self._scroll_to(offset, animate=True)
        return True

    def _scroll_to(self, offset: float, animate: bool):
        self._animation.stop()
        self._start_offset = self._offset  # might be in the middle of the previous move
        self._target_offset = max(0, min(offset, self._content_height - self._visible_height))
        if animate and self._target_offset != self._start_offset:
            self._animation.start()
        else:
            self._set_progress(1.0)

    def _set_progress(self, progress: float):
        self._offset = self._start_offset + (self._target_offset - self._start_offset) * progress
        self._update_geometry()

    def _update_geometry(self):
        self._entry_list.setGeometry(0, -round(self._offset), self.width(), max(self._content_height, self.height()))

    def resizeEvent(self, event):
        self._update_geometry()


class HeisigPanel(QWidget):
    """A separator and a column of square boxes, one for each heisig kanji of the selected word."""

    WIDTH = SEPARATOR_SIZE + HEISIG_BOX_SIZE
    SLIDE_DISTANCE = HEISIG_BOX_SIZE * 0.1

    def __init__(self, parent=None):
        super().__init__(parent)
        self._kanji: List[HeisigKanji] = []
        self.setFixedWidth(self.WIDTH)

        # new boxes slide in from the left while fading in
        self._new_boxes: set[int] = set()
        self._progress = 1.0
        self._animation = Animation(self, HEISIG_ANIMATION_MS, 0.0, 1.0, self._set_progress)

    @staticmethod
    def height_for(kanji_count: int) -> int:
        return kanji_count * HEISIG_BOX_SIZE + max(kanji_count - 1, 0) * MARGIN

    def set_kanji(self, kanji: List[HeisigKanji]):
        if kanji == self._kanji:
            return
        # boxes that keep their kanji stay as they are
        self._new_boxes = {i for i, k in enumerate(kanji) if i >= len(self._kanji) or k != self._kanji[i]}
        self._kanji = kanji
        self._animation.start()

    def _set_progress(self, progress: float):
        self._progress = progress
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(MARGIN, 0, SEPARATOR_THICKNESS, self.height(), QColor("#555"))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i, kanji in enumerate(self._kanji):
            painter.save()
            progress = self._progress if i in self._new_boxes else 1.0
            painter.translate(SEPARATOR_SIZE - self.SLIDE_DISTANCE * (1 - progress), i * (HEISIG_BOX_SIZE + MARGIN))
            self._draw_box(painter, kanji, progress)
            painter.restore()
        painter.end()

    def _draw_box(self, painter: QPainter, kanji: HeisigKanji, opacity: float):
        size = HEISIG_BOX_SIZE
        text_width = size - 2 * MARGIN
        painter.setOpacity(opacity)

        painter.setPen(QColor("#555"))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), 4, 4)

        def create_text(text, font_size, alignment, font=None):
            document = create_document(
                f'<div align="{alignment}" style="font-size:{font_size}px;">{escape(text)}</div>', font)
            is_too_wide = document.idealWidth() > text_width
            document.setTextWidth(text_width)
            return document, is_too_wide

        def draw_text(document, y):
            painter.save()
            painter.translate(MARGIN, y)
            draw_document(document, painter)
            painter.restore()

        frame, _ = create_text(f"#{kanji.frame}", CORNER_NUMBER_SIZE, "left")
        painter.setOpacity(opacity * CORNER_NUMBER_OPACITY)
        draw_text(frame, MARGIN - 1)
        painter.setOpacity(opacity)

        thin_font = QFont(config.font_family)
        thin_font.setWeight(QFont.Weight.Thin)
        character, _ = create_text(kanji.character, 46, "center", thin_font)
        draw_text(character, round(48 - character.size().height() / 2))

        # long keywords get a smaller font first and are wrapped into a second line if that isn't enough
        for font_size in (12, 11, 10):
            keyword, is_too_wide = create_text(kanji.keyword, font_size, "center")
            if not is_too_wide:
                break
        draw_text(keyword, size - MARGIN - math.ceil(keyword.size().height()))


class StatusContent:
    """The texts of the status bar. They share a baseline, so the text doesn't jump when it gets replaced."""

    def __init__(self, result_count: int, search_text: str, width: int, pixel_ratio: float):
        self._font_size = self._get_font_size()
        self._width = width
        self._pixel_ratio = pixel_ratio

        metrics = self._get_font_metrics()
        # status of anki on the right side
        self._anki_online = self._anki_offline = None
        anki_status_space = 0
        if self._is_showing_anki_status():
            self._anki_online = self._create_text(ANKI_STATUS_TEXT, config.color_highlight_reading)
            self._anki_offline = self._create_text(ANKI_STATUS_TEXT, config.color_foreground)
            anki_status_space = self._anki_online.natural_width + 2 * MARGIN

        prefix = f'{result_count} result{"" if result_count == 1 else "s"} found indexing "'
        suffix = '"'
        search_text = metrics.elidedText(search_text, Qt.TextElideMode.ElideRight,
                                         max(width - anki_status_space - metrics.horizontalAdvance(prefix + suffix), 0))

        self.results = self._create_text(prefix + search_text + suffix)
        self.messages = {message: self._create_text(message) for message in STATUS_MESSAGES}
        texts = [self.results, *self.messages.values()]
        if self._anki_online and self._anki_offline:
            texts += [self._anki_online, self._anki_offline]
        self._ascent = max(self._get_baseline(text) - text.top for text in texts)
        descent = max(text.top + text.height - self._get_baseline(text) for text in texts)
        self.height = math.ceil(self._ascent + descent)

    @staticmethod
    def _get_font_size() -> int:
        return max(config.font_size_definitions - 3, 8)

    @staticmethod
    def _get_font_metrics() -> QFontMetrics:
        font = QFont(config.font_family)
        font.setPixelSize(StatusContent._get_font_size())
        return QFontMetrics(font)

    @staticmethod
    def get_min_width() -> int:
        """The messages have to fit into the status bar, only the search text can be shortened."""
        metrics = StatusContent._get_font_metrics()
        widths = [metrics.horizontalAdvance(message) for message in STATUS_MESSAGES]
        if StatusContent._is_showing_anki_status():
            widths.append(metrics.horizontalAdvance('10 results found indexing "\u3042\u3042\u3042\u2026"') + 2 * MARGIN
                          + metrics.horizontalAdvance(ANKI_STATUS_TEXT))
        return max(widths) + 2

    @staticmethod
    def _is_showing_anki_status() -> bool:
        return config.anki_enabled and config.show_anki_status

    def _create_text(self, text: str, color: Optional[str] = None) -> EntryContent:
        content = EntryContent(f'<div style="font-size:{self._font_size}px; white-space:nowrap; '
                               f'color:{color or config.color_foreground};">{escape(text)}</div>')
        content.set_width(self._width, self._pixel_ratio)
        return content

    @staticmethod
    def _get_baseline(text: EntryContent) -> float:
        return text.document.firstBlock().layout().lineAt(0).ascent()

    def draw(self, painter: QPainter, message: Optional[str], is_anki_online: bool):
        text = self.messages[message] if message else self.results
        painter.setOpacity(STATUS_OPACITY)
        self._draw_text(painter, text, 0)

        anki_status = self._anki_online if is_anki_online else self._anki_offline
        if anki_status:
            left = self._width - anki_status.natural_width
            # long messages can need the whole width in small popups
            if not message or text.natural_width + 2 * MARGIN <= left:
                painter.setOpacity(1.0 if is_anki_online else ANKI_OFFLINE_OPACITY)
                self._draw_text(painter, anki_status, left)

    def _draw_text(self, painter: QPainter, text: EntryContent, left: float):
        painter.save()
        painter.translate(left, round(self._ascent - self._get_baseline(text)))
        text.draw(painter)
        painter.restore()


class StatusBar(QWidget):
    """A separator and a line of small text at the bottom of the popup."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._content = None
        self._is_anki_online = False
        self._message: Optional[str] = None  # temporarily replaces the number of results
        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.setInterval(STATUS_MESSAGE_MS)
        self._message_timer.timeout.connect(self.hide_message)

    def set_content(self, content: StatusContent):
        self._content = content
        self.setFixedHeight(SEPARATOR_SIZE + content.height)
        self.hide_message()

    def set_anki_online(self, is_online: bool):
        if is_online != self._is_anki_online:
            self._is_anki_online = is_online
            self.update()

    def show_message(self, message: str):
        """Shows one of the STATUS_MESSAGES for a moment."""
        self._message = message
        self._message_timer.start()  # restarts the timer if it is already running
        self.update()

    def hide_message(self):
        self._message = None
        self._message_timer.stop()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(0, MARGIN, self.width(), SEPARATOR_THICKNESS, QColor("#555"))
        if self._content:
            painter.translate(MARGIN, SEPARATOR_SIZE)
            self._content.draw(painter, self._message, self._is_anki_online)
        painter.end()


class FetchingWindow(QWidget):
    """A small window that is shown instead of the popup while waiting for the ocr."""
    # Including the 1px border. Results in 8px on all sides, letters already contain about 1px of space on the sides.
    PADDING_X = 8
    PADDING_Y = 9

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool |
            Qt.WindowType.X11BypassWindowManagerHint |
            Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self._content = None
        self._text_opacity = FETCHING_MIN_OPACITY
        # a sine curve starts at the first value, reaches the second one after half of the time and then returns
        self._animation = Animation(self, FETCHING_PULSE_MS, FETCHING_MIN_OPACITY, FETCHING_MAX_OPACITY,
                                    self._set_text_opacity, QEasingCurve.Type.SineCurve, is_endless=True)

    def start(self):
        """Has to be called before showing the window."""
        self._content = EntryContent(
            f'<div style="font-size:{config.font_size_definitions}px; white-space:nowrap;">{FETCHING_MESSAGE}</div>')
        self._content.set_width(self._content.natural_width, self.devicePixelRatioF())
        # only the 'g' goes below the baseline, so the bottom would look too large with the full padding
        descender_correction = round(config.font_size_definitions * 0.15)
        self.setFixedSize(self._content.natural_width + 2 * self.PADDING_X,
                          self._content.height + 2 * self.PADDING_Y - descender_correction)
        self._animation.start()

    def stop(self):
        self._animation.stop()

    def _set_text_opacity(self, opacity: float):
        self._text_opacity = opacity
        self.update()

    def paintEvent(self, event):
        background = QColor(config.color_background)
        background.setAlpha(config.background_opacity)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#555"))
        painter.setBrush(background)
        painter.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 8, 8)
        if self._content:
            painter.setOpacity(self._text_opacity)
            painter.translate(self.PADDING_X, self.PADDING_Y - self._content.top)
            self._content.draw(painter)
        painter.end()


class PopupFrame(QWidget):
    """
    Draws the background and border of the popup, including the tabs of the dictionaries on top of it.
    The active tab is connected to the popup.
    """
    BORDER = 1
    CORNER_RADIUS = 8
    MIN_TAB_WIDTH = 40
    MAX_TAB_WIDTH = 180
    TAB_PADDING = 10
    TAB_HEIGHT = 17
    TAB_RADIUS = 6
    INACTIVE_TAB_OPACITY = 0.1  # of the foreground color on top of the background

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tab_labels: List[str] = []
        self._tab_edges: List[int] = [0]  # left edge of each tab and the right edge of the last one
        self._active_tab = 0

    def set_tabs(self, labels: List[str], active_tab: int):
        font = QFont(config.font_family)
        font.setPixelSize(CORNER_NUMBER_SIZE)
        metrics = QFontMetrics(font)
        widths = [max(self.MIN_TAB_WIDTH, min(metrics.horizontalAdvance(label) + 2 * self.TAB_PADDING + 2,
                                              self.MAX_TAB_WIDTH)) for label in labels]
        # shorten the longest names until all tabs fit into the popup
        max_width = self.MAX_TAB_WIDTH
        while sum(widths) > get_max_popup_width() - 2 * self.CORNER_RADIUS and max_width > self.MIN_TAB_WIDTH:
            max_width -= 1
            widths = [min(width, max_width) for width in widths]

        self._tab_edges = [0]
        for width in widths:
            self._tab_edges.append(self._tab_edges[-1] + width)
        self._tab_labels = labels
        self._active_tab = active_tab
        self.update()

    @property
    def tabs_height(self) -> int:
        return self.TAB_HEIGHT if self._tab_labels else 0

    @property
    def tabs_width(self) -> int:
        return self._tab_edges[-1]

    def _add_tab(self, path: QPainterPath, index: int, top: float):
        """Continues the path from the bottom left to the bottom right corner of a tab."""
        left, right = self._tab_edges[index], self._tab_edges[index + 1]
        path.lineTo(left, self.TAB_RADIUS)
        path.quadTo(left, 0, left + self.TAB_RADIUS, 0)
        path.lineTo(right - self.TAB_RADIUS, 0)
        path.quadTo(right, 0, right, self.TAB_RADIUS)
        path.lineTo(right, top)

    def _create_body_path(self, width: float, height: float) -> QPainterPath:
        radius = self.CORNER_RADIUS
        top = self.tabs_height
        path = QPainterPath()
        if self._tab_labels:
            path.moveTo(0, top)
            path.lineTo(self._tab_edges[self._active_tab], top)
            self._add_tab(path, self._active_tab, top)
        else:
            path.moveTo(0, radius)
            path.quadTo(0, 0, radius, 0)
        path.lineTo(width - radius, top)
        path.quadTo(width, top, width, top + radius)
        path.lineTo(width, height - radius)
        path.quadTo(width, height, width - radius, height)
        path.lineTo(radius, height)
        path.quadTo(0, height, 0, height - radius)
        path.closeSubpath()
        return path

    def paintEvent(self, event):
        background = QColor(config.color_background)
        background.setAlpha(config.background_opacity)
        overlay = QColor(config.color_foreground)
        overlay.setAlphaF(self.INACTIVE_TAB_OPACITY)
        border = QColor("#555")

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(0.5, 0.5)  # draws lines on whole pixels
        for index in range(len(self._tab_labels)):
            if index == self._active_tab:
                continue
            path = QPainterPath()
            path.moveTo(self._tab_edges[index], self.TAB_HEIGHT)
            self._add_tab(path, index, self.TAB_HEIGHT)
            painter.fillPath(path, background)
            painter.fillPath(path, overlay)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(border)
            painter.drawPath(path)

        # after the other tabs, because it is in front of them
        painter.setBrush(background)
        painter.setPen(border)
        painter.drawPath(self._create_body_path(self.width() - 1, self.height() - 1))

        painter.setOpacity(CORNER_NUMBER_OPACITY)
        for index, label in enumerate(self._tab_labels):
            left, right = self._tab_edges[index], self._tab_edges[index + 1]
            label = elide_text(label, CORNER_NUMBER_SIZE, right - left - 2 * self.TAB_PADDING)
            document = create_document(
                f'<div style="font-size:{CORNER_NUMBER_SIZE}px; white-space:nowrap;">{escape(label)}</div>')
            painter.save()
            painter.translate(round((left + right) / 2 - document.idealWidth() / 2),
                              round((self.TAB_HEIGHT - document.size().height()) / 2))
            draw_document(document, painter)
            painter.restore()
        painter.end()


class Popup(QWidget):
    def __init__(self, shared_state, input_loop):
        super().__init__()
        self._latest_data = None
        self._last_latest_data = None
        self._displayed_anki_version = 0
        self._data_lock = threading.Lock()
        self._previous_active_window_on_mac = None

        self.shared_state = shared_state
        self.input_loop = input_loop

        self.is_visible = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.process_latest_data_loop)
        self.timer.start(10)

        self.loading_cursor = LoadingCursor()
        self.fetching_window = FetchingWindow()
        self._is_fetching_window_visible = False
        load_pitch_accents()  # takes a moment, so don't do it during the first lookup

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool |
            Qt.WindowType.X11BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("background: transparent;")

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.frame = PopupFrame()
        main_layout.addWidget(self.frame)

        frame_layout = self.frame_layout = QVBoxLayout(self.frame)
        frame_layout.setSpacing(0)

        main_area_layout = QHBoxLayout()
        main_area_layout.setContentsMargins(0, 0, 0, 0)
        main_area_layout.setSpacing(0)
        frame_layout.addLayout(main_area_layout, 1)

        self.entry_list = EntryList()
        self.content_layout = QVBoxLayout(self.entry_list)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(0)
        self.content_layout.addStretch()  # keeps the entries at the top if the heisig panel is higher
        self.entry_viewport = EntryViewport(self.entry_list)
        self._visible_entries_height = 0
        main_area_layout.addWidget(self.entry_viewport, 1)

        self.heisig_panel = HeisigPanel()
        main_area_layout.addWidget(self.heisig_panel)

        self.status_bar = StatusBar()
        frame_layout.addWidget(self.status_bar)

        self.entry_widgets = []  # reused between lookups, surplus widgets are hidden
        self._displayed_entries = []
        self._selected_index = 0
        self._pages: List[ResultPage] = []
        self._search_text = ''
        self._active_tab = 0  # is kept for the next lookup
        self._anki_errors = queue.SimpleQueue()  # filled by background threads

        # only the first popup after pressing the scan hotkey fades in
        self._has_faded_in = False
        self._fade_animation = Animation(self, FADE_IN_MS, 0.0, 1.0, self.setWindowOpacity, QEasingCurve.Type.Linear)

        self._copy_animation = Animation(self, COPY_ANIMATION_MS, SELECTION_COPIED_ALPHA, SELECTION_ALPHA,
                                         self.entry_list.set_highlight_alpha)

        self.hide()

    def set_latest_data(self, pages, search_text):
        has_results = any(page.entries for page in pages or [])
        with self._data_lock:
            self._latest_data = (pages, search_text) if has_results else None

    def get_latest_data(self):
        with self._data_lock:
            return self._latest_data

    def process_latest_data_loop(self):
        latest_data = self.get_latest_data()
        # new anki words only show up after the popup was closed, to not reset the selection while it is being used
        is_outdated = not self.is_visible and self._displayed_anki_version != anki_words.version
        if latest_data and (latest_data != self._last_latest_data or is_outdated):
            # update popup content
            self._displayed_anki_version = anki_words.version
            self._pages, self._search_text = latest_data
            self._active_tab = min(self._active_tab, len(self._pages) - 1)
            self._display_active_page()
        self._last_latest_data = latest_data

        is_hotkey_down = self.input_loop.is_virtual_hotkey_down()
        if not is_hotkey_down:
            self._has_faded_in = False

        if self._latest_data and is_hotkey_down and config.is_enabled:
            self.show_popup()
        else:
            self.hide_popup()

        is_fetching = self.input_loop.is_waiting_for_ocr and not self.is_visible and config.is_enabled
        self.loading_cursor.set_active(is_fetching)

        self._process_selection_actions()
        self._show_anki_errors()
        self.status_bar.set_anki_online(anki_words.is_online)

        mouse_pos = QCursor.pos()
        self.move_to(mouse_pos.x(), mouse_pos.y())
        self._update_fetching_window(is_fetching, mouse_pos)

    def _display_active_page(self):
        labels = [self._get_dictionary_label(page.number) for page in self._pages]
        self.frame.set_tabs(labels if len(labels) > 1 else [], self._active_tab)
        margin = MARGIN + PopupFrame.BORDER
        self.frame_layout.setContentsMargins(margin, margin + self.frame.tabs_height, margin, margin)

        entries = self._pages[self._active_tab].entries
        entry_contents, new_size, status_content = self._calculate_content_and_size(entries, self._search_text)
        self._display_entries(entries, entry_contents)
        self.status_bar.set_content(status_content)
        self.setFixedSize(new_size)

    def _get_dictionary_label(self, number: int) -> str:
        if config.display_dictionary_names and self._pages:
            return self._pages[0].titles.get(number, str(number))
        return str(number)

    def _change_tab(self, offset: int):
        new_tab = max(0, min(self._active_tab + offset, len(self._pages) - 1))
        if new_tab != self._active_tab:
            self._active_tab = new_tab
            self._display_active_page()

    def _update_fetching_window(self, is_fetching: bool, mouse_pos: QPoint):
        if is_fetching:
            is_new = not self._is_fetching_window_visible
            if is_new:
                self.shared_state.screen_lock.acquire()  # prevents the window from being screenshotted
                self._is_fetching_window_visible = True
                self.fetching_window.start()
            self.fetching_window.move(
                self._calculate_position(mouse_pos.x(), mouse_pos.y(), self.fetching_window.size()))
            if is_new:
                self.fetching_window.show()
        elif self._is_fetching_window_visible:
            self.fetching_window.hide()
            self.fetching_window.stop()
            self._is_fetching_window_visible = False
            QTimer.singleShot(50, lambda: self._release_lock_safely())

    def _display_entries(self, entries, entry_contents):
        while len(self.entry_widgets) < len(entry_contents):
            widget = EntryWidget()
            self.content_layout.insertWidget(len(self.entry_widgets), widget)  # above the stretch
            self.entry_widgets.append(widget)

        for i, widget in enumerate(self.entry_widgets):
            if i < len(entry_contents):
                opacity = get_entry_opacity(entries[i]) if entries else 1.0  # there is still a text without entries
                widget.set_content(entry_contents[i], has_separator=i > 0, opacity=opacity)
            widget.setVisible(i < len(entry_contents))

        self._displayed_entries = entries
        # stays visible for all entries, so the popup doesn't change its size while moving the selection
        self.heisig_panel.setVisible(any(get_sidebar_kanji(entry) for entry in entries))
        self.entry_viewport.set_heights(sum(widget.total_height for widget in self.entry_widgets[:len(entry_contents)]),
                                        self._visible_entries_height)
        self._select_entry(0)

    def _get_entry_area(self, index: int) -> tuple[int, int]:
        """Returns the top and bottom of an entry inside of the list, without the separator."""
        bottom = sum(widget.total_height for widget in self.entry_widgets[:index + 1])
        widget = self.entry_widgets[index]
        return bottom - widget.total_height + widget.separator_height, bottom

    def _move_selection(self, offset: int):
        is_moving_up = offset < 0
        if self.entry_viewport.scroll_within_entry(*self._get_entry_area(self._selected_index), is_moving_up):
            return
        new_index = max(0, min(self._selected_index + offset, len(self._displayed_entries) - 1))
        if new_index != self._selected_index:
            self._select_entry(new_index, animate=True, is_moving_up=is_moving_up)

    def _select_entry(self, index: int, animate: bool = False, is_moving_up: bool = False):
        self._copy_animation.stop()
        self.entry_list.set_highlight_alpha(SELECTION_ALPHA)
        is_moving = animate and index != self._selected_index
        self._selected_index = index
        self.entry_list.set_highlight_visible(bool(self._displayed_entries))
        if self._displayed_entries:
            top, bottom = self._get_entry_area(index)
            self.entry_list.move_highlight(top, bottom, animate)
            self.entry_viewport.show_entry(top, bottom, animate, is_moving_up)
            self._update_key_hint()
            if is_moving:
                self.entry_list.fade_in_key_hint()
            self.heisig_panel.set_kanji(get_sidebar_kanji(self._displayed_entries[index]))

    @staticmethod
    def _create_key_hint(is_in_anki: bool) -> EntryContent:
        return EntryContent(f'<div style="font-size:{CORNER_NUMBER_SIZE}px; color:{config.color_highlight_word}; '
                            f'white-space:nowrap;">{escape(get_key_hint(is_in_anki))}</div>')

    def _update_key_hint(self):
        entry = self._displayed_entries[self._selected_index]
        content = self.entry_widgets[self._selected_index].content
        is_in_anki = bool(anki_words.get_note_ids(get_word(entry)))
        if not get_key_hint(is_in_anki):
            self.entry_list.set_key_hint(None)
            return

        key_hint = self._create_key_hint(is_in_anki)
        key_hint.set_width(key_hint.natural_width, self.devicePixelRatioF())
        offset = content.get_key_hint_offset(key_hint)
        if offset is None:
            self.entry_list.set_key_hint(None)
        else:
            self.entry_list.set_key_hint(key_hint, offset)

    def _show_anki_errors(self):
        while not self._anki_errors.empty():
            self._anki_errors.get_nowait()
            if self.is_visible:
                self.status_bar.show_message(ANKI_ERROR_MESSAGE)

    def _process_selection_actions(self):
        while True:
            try:
                action = self.input_loop.selection_actions.get_nowait()
            except queue.Empty:
                return
            if not self.is_visible:
                continue
            if action == 'tab_left':
                self._change_tab(-1)
            elif action == 'tab_right':
                self._change_tab(1)
            elif not self._displayed_entries:
                continue
            elif action == 'up':
                self._move_selection(-1)
            elif action == 'down':
                self._move_selection(1)
            elif action == 'copy':
                self._copy_selected_entry()
            elif action == 'dictionary':
                self._open_selected_entry_in_browser()
            elif action == 'anki':
                self._open_selected_entry_in_anki()

    def _copy_selected_entry(self):
        word = get_word(self._displayed_entries[self._selected_index])
        QApplication.clipboard().setText(word)
        logger.info(f"Copied to clipboard: {word}")

        self._copy_animation.start()
        self.status_bar.show_message(COPIED_MESSAGE)

    def _open_selected_entry_in_browser(self):
        word = get_word(self._displayed_entries[self._selected_index])
        url = config.dictionary_url.replace('{{word}}', quote(word, safe=''))
        logger.info(f"Opening {url}")
        if not QDesktopServices.openUrl(QUrl(url)):
            logger.warning("Could not open the browser.")

    def _open_selected_entry_in_anki(self):
        note_ids = anki_words.get_note_ids(get_word(self._displayed_entries[self._selected_index]))
        if not note_ids:
            self.status_bar.show_message(NO_ANKI_NOTES_MESSAGE)
            return

        def run():
            try:
                open_browser(note_ids)
            except AnkiError as e:
                logger.warning(f"Could not open the anki browser. {e}")
                self._anki_errors.put(e)

        threading.Thread(target=run, daemon=True, name="AnkiBrowser").start()  # anki might take a while to respond

    def _render_kanji_entry(self, entry: KanjiEntry):
        # Colors and sizes from config
        c_word = config.color_highlight_word
        c_read = config.color_highlight_reading
        c_text = config.color_foreground
        fs_head = config.font_size_header
        fs_def = config.font_size_definitions
        show_details = config.show_examples or config.show_components

        readings_str = ", ".join(entry.readings)
        readings_str = f"[{readings_str}]"

        header_html = f"""
                    <span style="font-size:{fs_head}px; color:{c_word}; padding-right: 8px;">{entry.character}</span>
                    <span style="font-size:{fs_head - 2}px; color:{c_read};"> {readings_str}</span>
        """

        meanings_str = ", ".join(entry.meanings)
        meanings_html = f'<span style="font-size:{fs_def}px; color:{c_text};"> {meanings_str}</span>'
        if config.compact_mode:
            meanings_html = f'{get_anki_marker(entry)}{meanings_html}'
        else:
            meanings_html = (f'<span style="font-size:{fs_def}px; color:{c_text};"> [字]</span>'
                             f'{get_anki_marker(entry)}<div>{meanings_html}</div>')

        examples_html = ""
        if config.show_examples:
            ex_parts = []
            for ex in entry.examples:
                part = (f"<span style='font-size:{fs_head - 2}px; color:{c_word}'>{ex['w']}</span> "
                        f"<span style='font-size:{fs_def}px; color:{c_read}'>[{ex['r']}]</span> "
                        f"<span style='font-size:{fs_def}px; color:{c_text}'>{ex['m']}</span>")
                ex_parts.append(part)
            if ex_parts:
                examples_html = f'<div>' \
                                f'{"; ".join(ex_parts)}</div>'

        components_html = ""
        if config.show_components:
            comp_parts = []
            for c in entry.components:
                part = (f"<span style='font-size:{fs_def}px; color:{c_word}'>{c.get('c', '')}</span> "
                        f"<span style='font-size:{fs_def}px; color:{c_text}'>{c.get('m', '')}</span>")
                comp_parts.append(part)
            if comp_parts:
                components_html = f'<div>{", ".join(comp_parts)}</div>'

        return f"""
        <div style="border: 1px solid {config.color_highlight_word};">
            {header_html}
            {meanings_html}
            {examples_html}
            {components_html}
        </div>
        """

    @staticmethod
    def _render_senses(senses: list) -> str:
        sense_parts = []
        for idx, sense in enumerate(senses):
            glosses = [format_gloss(gloss) for gloss in sense.get('glosses', [])]
            glosses_str = ""
            if glosses:
                glosses_str = ", ".join(glosses) if config.show_all_glosses else glosses[0]
            pos_list = sense.get('pos', [])
            tags_list = sense.get('tags', [])
            sense_html = f"<b>({idx + 1})</b> " if config.show_all_glosses else ""
            if config.show_pos and pos_list:
                pos_str = f' ({", ".join(pos_list)})'
                sense_html += f'<span style="color:{config.color_foreground}; opacity:0.7;"><i>{pos_str}</i></span> '
            if config.show_tags and tags_list:
                tags_str = f' [{", ".join(tags_list)}]'
                sense_html += f'<span style="color:{config.color_foreground}; font-size:{config.font_size_definitions - 2}px; opacity:0.7;">{tags_str}</span> '
            sense_html += glosses_str
            sense_parts.append(sense_html)
        separator = "; " if config.compact_mode else "<br>"
        return f'<span style="font-size:{config.font_size_definitions}px;">{separator.join(sense_parts)}</span>'

    def _calculate_content_and_size(self, entries: List[DictionaryEntry], search_text: str) -> tuple[
        List[EntryContent], QSize, StatusContent]:
        """Returns the laid out content of each entry, the resulting size of the popup and the content of the status bar."""
        pixel_ratio = self.devicePixelRatioF()
        common_pill = Pill("common", config.color_highlight_reading, pixel_ratio)
        entry_pills = []
        all_html_parts = []
        pitch_lines = []

        for entry in entries:
            if isinstance(entry, KanjiEntry):
                all_html_parts.append(self._render_kanji_entry(entry))
                pitch_lines.append(None)
                entry_pills.append([])
                continue

            accent = get_pitch_accent(entry.written_form, entry.reading) if config.show_pitch_accent else None
            pitch_lines.append(PitchLine(entry, accent))

            # --- HTML construction ---
            header_html = f'<span style="color: {config.color_highlight_word}; font-size:{config.font_size_header}px;">{entry.written_form}</span>'
            if entry.reading: header_html += f' <span style="color: {config.color_highlight_reading}; font-size:{config.font_size_header - 2}px;">[{entry.reading}]</span>'
            if entry.deconjugation_process and config.show_deconjugation:
                deconj_str = " ← ".join(p for p in entry.deconjugation_process if p)
                if deconj_str:
                    header_html += f' <span style="color:{config.color_foreground}; font-size:{config.font_size_definitions - 2}px; opacity:0.8;">({deconj_str})</span>'
            pills = []
            jlpt_level = get_jlpt_level(entry.written_form, entry.reading) if config.show_jlpt_level else None
            if jlpt_level:
                pills.append(Pill(f"jlpt n{jlpt_level}", config.color_highlight_word, pixel_ratio))
            if config.mark_common_words and is_common_word(entry):
                pills.append(common_pill)
            header_html += ''.join(f' {pill.html}' for pill in pills)
            entry_pills.append(pills)
            if config.show_frequency and entry.freq < 999_999:
                header_html += f' <span style="color:{config.color_foreground}; font-size:{config.font_size_definitions - 2}px; opacity:0.6;">#{entry.freq}</span>'
            header_html += get_anki_marker(entry)
            if entry.sections:
                definitions_html = ''
                for number, senses in entry.sections:
                    definitions_html += (f'{render_section_label(self._get_dictionary_label(number))}'
                                         f'<div>{self._render_senses(senses)}</div>')
            else:
                definitions_html = f'{" " if config.compact_mode else "<br>"}{self._render_senses(entry.senses)}'
            all_html_parts.append(f"{header_html}{definitions_html}")

        if not entries:
            all_html_parts.append(f'<div style="font-size:{config.font_size_definitions}px;">{NO_RESULTS_TEXT}</div>')
            pitch_lines.append(None)
            entry_pills.append([])

        border_width = PopupFrame.BORDER
        horizontal_padding = (MARGIN * 2) + (border_width * 2) + (MARGIN * 2)  # popup, border and entry
        vertical_padding = (MARGIN * 2) + (border_width * 2)

        max_heisig_kanji = max((len(get_sidebar_kanji(entry)) for entry in entries), default=0)
        if max_heisig_kanji:
            horizontal_padding += HeisigPanel.WIDTH

        # as wide as the widest entry, but not wider than the configured maximum
        max_content_width = get_max_popup_width() - horizontal_padding
        entry_contents = [EntryContent(html, pills, pitch_line, index) for index, (html, pills, pitch_line)
                          in enumerate(zip(all_html_parts, entry_pills, pitch_lines), start=1)]
        if not entries:
            entry_contents = [EntryContent(all_html_parts[0])]
        content_width = max(content.natural_width for content in entry_contents)
        min_status_width = StatusContent.get_min_width() - (HeisigPanel.WIDTH if max_heisig_kanji else 0)
        content_width = max(content_width, 200, min_status_width,
                            self._create_key_hint(config.anki_enabled).natural_width + 2 * MARGIN)
        # all tabs have to stay visible, even if this exceeds the maximum
        content_width = max(min(content_width, max_content_width),
                            self.frame.tabs_width + 2 * PopupFrame.CORNER_RADIUS - horizontal_padding)
        for content in entry_contents:
            content.set_width(content_width, pixel_ratio)

        final_height = sum(content.height + 2 * MARGIN for content in entry_contents)
        final_height += SEPARATOR_SIZE * (len(entry_contents) - 1)
        area_height = max(final_height, HeisigPanel.height_for(max_heisig_kanji))

        final_width = content_width + horizontal_padding
        status_width = final_width - (border_width * 2) - (MARGIN * 4)
        status_content = StatusContent(len(entries), search_text, status_width, pixel_ratio)
        fixed_height = SEPARATOR_SIZE + status_content.height + vertical_padding + self.frame.tabs_height
        self._visible_entries_height = min(area_height, get_max_popup_height() - fixed_height)

        final_size = QSize(final_width, self._visible_entries_height + fixed_height)
        return entry_contents, final_size, status_content

    def move_to(self, x, y):
        self.move(self._calculate_position(x, y, self.size()))

    @staticmethod
    def _calculate_position(x, y, popup_size: QSize) -> QPoint:
        cursor_point = QPoint(x, y)
        screen = QApplication.screenAt(cursor_point) or QApplication.primaryScreen()
        screen_geo = screen.geometry()
        offset = 15

        ratio = screen.devicePixelRatio()
        x, y = magpie_manager.transform_raw_to_visual((int(x), int(y)), ratio)

        # --- Positioning logic based on mode ---
        mode = config.popup_position_mode

        if mode == 'visual_novel_mode':
            # --- Vertical Position (VN Mode) ---
            screen_height = screen_geo.height()
            cursor_y_in_screen = y - screen_geo.top()
            is_below = True
            if cursor_y_in_screen > (2 * screen_height / 3):  # Lower third
                is_below = False  # Place above
            elif cursor_y_in_screen < (screen_height / 3):  # Upper third
                is_below = True  # Place below
            else:  # Middle third
                is_below = cursor_y_in_screen < (screen_height / 2)
            final_y = (y + offset) if is_below else (y - popup_size.height() - offset)

            # Vertical Push
            if final_y < screen_geo.top(): final_y = screen_geo.top()
            if final_y + popup_size.height() > screen_geo.bottom():
                final_y = screen_geo.bottom() - popup_size.height()

            # --- Horizontal Position (VN Mode) ---
            screen_width = screen_geo.width()
            cursor_x_in_screen = x - screen_geo.left()
            # Define anchor points for interpolation
            pos_right = x + offset
            pos_center = x - popup_size.width() / 2.0
            pos_left = x - popup_size.width() - offset

            # Interpolate smoothly between right, center, and left alignment
            if cursor_x_in_screen < screen_width / 2.0:
                ratio = cursor_x_in_screen / (screen_width / 2.0)
                final_x = pos_right * (1 - ratio) + pos_center * ratio
            else:
                ratio = (cursor_x_in_screen - (screen_width / 2.0)) / (screen_width / 2.0)
                final_x = pos_center * (1 - ratio) + pos_left * ratio

        elif mode == 'flip_horizontally':
            # X: Flip, Y: Push
            preferred_x = x + offset
            final_x = preferred_x if preferred_x + popup_size.width() <= screen_geo.right() else x - popup_size.width() - offset

            final_y = y + offset
            if final_y + popup_size.height() > screen_geo.bottom(): final_y = screen_geo.bottom() - popup_size.height()
            if final_y < screen_geo.top(): final_y = screen_geo.top()

        elif mode == 'flip_vertically':
            # X: Push, Y: Flip
            final_x = x + offset
            if final_x + popup_size.width() > screen_geo.right(): final_x = screen_geo.right() - popup_size.width()
            if final_x < screen_geo.left(): final_x = screen_geo.left()

            preferred_y = y + offset
            final_y = preferred_y if preferred_y + popup_size.height() <= screen_geo.bottom() else y - popup_size.height() - offset

        else:  # 'flip_both'
            # X: Flip
            preferred_x = x + offset
            final_x = preferred_x if preferred_x + popup_size.width() <= screen_geo.right() else x - popup_size.width() - offset

            # Y: Flip
            preferred_y = y + offset
            final_y = preferred_y if preferred_y + popup_size.height() <= screen_geo.bottom() else y - popup_size.height() - offset

        # Final clamp to ensure the popup is always fully visible.
        # This acts as a safeguard against any edge cases.
        final_x = max(screen_geo.left(), min(final_x, screen_geo.right() - popup_size.width()))
        final_y = max(screen_geo.top(), min(final_y, screen_geo.bottom() - popup_size.height()))

        return QPoint(int(final_x), int(final_y))

    def hide_popup(self):
        # logger.debug(f"hide_popup triggered while visibility:{self.is_visible}")
        if not self.is_visible:
            return
        self.hide()
        self.is_visible = False
        self.input_loop.is_popup_visible = False
        QTimer.singleShot(50, lambda: self._release_lock_safely())  # prevent popup from being screenshotted
        self._restore_focus_on_mac()

    def _release_lock_safely(self):
        logger.debug("releasing lock...")
        self.shared_state.screen_lock.release()
        logger.debug("...successfully released lock by popup")

    def show_popup(self):
        # logger.debug(f"show_popup triggered while visibility:{self.is_visible}")
        if self.is_visible:
            return
        logger.debug("show_popup acquiring lock...")
        self.shared_state.screen_lock.acquire()
        logger.debug("...successfully acquired lock by show_popup")

        self._select_entry(0)  # every new scan starts at the first entry
        self.status_bar.hide_message()
        self._store_active_window_on_mac()
        should_fade_in = not self._has_faded_in
        if should_fade_in:
            self._has_faded_in = True
            if config.animations:
                self.setWindowOpacity(0.0)  # already before showing it to prevent flickering
        self.show()
        if should_fade_in:
            self._fade_animation.start()
        if IS_MACOS:
            self.raise_()

        self.is_visible = True
        self.input_loop.is_popup_visible = True

    def reapply_settings(self):
        logger.debug("Popup: Re-applying settings.")
        self.frame.update()
        self._last_latest_data = None  # rebuild the content even if the looked up word stays the same

    def _store_active_window_on_mac(self):
        """Store the currently active window for focus restoration (macOS only)."""
        if not IS_MACOS or not Quartz:
            return

        try:
            # Get the currently active application
            active_app = Quartz.NSWorkspace.sharedWorkspace().frontmostApplication()
            if active_app:
                # Store the application reference instead of trying to get the window
                # We'll use the application to restore focus later
                self._previous_active_window_on_mac = active_app
        except Exception as e:
            logger.warning(f"Failed to store active window: {e}")
            self._previous_active_window_on_mac = None

    def _restore_focus_on_mac(self):
        """Restore focus to the previously active application (macOS only)."""
        if not IS_MACOS or not Quartz or not self._previous_active_window_on_mac:
            return

        try:
            # Activate the previously active application
            self._previous_active_window_on_mac.activateWithOptions_(Quartz.NSApplicationActivateAllWindows)
        except Exception as e:
            logger.warning(f"Failed to restore focus: {e}")
        finally:
            # Clear the stored application reference
            self._previous_active_window_on_mac = None
