# meikipop/dictionary/manager.py
"""
Keeps track of the installed dictionaries. Each one is stored in its own file and dictionaries.json contains their order.
The default dictionary keeps its original location, because it is shared with the command line tools.
"""
import json
import logging
import os
import pickle
import uuid
import zipfile
from dataclasses import asdict, dataclass
from typing import Callable, Dict, List, Optional

from meikipop.config.config import DICT_PATH
from meikipop.dictionary.customdict import Dictionary
from meikipop.utils.paths import paths

logger = logging.getLogger(__name__)

DEFAULT_ID = 'default'
FORMAT_HTML = 'html'
FORMAT_TEXT = 'text'


class DictionaryError(Exception):
    """Something went wrong with a dictionary. The message is shown to the user."""


@dataclass
class DictionaryInfo:
    id: str
    title: str
    name: str = ''  # chosen by the user, replaces the title
    revision: str = ''
    entry_count: int = 0
    is_enabled: bool = True
    # only set until the dictionary is installed
    source_path: str = ''  # yomitan zip file
    source_format: str = FORMAT_HTML
    is_download: bool = False  # the default dictionary should be downloaded (again)

    @property
    def display_name(self) -> str:
        return self.name or self.title

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT_ID

    @property
    def is_pending(self) -> bool:
        return bool(self.source_path) or self.is_download

    @property
    def path(self) -> str:
        return DICT_PATH if self.is_default else os.path.join(_get_directory(), f'{self.id}.pkl')


@dataclass
class LoadedDictionary:
    number: int  # position in the list of all dictionaries, starting with 1
    info: DictionaryInfo
    dictionary: Dictionary


def _get_directory() -> str:
    return os.path.join(paths.data_dir, 'dictionaries')


def _get_registry_path() -> str:
    return os.path.join(paths.data_dir, 'dictionaries.json')


def create_default_info(is_download: bool = False) -> DictionaryInfo:
    return DictionaryInfo(DEFAULT_ID, "Default dictionary", is_download=is_download)


def load_registry() -> List[DictionaryInfo]:
    """Before the first change, there is only the default dictionary."""
    try:
        with open(_get_registry_path(), encoding='utf-8') as f:
            names = {'id', 'title', 'name', 'revision', 'entry_count', 'is_enabled'}
            return [DictionaryInfo(**{k: v for k, v in item.items() if k in names}) for item in json.load(f)]
    except FileNotFoundError:
        return [create_default_info()]
    except (OSError, ValueError, TypeError, AttributeError):
        logger.exception("Could not read the list of dictionaries, only using the default one.")
        return [create_default_info()]


def save_registry(infos: List[DictionaryInfo]):
    os.makedirs(paths.data_dir, exist_ok=True)
    items = [{k: v for k, v in asdict(info).items() if k not in ('source_path', 'source_format', 'is_download')}
             for info in infos]
    path = _get_registry_path()
    with open(path + '.part', 'w', encoding='utf-8') as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(path + '.part', path)


def read_yomitan_info(zip_path: str, source_format: str) -> DictionaryInfo:
    """Checks if a file can be imported, without importing it."""
    try:
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            if 'index.json' not in names:
                raise DictionaryError("This is not a Yomitan dictionary.")
            index = json.loads(z.read('index.json'))
    except (OSError, zipfile.BadZipFile, ValueError) as e:
        raise DictionaryError("The file could not be read.") from e
    if not isinstance(index, dict):
        raise DictionaryError("This is not a Yomitan dictionary.")
    if not any(os.path.basename(name).startswith('term_bank_') for name in names):
        raise DictionaryError("This dictionary doesn't contain any words. Dictionaries that only consist of kanji, "
                              "frequencies or pitch accents are not supported.")
    title = str(index.get('title') or os.path.splitext(os.path.basename(zip_path))[0])
    return DictionaryInfo(uuid.uuid4().hex, title, revision=str(index.get('revision', '')),
                          source_path=zip_path, source_format=source_format)


def _install(info: DictionaryInfo):
    if info.is_download:
        if not Dictionary.download_dictionary():
            raise DictionaryError("The default dictionary could not be downloaded.")
        info.is_download = False
        return

    try:
        with zipfile.ZipFile(info.source_path) as z:
            if info.source_format == FORMAT_TEXT:
                from meikipop.scripts.import_yomitan_dict_text import build_from_zip
                entries, lookup_map = build_from_zip(z, dict_index=0, freq_override={})
            else:
                from meikipop.scripts.import_yomitan_dict_html import StructuredContentConverter, build_from_zip
                entries, lookup_map = build_from_zip(z, dict_index=0, freq_override={},
                                                     converter=StructuredContentConverter(use_ruby=True))
    except Exception as e:  # the content of the file can be anything
        logger.exception(f"Could not import {info.source_path}")
        raise DictionaryError(f"'{info.display_name}' could not be imported.") from e
    if not entries:
        raise DictionaryError(f"'{info.display_name}' doesn't contain any words.")

    payload = {'entries': entries, 'lookup_map': dict(lookup_map), 'kanji_entries': {}, 'deconjugator_rules': []}
    try:
        os.makedirs(_get_directory(), exist_ok=True)
        with open(info.path + '.part', 'wb') as f:
            pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(info.path + '.part', info.path)
    except OSError as e:
        raise DictionaryError(f"'{info.display_name}' could not be saved. Is there enough disk space?") from e
    info.source_path = ''


def _load(info: DictionaryInfo) -> Dictionary:
    dictionary = Dictionary()
    if not dictionary.load_dictionary(info.path, is_default=info.is_default):
        raise DictionaryError(f"'{info.display_name}' could not be loaded.")
    info.entry_count = len(dictionary.entries)
    if info.is_default:
        # the command line tools can replace it with an imported dictionary, which has no kanji
        info.title = "JMdict (default)" if dictionary.kanji_entries else "Imported via command line"
    return dictionary


def load_dictionaries() -> List[LoadedDictionary]:
    """Loads all enabled dictionaries. Skips the ones that can't be loaded."""
    infos = load_registry()
    old_infos = [asdict(info) for info in infos]
    if os.path.exists(DICT_PATH) and not any(info.is_default for info in infos):
        infos.append(create_default_info())  # it was removed, but then created again by a command line tool
    loaded = []
    for number, info in enumerate(infos, start=1):
        if info.is_enabled:
            try:
                loaded.append(LoadedDictionary(number, info, _load(info)))
            except DictionaryError as e:
                logger.error(e)
    if [asdict(info) for info in infos] != old_infos:
        save_registry(infos)
    return loaded


def apply_changes(infos: List[DictionaryInfo], loaded: List[LoadedDictionary],
                  report: Callable[[str], None]) -> List[LoadedDictionary]:
    """
    Installs new dictionaries, saves the list and deletes the removed ones. Returns the loaded dictionaries.
    If there is an error, the previous list stays in use.
    """
    old_infos = load_registry()
    already_loaded: Dict[str, Dictionary] = {item.info.id: item.dictionary for item in loaded}
    for info in infos:
        if info.is_pending:
            report(f"{'Downloading' if info.is_download else 'Importing'} '{info.display_name}'...")
            already_loaded.pop(info.id, None)
            _install(info)

    result = []
    for number, info in enumerate(infos, start=1):
        if info.is_enabled:
            dictionary: Optional[Dictionary] = already_loaded.get(info.id)
            if not dictionary:
                report(f"Loading '{info.display_name}'...")
                dictionary = _load(info)
            result.append(LoadedDictionary(number, info, dictionary))

    try:
        save_registry(infos)
    except OSError as e:
        raise DictionaryError("The list of dictionaries could not be saved.") from e
    new_ids = {info.id for info in infos}
    for info in old_infos:
        if info.id not in new_ids:
            _delete_file(info)
    return result


def discard(infos: List[DictionaryInfo]):
    """Deletes dictionaries that got installed, but never made it into the list, because the changes were cancelled."""
    known_ids = {info.id for info in load_registry()}
    for info in infos:
        if info.id not in known_ids and not info.is_default:
            _delete_file(info)


def _delete_file(info: DictionaryInfo):
    try:
        os.remove(info.path)
        logger.info(f"Deleted dictionary '{info.display_name}'.")
    except FileNotFoundError:
        pass
    except OSError:
        logger.exception(f"Could not delete '{info.path}'.")
