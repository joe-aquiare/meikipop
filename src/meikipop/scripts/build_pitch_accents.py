"""
build_pitch_accents.py
Extracts the pitch accents of UniDic (https://clrd.ninjal.ac.jp/unidic/) into resources/pitch_accents.tsv.gz.
The download is cached in the user cache directory and reused on subsequent runs.
"""

import csv
import gzip
import os
import re
import struct
import sys
import zipfile
from collections import defaultdict
from typing import Dict, Iterator, List, Optional, Tuple

import requests

from meikipop.dictionary.pitch_accent import PITCH_ACCENTS_FILE, split_morae, to_hiragana
from meikipop.utils.paths import paths

UNIDIC_URL = 'https://clrd.ninjal.ac.jp/unidic_archive/cwj/2.1.2/unidic-mecab-2.1.2_bin.zip'

# column names by number of columns
_COMMON = 'pos1 pos2 pos3 pos4 cType cForm lForm lemma orth pron orthBase pronBase goshu iType iForm fType fForm '
SCHEMAS = {
    26: (_COMMON + 'kana kanaBase form formBase iConType fConType aType aConType aModType').split(),  # 2.1.2
    29: (_COMMON + 'iConType fConType type kana kanaBase form formBase aType aConType aModType lid lemma_id').split(),
}

MECAB_MAGIC = 0xef718f77
MECAB_HEADER_SIZE = 72

# parts of words and symbols, their accents would be mixed up with those of words with the same spelling
IGNORED_POS = {'接頭辞', '接尾辞', '助詞', '助動詞', '記号', '補助記号', '空白'}
KANA_REGEX = re.compile(r'[ぁ-ゖァ-ヺー]+')
JAPANESE_REGEX = re.compile(r'[ぁ-ゖァ-ヺ\u3400-\u9fff々\U00020000-\U0003ffff]')

# well known accents to notice if the format of the data is not what we expect
EXPECTED_ACCENTS = {('箸', 'はし'): 1, ('橋', 'はし'): 2, ('雨', 'あめ'): 1, ('飴', 'あめ'): 0, ('桜', 'さくら'): 0,
                    ('心', 'こころ'): 2, ('食べる', 'たべる'): 2, ('男', 'おとこ'): 3}

# {(word, reading): {tier: {lemma: accent}}}
Candidates = Dict[Tuple[str, str], Dict[int, Dict[str, int]]]


def download(url: str) -> str:
    path = os.path.join(paths.cache_dir, url.rsplit('/', 1)[1])
    if os.path.exists(path):
        print(f"  Using cached {path}")
        return path
    print(f"  Downloading {url} ...")
    os.makedirs(paths.cache_dir, exist_ok=True)
    with requests.get(url, timeout=120, stream=True) as response:
        response.raise_for_status()
        size = 0
        with open(path + '.part', 'wb') as f:
            for chunk in response.iter_content(1024 * 1024):
                f.write(chunk)
                size += len(chunk)
                print(f"\r  {size // (1024 * 1024)} MB", end='', flush=True)
    print()
    os.replace(path + '.part', path)
    return path


def read_sys_dic(path: str) -> bytes:
    """Reads the compiled mecab dictionary from a UniDic zip or directly from a sys.dic file."""
    if not zipfile.is_zipfile(path):
        with open(path, 'rb') as f:
            return f.read()
    with zipfile.ZipFile(path) as z:
        name = next((n for n in z.namelist() if n.rsplit('/', 1)[-1] == 'sys.dic'), None)
        if not name:
            raise ValueError(f"No sys.dic found in {path}")
        return z.read(name)


def iterate_features(sys_dic: bytes) -> Iterator[str]:
    """A sys.dic consists of a header, a double array, tokens and the null terminated features of all words."""
    if len(sys_dic) < MECAB_HEADER_SIZE:
        raise ValueError("Not a mecab dictionary")
    header = struct.unpack_from('<10I', sys_dic)
    if header[0] ^ MECAB_MAGIC != len(sys_dic):
        raise ValueError("Not a mecab dictionary")
    charset = sys_dic[40:MECAB_HEADER_SIZE].split(b'\0')[0].decode().lower()
    if charset not in ('utf-8', 'utf8'):
        raise ValueError(f"Unsupported charset '{charset}'")

    double_array_size, tokens_size, features_size = header[6:9]
    start = MECAB_HEADER_SIZE + double_array_size + tokens_size
    end = start + features_size
    while start < end:
        feature_end = sys_dic.find(b'\0', start, end)
        if feature_end == -1:
            feature_end = end
        if feature_end > start:
            yield sys_dic[start:feature_end].decode('utf-8')
        start = feature_end + 1


def collect_candidates(features: Iterator[str]) -> Candidates:
    candidates: Candidates = defaultdict(lambda: defaultdict(dict))
    for row in csv.reader(features):
        schema = SCHEMAS.get(len(row))
        if not schema:
            continue
        entry = dict(zip(schema, row))
        # there can be multiple accents, the most common one comes first
        accent = entry['aType'].split(',')[0]
        if not accent.isdigit() or entry['pos1'] in IGNORED_POS:
            continue
        accent = int(accent)
        lemma = entry['lemma'].split('-')[0]  # some have a suffix like 'クリエイティブ-creative'

        # words win over names, spellings that are only known from the lemma come last
        is_name = entry['pos2'] == '固有名詞'
        for tier, word, kana in ((1 if is_name else 0, entry['orthBase'], entry['kanaBase']),
                                 (3 if is_name else 2, lemma, entry['lForm'])):
            if JAPANESE_REGEX.search(word) and KANA_REGEX.fullmatch(kana) and accent <= len(split_morae(kana)):
                candidates[word, to_hiragana(kana)][tier].setdefault(lemma, accent)
    return candidates


def choose_accent(word: str, tiers: Dict[int, Dict[str, int]]) -> Optional[int]:
    accents = tiers[min(tiers)]
    if len(set(accents.values())) == 1:
        return next(iter(accents.values()))
    # Different words share this spelling and reading, e.g. はし. No accent is better than a wrong one.
    return accents.get(word)


def build(path: str) -> Dict[Tuple[str, str], int]:
    candidates = collect_candidates(iterate_features(read_sys_dic(path)))
    accents = {}
    for (word, reading), tiers in candidates.items():
        accent = choose_accent(word, tiers)
        if accent is not None:
            accents[word, reading] = accent
    return accents


def save(accents: Dict[Tuple[str, str], int], path: str):
    lines = (f'{word}\t{reading}\t{accent}\n' for (word, reading), accent in sorted(accents.items()))
    with open(path, 'wb') as f, gzip.GzipFile(filename='', fileobj=f, mode='wb', mtime=0) as g:
        g.write(''.join(lines).encode('utf-8'))


def main(args: Optional[List[str]] = None):
    print("\n[1/3] Loading UniDic ...")
    path = args[0] if args else download(UNIDIC_URL)

    print("[2/3] Extracting pitch accents ...")
    accents = build(path)
    wrong = {key: accents.get(key) for key, accent in EXPECTED_ACCENTS.items() if accents.get(key) != accent}
    print(f"  {len(accents)} words, {len(EXPECTED_ACCENTS) - len(wrong)}/{len(EXPECTED_ACCENTS)} known accents correct")
    if wrong:
        print(f"  Unexpected accents: {wrong}")
    if len(wrong) > 2:
        sys.exit("The data doesn't look like expected. Nothing was saved.")

    print("[3/3] Saving ...")
    output_path = paths.get_resource_path(PITCH_ACCENTS_FILE)
    save(accents, output_path)
    print(f"  Saved {os.path.getsize(output_path) // 1024} KB to {output_path}\n  Restart meikipop to use them.")


if __name__ == '__main__':
    main(sys.argv[1:])
