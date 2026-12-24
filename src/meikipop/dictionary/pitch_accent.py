# meikipop/dictionary/pitch_accent.py
import gzip
import logging
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

from meikipop.utils.paths import paths

logger = logging.getLogger(__name__)

PITCH_ACCENTS_FILE = 'pitch_accents.tsv.gz'

# these belong to the mora of the preceding character
SMALL_KANA = set('ゃゅょぁぃぅぇぉゎャュョァィゥェォヮ')


def to_hiragana(text: str) -> str:
    return ''.join(chr(ord(c) - 0x60) if 'ァ' <= c <= 'ヶ' else c for c in text)


@lru_cache(maxsize=None)
def load_pitch_accents() -> Dict[Tuple[str, str], int]:
    """(word, hiragana reading) -> number of the last high mora, 0 if the pitch never drops"""
    accents = {}
    try:
        with gzip.open(paths.get_resource_path(PITCH_ACCENTS_FILE), 'rt', encoding='utf-8', newline='\n') as f:
            for line in f:
                word, reading, accent = line.rstrip('\n').split('\t')
                accents[word, reading] = int(accent)
        logger.info(f"Loaded {len(accents)} pitch accents.")
    except FileNotFoundError:
        logger.info("No pitch accents available. Run 'meikipop build-pitch-accents' to create them.")
    except (OSError, EOFError, ValueError):
        logger.exception("Could not load pitch accents.")
    return accents


def split_morae(kana: str) -> List[str]:
    morae = []
    for c in kana:
        if morae and c in SMALL_KANA:
            morae[-1] += c
        else:
            morae.append(c)
    return morae


def get_pitch_accent(word: str, reading: str) -> Optional[int]:
    """The reading may be empty if the word is already written in kana."""
    kana = reading or word
    accent = load_pitch_accents().get((word, to_hiragana(kana)))
    return accent if accent is not None and accent <= len(split_morae(kana)) else None


def get_pitch_levels(mora_count: int, accent: int) -> List[bool]:
    """Returns for each mora whether its pitch is high (tokyo dialect)."""
    if accent == 1:
        return [i == 0 for i in range(mora_count)]
    return [i > 0 and (accent == 0 or i < accent) for i in range(mora_count)]
