# meikipop/dictionary/anki.py
import html
import json
import logging
import math
import re
import threading
import time
from typing import Dict, List, Optional, Set, Tuple

import requests

from meikipop.config.config import config

logger = logging.getLogger(__name__)

ANKI_CONNECT_URL = 'http://127.0.0.1:8765'
ANKI_CONNECT_VERSION = 6

CONNECTION_CHECK_INTERVAL_SECONDS = 5  # only asks for the version of AnkiConnect
REFRESH_INTERVAL_SECONDS = 60  # reads the notes of the decks
NOTES_PER_REQUEST = 500


class AnkiError(Exception):
    """AnkiConnect could not be reached or returned an error."""


def invoke(action: str, **params):
    request = {'action': action, 'version': ANKI_CONNECT_VERSION, 'params': params}
    try:
        with requests.Session() as session:
            session.trust_env = False  # never send this through a proxy
            response = session.post(ANKI_CONNECT_URL, json=request, timeout=(3, 60))
            response.raise_for_status()
            return _get_result(response.json())
    except (requests.RequestException, ValueError) as e:
        raise AnkiError(f"Could not reach AnkiConnect: {e}") from e


def _get_result(response):
    if not isinstance(response, dict) or 'result' not in response:
        raise AnkiError(f"Unexpected response from AnkiConnect: {str(response)[:200]}")
    if response.get('error'):
        raise AnkiError(f"AnkiConnect returned an error: {response['error']}")
    return response['result']


def invoke_multi(action: str, all_params: List[dict]) -> list:
    """Executes the same action with different parameters in a single request."""
    if not all_params:
        return []
    actions = [{'action': action, 'version': ANKI_CONNECT_VERSION, 'params': params} for params in all_params]
    return [_get_result(response) for response in invoke('multi', actions=actions)]


def _quote(key: str, value: str) -> str:
    """Creates a term for the anki search, in which these characters have a special meaning."""
    return '"{}:{}"'.format(key, re.sub(r'([\\\\"*_])', r'\\\1', value))


def get_deck_names() -> List[str]:
    return sorted(invoke('deckNames'), key=str.lower)


def get_field_names(deck: str) -> List[str]:
    """Returns the fields of all note types that are used in a deck, including its subdecks."""
    models = invoke('modelNames')
    notes = invoke_multi('findNotes', [{'query': f"{_quote('deck', deck)} {_quote('note', model)}"} for model in models])
    used_models = [model for model, model_notes in zip(models, notes) if model_notes]
    fields = invoke_multi('modelFieldNames', [{'modelName': model} for model in used_models])
    return list(dict.fromkeys(field for model_fields in fields for field in model_fields))


def open_browser(note_ids: List[int]):
    """Opens the card browser of anki and shows only these notes."""
    invoke('guiBrowse', query=f"nid:{','.join(map(str, note_ids))}")


def get_configured_decks() -> List[Tuple[str, str]]:
    """Returns the deck and field names from the config."""
    try:
        return [(str(deck), str(field)) for deck, field in json.loads(config.anki_decks)]
    except (ValueError, TypeError):
        logger.warning(f"Ignoring invalid anki decks in config: {config.anki_decks}")
        return []


def set_configured_decks(decks: List[Tuple[str, str]]):
    config.anki_decks = json.dumps(decks, ensure_ascii=False)


def clean_field(value: str) -> str:
    """Removes everything from the content of a field that is not part of the word: html, furigana and sounds."""
    value = re.sub(r'<(rt|rp)\b.*?</\1>', '', value, flags=re.DOTALL | re.IGNORECASE)
    value = html.unescape(re.sub(r'<[^>]*>', '', value)).replace('\xa0', ' ')
    without_brackets = re.sub(r'\[[^\]]*\]', '', value)
    if without_brackets != value:
        without_brackets = re.sub(r'\s', '', without_brackets)  # furigana like ' 食[た]べ 物[もの]' needs spaces
    return without_brackets.strip()


class AnkiWords(threading.Thread):
    """Keeps the words of the configured decks in memory, because asking anki for each lookup would be too slow."""

    def __init__(self):
        super().__init__(daemon=True, name="AnkiWords")
        self.version = 0  # changes whenever the words change
        self._words: Dict[str, List[int]] = {}  # word -> ids of the notes that contain it
        self._notes: Dict[Tuple[str, str], Dict[int, str]] = {}  # (deck, field) -> note id -> word
        self._reload_event = threading.Event()
        self._is_forgetting_notes = False
        self._is_online: Optional[bool] = None  # None until the first connection check
        self._last_refresh_time = -math.inf

    def __contains__(self, word: str) -> bool:
        return config.anki_enabled and word in self._words

    @property
    def is_online(self) -> bool:
        """Whether AnkiConnect responded to the last connection check."""
        return config.anki_enabled and bool(self._is_online)

    def get_note_ids(self, word: str) -> List[int]:
        return self._words.get(word, []) if config.anki_enabled else []

    def reload(self):
        """Reads all notes again in the background, e.g. after the settings changed."""
        self._is_forgetting_notes = True
        self._reload_event.set()

    def run(self):
        while True:
            is_reloading = self._reload_event.is_set()
            self._reload_event.clear()
            try:
                self._check_connection()
                is_outdated = time.monotonic() - self._last_refresh_time >= REFRESH_INTERVAL_SECONDS
                if self._is_online and (is_reloading or is_outdated):
                    self._last_refresh_time = time.monotonic()
                    self._refresh()
            except AnkiError as e:
                logger.warning(f"Could not read anki decks, will try again. {e}")
            except Exception:
                logger.exception("An unexpected error occurred while reading anki decks. Continuing...")
            self._reload_event.wait(CONNECTION_CHECK_INTERVAL_SECONDS)

    def _check_connection(self):
        if not config.anki_enabled:
            self._is_online = None
            return
        try:
            invoke('version')
            if not self._is_online:
                logger.info("Connected to anki.")
            self._is_online = True
        except AnkiError as e:
            # anki is probably not running, the words that are already known are kept
            if self._is_online is not False:  # only log changes
                logger.info(f"Anki is offline. {e}")
            self._is_online = False

    def _refresh(self):
        if self._is_forgetting_notes:
            self._is_forgetting_notes = False
            self._notes = {}
        if not config.anki_enabled:
            return

        decks = get_configured_decks()
        self._notes = {key: notes for key, notes in self._notes.items() if key in decks}
        for deck, field in decks:
            self._refresh_deck(deck, field)
            if self._reload_event.is_set():
                return  # the settings changed in the meantime, start over
        self._publish()

    def _refresh_deck(self, deck: str, field: str):
        note_ids = invoke('findNotes', query=_quote('deck', deck))
        known_notes = self._notes.get((deck, field), {})
        existing_ids: Set[int] = set(note_ids)
        notes = {note_id: word for note_id, word in known_notes.items() if note_id in existing_ids}

        # only read new notes, because this is slow for large decks
        new_ids = [note_id for note_id in note_ids if note_id not in notes]
        for i in range(0, len(new_ids), NOTES_PER_REQUEST):
            for note in invoke('notesInfo', notes=new_ids[i:i + NOTES_PER_REQUEST]):
                if note:  # empty if the note got deleted in the meantime
                    notes[note['noteId']] = clean_field(note['fields'].get(field, {}).get('value', ''))
            if self._reload_event.is_set():
                return
            time.sleep(0.05)  # anki can't do anything else during requests
        self._notes[deck, field] = notes

    def _publish(self):
        words: Dict[str, List[int]] = {}
        for notes in self._notes.values():
            for note_id, word in notes.items():
                if word and note_id not in words.setdefault(word, []):  # decks can overlap
                    words[word].append(note_id)

        is_changed = words.keys() != self._words.keys()
        self._words = words
        if is_changed:
            self.version += 1
            logger.info(f"Found {len(words)} words in anki.")


anki_words = AnkiWords()
