# meikipop/dictionary/jlpt.py
import csv
import logging
import re
from functools import lru_cache
from typing import Dict, Optional, Tuple

from meikipop.dictionary.pitch_accent import to_hiragana
from meikipop.utils.paths import paths

logger = logging.getLogger(__name__)

KANA_REGEX = re.compile(r'[ぁ-ゖァ-ヺー]+')


@lru_cache(maxsize=None)
def load_jlpt_levels() -> Dict[Tuple[str, str], int]:
    """(word, hiragana reading) -> jlpt level from 5 (easiest) to 1"""
    levels = {}
    try:
        with open(paths.get_resource_path('jlpt.csv'), encoding='utf-8', newline='') as f:
            for row in csv.DictReader(f):
                level = int(row['Level'])
                # a few rows contain multiple words or readings, separated by a space
                for word in row['Kanji'].split():
                    for reading in row['Reading'].split():
                        if not KANA_REGEX.fullmatch(reading):
                            # some words that are written in kana have a comment instead of a reading
                            if not KANA_REGEX.fullmatch(word):
                                continue
                            reading = word
                        # words can be listed for multiple levels, use the one at which they are learned first
                        key = word, to_hiragana(reading)
                        levels[key] = max(level, levels.get(key, 0))
    except (OSError, KeyError, ValueError):
        logger.exception("Could not load jlpt levels.")
    return levels


def get_jlpt_level(word: str, reading: str) -> Optional[int]:
    """The reading may be empty if the word is already written in kana."""
    return load_jlpt_levels().get((word, to_hiragana(reading or word)))
