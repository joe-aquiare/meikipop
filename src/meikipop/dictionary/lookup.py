# lookup.py
import json
import logging
import math
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Tuple

from meikipop.config.config import config, MAX_DICT_ENTRIES
from meikipop.dictionary.customdict import Dictionary, WRITTEN_FORM_INDEX, READING_INDEX, FREQUENCY_INDEX, ENTRY_ID_INDEX, DEFAULT_FREQ
from meikipop.dictionary import manager
from meikipop.dictionary.deconjugator import Deconjugator, Form
from meikipop.dictionary.manager import DictionaryInfo, LoadedDictionary
from meikipop.dictionary.pitch_accent import to_hiragana
from meikipop.utils.paths import paths

KANJI_REGEX = re.compile(r'[\u4e00-\u9faf]')
JAPANESE_SEPARATORS = {
    "、", "。", "「", "」", "｛", "｝", "（", "）", "【", "】",
    "『", "』", "〈", "〉", "《", "》", "：", "・", "／",
    "…", "︙", "‥", "︰", "＋", "＝", "－", "÷", "？", "！",
    "．", "～", "―", "!", "?",
}

logger = logging.getLogger(__name__)


@dataclass
class DictionaryEntry:
    id: int
    written_form: str
    reading: str  # empty when written_form is already kana
    senses: list
    freq: int
    deconjugation_process: tuple
    priority: float = 0.0
    match_len: int = 0
    # (number of the dictionary, senses), only used if the results of multiple dictionaries are combined
    sections: List[Tuple[int, list]] = field(default_factory=list)


@dataclass
class KanjiEntry:
    character: str
    meanings: List[str]
    readings: List[str]
    components: List[Dict[str, str]]
    examples: List[Dict[str, str]]


@dataclass
class ResultPage:
    """The results of one dictionary or the combined results of all dictionaries."""
    number: int  # of the dictionary, 0 if combined
    entries: list
    titles: Dict[int, str] = field(default_factory=dict)  # of all dictionaries by number


class Lookup(threading.Thread):
    def __init__(self, shared_state, popup_window):
        super().__init__(daemon=True, name="Lookup")
        self.shared_state = shared_state
        self.popup_window = popup_window
        self.last_hit_result = None

        self.lookup_cache: OrderedDict = OrderedDict()
        self.CACHE_SIZE = 500

        self.dictionaries: List[LoadedDictionary] = manager.load_dictionaries()
        if not self.dictionaries:
            logger.error("No dictionary could be loaded. Add one in the settings or run 'meikipop build-dict'.")
        self.deconjugator = Deconjugator(self._load_deconjugator_rules())

    @staticmethod
    def _load_deconjugator_rules() -> List[dict]:
        with open(os.path.join(paths.main_dir, 'scripts', 'deconjugator.json'), encoding='utf-8') as f:
            return json.load(f)

    def apply_dictionaries(self, infos: List[DictionaryInfo], report: Callable[[str], None]):
        """Installs, loads and removes dictionaries. Can take a while. Raises a DictionaryError."""
        self.dictionaries = manager.apply_changes(infos, self.dictionaries, report)
        self.clear_cache()

    def clear_cache(self):
        self.lookup_cache = OrderedDict()
        self.last_hit_result = None  # look up the same word again

    def run(self):
        logger.debug("Lookup thread started.")
        while self.shared_state.running:
            try:
                hit_result = self.shared_state.lookup_queue.get()
                if not self.shared_state.running: break
                logger.debug("Lookup: Triggered")

                # skip lookup if hit_result didnt change
                if hit_result == self.last_hit_result:
                    continue
                self.last_hit_result = hit_result

                lookup_result = self.lookup(self.last_hit_result) if self.last_hit_result else None
                search_text = self.get_search_text(self.last_hit_result) if self.last_hit_result else ''
                self.popup_window.set_latest_data(lookup_result, search_text)
            except:
                logger.exception("An unexpected error occurred in the lookup loop. Continuing...")
        logger.debug("Lookup thread stopped.")

    @staticmethod
    def get_search_text(lookup_string: str) -> str:
        """Returns the part of the lookup string that is actually searched in the dictionary."""
        text = lookup_string.strip()
        text = text[:config.max_lookup_length]
        for i, ch in enumerate(text):
            if ch in JAPANESE_SEPARATORS:
                return text[:i]
        return text

    def lookup(self, lookup_string: str) -> List[ResultPage]:
        if not lookup_string:
            return []
        logger.info(f"Looking up: {lookup_string}")  # keep at info level so people know whats up

        text = self.get_search_text(lookup_string)
        if not text:
            return []

        if text in self.lookup_cache:
            self.lookup_cache.move_to_end(text)
            return self.lookup_cache[text]

        cache = self.lookup_cache  # might be replaced in the meantime, then this result is outdated
        dictionaries = self.dictionaries
        forms = self._get_forms(text)
        results = [self._do_lookup(item.dictionary, text, forms, dictionaries) for item in dictionaries]
        titles = {item.number: item.info.display_name for item in dictionaries}
        if config.combine_dictionaries:
            kanji = next((k for k in (self._get_kanji_entry(item.dictionary, text) for item in dictionaries) if k), [])
            pages = [ResultPage(0, self._combine(dictionaries, results)[:MAX_DICT_ENTRIES] + kanji, titles)]
        else:
            pages = [ResultPage(item.number, entries[:MAX_DICT_ENTRIES] + self._get_kanji_entry(item.dictionary, text),
                                titles)
                     for item, entries in zip(dictionaries, results)]

        cache[text] = pages
        if len(cache) > self.CACHE_SIZE:
            cache.popitem(last=False)
        return pages

    @staticmethod
    def _get_kanji_entry(dictionary: Dictionary, text: str) -> List[KanjiEntry]:
        """Returns the kanji entry for the first character if applicable."""
        if not config.show_kanji or not KANJI_REGEX.match(text[0]):
            return []
        kd = dictionary.kanji_entries.get(text[0])
        if not kd:
            return []
        return [KanjiEntry(
            character=kd['character'],
            meanings=kd['meanings'],
            readings=kd['readings'],
            components=kd.get('components', []),
            examples=kd.get('examples', []),
        )]

    @staticmethod
    def _combine(dictionaries: List[LoadedDictionary], results: List[List[DictionaryEntry]]) -> List[DictionaryEntry]:
        """Words that exist in multiple dictionaries become a single entry with one section for each dictionary."""
        combined: Dict[Tuple[str, str], DictionaryEntry] = {}
        for item, entries in zip(dictionaries, results):
            for entry in entries:
                key = entry.written_form, to_hiragana(entry.reading)
                existing = combined.get(key)
                if not existing:
                    entry.sections = [(item.number, entry.senses)]
                    combined[key] = entry
                    continue
                if existing.sections[-1][0] == item.number:  # the readings only differ in hiragana and katakana
                    existing.sections[-1][1].extend(entry.senses)
                else:
                    existing.sections.append((item.number, entry.senses))
                existing.freq = min(existing.freq, entry.freq)
                existing.match_len = max(existing.match_len, entry.match_len)
                if entry.priority > existing.priority:
                    existing.priority = entry.priority
                    existing.deconjugation_process = entry.deconjugation_process
        if len(dictionaries) == 1:  # no need to show where the words come from
            for entry in combined.values():
                entry.sections = []
        # the sort is stable, so the order of the dictionaries decides if everything else is equal
        return sorted(combined.values(), key=lambda e: (-e.match_len, -e.priority))

    def _get_forms(self, text: str) -> List[Tuple[str, List[Form]]]:
        """Returns all prefixes of the text (longest first) and their deconjugated forms."""
        forms = []
        for prefix_len in range(len(text), 0, -1):
            prefix = text[:prefix_len]
            prefix_forms = self.deconjugator.deconjugate(prefix)
            prefix_forms.add(Form(text=prefix))
            forms.append((prefix, list(prefix_forms)))
        return forms

    @staticmethod
    def _has_required_pos(required_pos: str, all_pos: set, form_text: str) -> bool:
        if required_pos in all_pos:
            return True
        # yomitan dictionaries usually don't distinguish between the types of godan and suru verbs
        if required_pos.startswith('v5'):
            return 'v5' in all_pos
        return required_pos.startswith('vs-') and 'vs' in all_pos and form_text.endswith('する')

    def _do_lookup(self, dictionary: Dictionary, text: str, all_forms: List[Tuple[str, List[Form]]],
                   dictionaries: List[LoadedDictionary]) -> List[DictionaryEntry]:
        """
        Look up every form of every prefix of `text` in the kanji / kana maps of a single dictionary.

        Collected results are keyed by (written_form, reading) to merge duplicate
        map entries that resolve to the same display pair. The final list is
        sorted by (match_length DESC, priority DESC).
        """
        # entry_id -> (map_entry, form, match_len)
        collected: Dict[int, Tuple[tuple, Form, int]] = {}
        found_primary_match = False

        for prefix, forms in all_forms:
            prefix_len = len(prefix)
            prefix_hits = []

            for form in forms:
                map_entries = self._get_map_entries(dictionary, form.text)
                if not map_entries:
                    continue

                for map_entry in map_entries:
                    written = map_entry[WRITTEN_FORM_INDEX]
                    entry_id = map_entry[ENTRY_ID_INDEX]

                    if written is None and KANJI_REGEX.search(form.text):
                        logger.warning(f"Skipping malformed dictionary entry: kanji key '{form.text}'")
                        continue

                    # POS validation: if the deconjugator tagged this form,
                    # the entry must contain that part-of-speech.
                    if form.tags:
                        required_pos = form.tags[-1]
                        entry_senses = dictionary.entries.get(entry_id, [])
                        all_pos = {p for s in entry_senses for p in s['pos']}
                        if not self._has_required_pos(required_pos, all_pos, form.text):
                            logger.debug(
                                f"Pruning id={entry_id} ({written}): "
                                f"required POS '{required_pos}' not in {all_pos}"
                            )
                            continue

                    # Kana-only prefix filter: once a primary match with kanji
                    # exists, suppress kana-path entries that have a kanji form
                    if found_primary_match and not KANJI_REGEX.search(prefix):
                        if written and KANJI_REGEX.search(written):
                            continue

                    prefix_hits.append((map_entry, form))

            if prefix_hits:
                if not found_primary_match:
                    found_primary_match = True

                for map_entry, form in prefix_hits:
                    entry_id = map_entry[ENTRY_ID_INDEX]
                    if entry_id not in collected:
                        collected[entry_id] = (map_entry, form, prefix_len)

        return self._format_and_sort(dictionary, list(collected.values()), text, dictionaries)

    def _get_map_entries(self, dictionary: Dictionary, text: str) -> List[tuple]:
        """
        Look up `text` in lookup_map with hira↔kata fallback.
        Kanji and kana strings never share keys so a single map suffices.
        """
        result = dictionary.lookup_map.get(text, [])
        if result:
            return list(result)
        kata = self._hira_to_kata(text)
        if kata != text:
            result = dictionary.lookup_map.get(kata, [])
            if result:
                return list(result)
        hira = self._kata_to_hira(text)
        if hira != text:
            result = dictionary.lookup_map.get(hira, [])
            if result:
                return list(result)
        return []

    @staticmethod
    def _get_freq(map_entry: tuple, written: str, reading: str, dictionaries: List[LoadedDictionary]) -> int:
        """Many dictionaries contain no frequencies, so use the ones of the other dictionaries in this case."""
        freq = map_entry[FREQUENCY_INDEX]
        if freq < DEFAULT_FREQ:
            return freq
        return min((other[FREQUENCY_INDEX] for item in dictionaries
                    for other in item.dictionary.lookup_map.get(written, [])
                    if other[WRITTEN_FORM_INDEX] == written
                    and to_hiragana(other[READING_INDEX] or '') == to_hiragana(reading)), default=freq)

    @staticmethod
    def _remove_duplicate_senses(senses: list) -> list:
        """Some yomitan dictionaries repeat the definitions for each spelling of a word."""
        unique = {}
        for sense in senses:
            unique.setdefault((tuple(sense.get('glosses', [])), tuple(sense.get('pos', []))), sense)
        return list(unique.values())

    def _format_and_sort(
        self,
        dictionary: Dictionary,
        raw: List[Tuple[tuple, Form, int]],
        original_lookup: str,
        dictionaries: List[LoadedDictionary],
    ) -> List[DictionaryEntry]:
        """
        Merge map entries that share (written_form, reading) across different
        deconjugation paths, compute priority, then sort and return DictionaryEntry list.
        """
        # Key: (written_form, reading)  Value: accumulated data dict
        merged: Dict[Tuple[str, str], dict] = {}

        for map_entry, form, match_len in raw:
            written  = map_entry[WRITTEN_FORM_INDEX]
            reading  = map_entry[READING_INDEX] or ''
            if reading == written:
                reading = ''  # some yomitan dictionaries repeat words that are written in kana
            freq     = self._get_freq(map_entry, written, reading, dictionaries)
            entry_id = map_entry[ENTRY_ID_INDEX]

            entry_senses = dictionary.entries.get(entry_id, [])
            priority     = self._calculate_priority(written, freq, form, match_len, original_lookup)

            key = (written, reading)
            if key not in merged:
                merged[key] = {
                    'id':                    entry_id,
                    'written_form':          written,
                    'reading':               reading,
                    'senses':                list(entry_senses),
                    'freq':                  freq,
                    'deconjugation_process': form.process,
                    'priority':              priority,
                    'match_len':             match_len,
                }
            else:
                # Same (written_form, reading) reached via a different deconjugation path
                # or from a different entry ID (genuine homograph with identical display forms).
                # Merge senses from the other entry and keep the best freq/priority/match_len.
                cur = merged[key]
                if entry_id != cur['id']:
                    cur['senses'].extend(entry_senses)
                if priority > cur['priority']:
                    cur['priority']              = priority
                    cur['id']                    = entry_id
                    cur['deconjugation_process'] = form.process
                if freq < cur['freq']:
                    cur['freq'] = freq
                if match_len > cur['match_len']:
                    cur['match_len'] = match_len

        sorted_entries = sorted(
            merged.values(),
            key=lambda x: (x['match_len'], x['priority']),
            reverse=True,
        )

        results = []
        for d in sorted_entries:
            results.append(DictionaryEntry(
                id=d['id'],
                written_form=d['written_form'],
                reading=d['reading'],
                senses=self._remove_duplicate_senses(d['senses']),
                freq=d['freq'],
                deconjugation_process=d['deconjugation_process'],
                priority=d['priority'],
                match_len=d['match_len'],
            ))
        return results

    def _calculate_priority(
        self,
        written_form: str,
        freq: int,
        form: Form,
        match_len: int,
        original_lookup: str,
    ) -> float:
        priority = float(match_len)

        # Frequency: log scale maps rank 1..999_999 evenly to ~0..10
        # rank 1 → ~10, rank 1000 → ~5, rank 50000 → ~2.8, rank 999_999 → 0
        if freq < DEFAULT_FREQ:
            priority += 10.0 * (1.0 - math.log(freq) / math.log(DEFAULT_FREQ))

        # Kana vs kanji preference
        original_is_kana = not KANJI_REGEX.search(original_lookup)
        written_is_kana = not KANJI_REGEX.search(written_form) if written_form else True

        if original_is_kana:
            # Kana-only entry looked up via kana: small bonus
            if written_is_kana and not form.process:
                priority += 3.0

        # Deconjugation cost
        priority -= len(form.process)

        return priority

    def _hira_to_kata(self, text: str) -> str:
        res = []
        for c in text:
            code = ord(c)
            res.append(chr(code + 0x60) if 0x3041 <= code <= 0x3096 else c)
        return ''.join(res)

    def _kata_to_hira(self, text: str) -> str:
        res = []
        for c in text:
            code = ord(c)
            if   0x30A1 <= code <= 0x30F6: res.append(chr(code - 0x60))
            elif code == 0x30FD:           res.append('\u309D')  # ヽ → ゝ
            elif code == 0x30FE:           res.append('\u309E')  # ヾ → ゞ
            else:                          res.append(c)
        return ''.join(res)
