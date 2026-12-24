# meikipop/dictionary/heisig.py
import csv
import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List

from meikipop.utils.paths import paths

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HeisigKanji:
    character: str
    keyword: str
    frame: int


@lru_cache(maxsize=None)
def _load_heisig_kanji() -> Dict[str, HeisigKanji]:
    """Loads the kanji of 'Remembering the Kanji' (6th edition), see https://github.com/cartolad/rtk-kanji-bank"""
    kanji = {}
    try:
        with open(paths.get_resource_path('rtk.csv'), encoding='utf-8', newline='') as f:
            for row in csv.DictReader(f):
                # a few rows contain multiple variants of the same kanji, separated by a space
                for character in row['character'].split():
                    kanji[character] = HeisigKanji(character, row['keyword'], int(row['frame']))
    except OSError:
        logger.exception("Could not load heisig kanji.")
    return kanji


def get_heisig_kanji(word: str) -> List[HeisigKanji]:
    """Returns the heisig kanji of a word in order of appearance. Repeated kanji are only returned once."""
    heisig_kanji = _load_heisig_kanji()
    return [heisig_kanji[character] for character in dict.fromkeys(word) if character in heisig_kanji]
