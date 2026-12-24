# meikipop/gui/input.py
import logging
import queue
import string
import sys
import threading
import time

from pynput import mouse

from meikipop.config.config import config, IS_LINUX, IS_MACOS, IS_WINDOWS

if IS_LINUX:
    from Xlib import display as xlib_display
    from Xlib.error import XError
    from Xlib import XK
elif IS_MACOS:
    import Quartz
    from AppKit import NSEvent
else:
    import keyboard


logger = logging.getLogger(__name__)

# Can be selected instead of a key to disable any of the hotkeys
NO_HOTKEY = '<none>'

# Keys that can be bound to the selection hotkeys. The names are understood by the 'keyboard' library (Windows)
# and are translated to keysyms (X11) and virtual key codes (macOS) below.
SELECTION_KEYS = [
    *string.ascii_lowercase, *string.digits,
    'up', 'down', 'left', 'right', 'space', 'enter', 'delete', 'home', 'end', 'page up', 'page down',
    *(f'f{i}' for i in range(1, 13)),
]

# X11 keysym names that differ from the names above
X11_KEYSYM_NAMES = {
    'up': 'Up', 'down': 'Down', 'left': 'Left', 'right': 'Right', 'enter': 'Return', 'delete': 'Delete',
    'home': 'Home', 'end': 'End', 'page up': 'Prior', 'page down': 'Next',
    **{f'f{i}': f'F{i}' for i in range(1, 13)},
}

MACOS_KEYCODES = {
    'a': 0, 's': 1, 'd': 2, 'f': 3, 'h': 4, 'g': 5, 'z': 6, 'x': 7, 'c': 8, 'v': 9, 'b': 11, 'q': 12, 'w': 13,
    'e': 14, 'r': 15, 'y': 16, 't': 17, 'o': 31, 'u': 32, 'i': 34, 'p': 35, 'l': 37, 'j': 38, 'k': 40, 'n': 45,
    'm': 46,
    '1': 18, '2': 19, '3': 20, '4': 21, '5': 23, '6': 22, '7': 26, '8': 28, '9': 25, '0': 29,
    'up': 126, 'down': 125, 'left': 123, 'right': 124, 'space': 49, 'enter': 36, 'delete': 117, 'home': 115,
    'end': 119, 'page up': 116, 'page down': 121,
    'f1': 122, 'f2': 120, 'f3': 99, 'f4': 118, 'f5': 96, 'f6': 97, 'f7': 98, 'f8': 100, 'f9': 101, 'f10': 109,
    'f11': 103, 'f12': 111,
}


class LinuxX11KeyboardController:
    def __init__(self, hotkey_str):
        self.hotkey_str = hotkey_str.lower()
        try:
            self.display = xlib_display.Display()
            self._setup_keycodes()
        except (XError, Exception) as e:
            logger.critical("Could not connect to X server. Is DISPLAY environment variable set? Error: %s", e)
            logger.critical("Meikipop cannot run without a graphical session.")
            sys.exit(1)

    def _setup_keycodes(self):
        self.modifier_groups = []
        modifier_map = {
            'shift': ['Shift_L', 'Shift_R'],
            'ctrl': ['Control_L', 'Control_R'],
            'alt': ['Alt_L', 'Alt_R']
        }
        hotkeys = self.hotkey_str.split('+')

        for key in hotkeys:
            target_keysyms = modifier_map.get(key)
            if not target_keysyms:
                logger.critical(f"Unsupported hotkey '{key}' for Linux/X11. Use 'shift', 'ctrl', or 'alt'.")
                sys.exit(1)
            group_keycodes = set()
            for keysym_str in target_keysyms:
                keysym = XK.string_to_keysym(keysym_str)
                if keysym:
                    keycode = self.display.keysym_to_keycode(keysym)
                    if keycode:
                        group_keycodes.add(keycode)

            if not group_keycodes:
                logger.critical(f"Could not find keycodes for hotkey '{key}'.")
                sys.exit(1)

            self.modifier_groups.append(group_keycodes)

    def is_hotkey_pressed(self) -> bool:
        try:
            key_map = self.display.query_keymap()
            for group in self.modifier_groups:
                group_is_pressed = False
                for keycode in group:
                    if (key_map[keycode // 8] >> (keycode % 8)) & 1:
                        group_is_pressed = True
                        break
                if not group_is_pressed:
                    return False
            return True
        except XError:
            return False

    def is_key_pressed(self, key: str) -> bool:
        keycode = self.display.keysym_to_keycode(XK.string_to_keysym(X11_KEYSYM_NAMES.get(key, key)))
        if not keycode:
            return False
        key_map = self.display.query_keymap()
        return bool((key_map[keycode // 8] >> (keycode % 8)) & 1)


class WindowsKeyboardController:
    def __init__(self, hotkey_str):
        self.hotkey_str = hotkey_str.lower()

    def is_hotkey_pressed(self) -> bool:
        try:
            return keyboard.is_pressed(self.hotkey_str)
        except ImportError:
            logger.critical("FATAL: The 'keyboard' library failed to import a backend. This often means it needs to be run with administrator/sudo privileges.")
            sys.exit(1)
        except Exception:
            return False

    def is_key_pressed(self, key: str) -> bool:
        return keyboard.is_pressed(key)


class MacOSKeyboardController:
    def __init__(self, hotkey_str):
        self.hotkey_str = hotkey_str.lower()
        self.modifiers = self.hotkey_str.split('+')

        # Map common hotkey strings to macOS key codes
        key_mapping = {
            'shift': [56, 60],  # Left and Right Shift
            'ctrl': [59, 62],   # Left and Right Control
            'alt': [58, 61],    # Left and Right Option/Alt
            'cmd': [55, 54],    # Left and Right Command
        }

        for mod in self.modifiers:
            self.keycodes_to_check = key_mapping.get(mod, [])
            if not self.keycodes_to_check:
                logger.critical(
                    f"Unsupported hotkey '{self.hotkey_str}' for macOS. Use 'shift', 'ctrl', 'alt', or 'cmd'.")
                sys.exit(1)

    def is_hotkey_pressed(self) -> bool:
        try:
            # Get current modifier flags
            flags = NSEvent.modifierFlags()

            # Iterate through all required modifiers in the combo
            for mod in self.modifiers:
                if mod == 'shift':
                    if not (flags & (1 << 17) or flags & (1 << 18)):
                        return False
                elif mod == 'ctrl':
                    if not (flags & (1 << 12)):
                        return False
                elif mod == 'alt':
                    if not (flags & (1 << 19)):
                        return False
                elif mod == 'cmd':
                    if not (flags & (1 << 20)):
                        return False
            return True
        except Exception as e:
            logger.warning(f"Error checking hotkey state: {e}")
            return False

    def is_key_pressed(self, key: str) -> bool:
        return Quartz.CGEventSourceKeyState(Quartz.kCGEventSourceStateCombinedSessionState, MACOS_KEYCODES[key])



class WindowsHotkeyConsumer:
    """
    Prevents keys from reaching other applications. The keyboard library still knows that they are pressed, so our own
    hotkeys keep working.
    """

    def __init__(self, should_consume):
        self._should_consume = should_consume
        self._remove_hooks = []
        # scan codes of the keys that are currently held, depending on what happened when they were pressed
        self._consumed = set()
        self._passed = set()

    def set_keys(self, keys):
        for remove_hook in self._remove_hooks:
            remove_hook()
        self._remove_hooks = []
        self._consumed.clear()
        self._passed.clear()
        for key in keys:
            try:
                self._remove_hooks.append(keyboard.hook_key(key, lambda event: self._on_key_event(event), suppress=True))
            except ValueError:
                logger.warning(f"Could not consume key '{key}', it doesn't exist on this keyboard.")

    def _on_key_event(self, event) -> bool:
        """Called by the keyboard library before other applications receive the event. False blocks it."""
        code = event.scan_code
        if event.event_type == keyboard.KEY_UP:
            # applications should receive either both events of a key press or none of them
            self._passed.discard(code)
            if code in self._consumed:
                self._consumed.discard(code)
                return False
            return True

        # holding a key sends repeated events, which have to be treated like the first one
        if code not in self._consumed and code not in self._passed:
            (self._consumed if self._should_consume() else self._passed).add(code)
        return code in self._passed


class DisabledKeyboardController:
    """Used if the scan hotkey is disabled. The selection hotkeys need the scan hotkey, so they are disabled as well."""

    def is_hotkey_pressed(self) -> bool:
        return False

    def is_key_pressed(self, key: str) -> bool:
        return False


class InputLoop(threading.Thread):
    _mouse_controller = None

    def __init__(self, shared_state):
        super().__init__(daemon=True, name="InputLoop")
        self.shared_state = shared_state

        self.hotkey_str = config.hotkey.lower()
        self.keyboard_controller = self._create_keyboard_controller()

        # selection actions ('up', 'down', 'tab_left', ...) waiting to be handled by the popup on the gui thread
        self.selection_actions = queue.SimpleQueue()
        self._load_selection_keys()

        self.is_popup_visible = False  # set by the popup
        self.hotkey_consumer = WindowsHotkeyConsumer(self._should_consume_hotkeys) if IS_WINDOWS else None
        self._update_hotkey_consumer()

        # True while the hotkey is held and the ocr result for this key press is still outstanding
        self.is_waiting_for_ocr = False
        self._awaited_ocr_request = None

        self.started_auto_mode = False

    def _create_keyboard_controller(self):
        if self.hotkey_str == NO_HOTKEY:
            return DisabledKeyboardController()
        if IS_LINUX:
            return LinuxX11KeyboardController(self.hotkey_str)
        if IS_MACOS:
            return MacOSKeyboardController(self.hotkey_str)
        return WindowsKeyboardController(self.hotkey_str)

    def _load_selection_keys(self):
        selection_keys = {
            'up': config.hotkey_selection_up.lower(),
            'down': config.hotkey_selection_down.lower(),
            'copy': config.hotkey_selection_copy.lower(),
            'dictionary': config.hotkey_selection_jisho.lower(),
            'anki': config.hotkey_selection_anki.lower(),
        }
        if not config.combine_dictionaries:  # otherwise there are no tabs
            selection_keys['tab_left'] = config.hotkey_tab_left.lower()
            selection_keys['tab_right'] = config.hotkey_tab_right.lower()
        for action, key in selection_keys.items():
            if key != NO_HOTKEY and key not in SELECTION_KEYS:
                logger.warning(f"Unsupported key '{key}' for selection hotkey '{action}'. It will be ignored.")
        self.selection_keys = {a: k for a, k in selection_keys.items() if k in SELECTION_KEYS}

    def _should_consume_hotkeys(self) -> bool:
        # without a popup the hotkeys do nothing, so e.g. typing uppercase letters with shift still has to work
        return self.is_popup_visible and config.is_enabled and self.keyboard_controller.is_hotkey_pressed()

    def _update_hotkey_consumer(self):
        if self.hotkey_consumer:
            self.hotkey_consumer.set_keys(set(self.selection_keys.values()) if config.consume_hotkey_inputs else set())

    def _get_pressed_selection_actions(self) -> set:
        pressed = set()
        for action, key in self.selection_keys.items():
            try:
                if self.keyboard_controller.is_key_pressed(key):
                    pressed.add(action)
            except Exception:
                logger.debug(f"Could not read state of key '{key}'.", exc_info=True)
        return pressed

    def _update_waiting_for_ocr(self, hotkey_is_pressed, hotkey_was_pressed):
        if not hotkey_is_pressed:
            self.is_waiting_for_ocr = False
            return
        if not hotkey_was_pressed:
            self._awaited_ocr_request = None

        # In manual mode the hotkey triggers a screenshot, which only becomes an ocr request if the screen changed.
        # In auto mode screenshots are taken all the time, so only a request that is already running counts.
        is_screenshot_pending = not config.auto_scan_mode and (
                self.shared_state.screenshot_trigger_event.is_set() or self.shared_state.is_taking_screenshot)

        # Has to be read after the screenshot state, otherwise a new request could be missed. Later background scans
        # don't count until the hotkey is pressed again.
        if self._awaited_ocr_request is None and not is_screenshot_pending:
            self._awaited_ocr_request = self.shared_state.last_ocr_request

        awaited_request = self._awaited_ocr_request
        if awaited_request is None:
            awaited_request = self.shared_state.last_ocr_request
        self.is_waiting_for_ocr = self.shared_state.last_ocr_response < awaited_request

    def run(self):
        logger.debug("Input thread started.")
        last_mouse_pos = (0, 0)
        hotkey_was_pressed = False
        selection_actions_were_pressed = set()

        while self.shared_state.running:
            if not config.is_enabled:
                time.sleep(0.1)
                continue
            try:
                current_mouse_pos = self.get_mouse_pos()
                try:
                    hotkey_is_pressed = self.keyboard_controller.is_hotkey_pressed()
                except Exception:
                    hotkey_is_pressed = False

                # trigger screenshots + ocr in manual mode
                if hotkey_is_pressed and not hotkey_was_pressed and not config.auto_scan_mode:
                    logger.info(f"Input: Hotkey '{config.hotkey}' pressed. Triggering screenshot.")
                    self.shared_state.screenshot_trigger_event.set()

                self._update_waiting_for_ocr(hotkey_is_pressed, hotkey_was_pressed)

                # trigger selection actions, once per key press and only while the hotkey is held
                if hotkey_is_pressed:
                    selection_actions_pressed = self._get_pressed_selection_actions()
                    # keys that were already down when the hotkey got pressed don't count
                    if hotkey_was_pressed:
                        for action in selection_actions_pressed - selection_actions_were_pressed:
                            self.selection_actions.put(action)
                    selection_actions_were_pressed = selection_actions_pressed

                # trigger initial screenshots + ocr in auto mode
                if not self.started_auto_mode and config.auto_scan_mode:
                    self.shared_state.screenshot_trigger_event.set()
                self.started_auto_mode = config.auto_scan_mode

                # trigger screenshots + ocr in auto-on-mouse-move mode
                if config.auto_scan_mode and config.auto_scan_on_mouse_move and current_mouse_pos != last_mouse_pos:
                    self.shared_state.screenshot_trigger_event.set()

                # trigger hit_scans + lookups
                if current_mouse_pos != last_mouse_pos:
                    self.shared_state.hit_scan_queue.trigger()

                if hotkey_was_pressed and not hotkey_is_pressed:
                    logger.info(f"Input: Hotkey '{config.hotkey}' released.")

                last_mouse_pos = current_mouse_pos
                hotkey_was_pressed = hotkey_is_pressed
                self.hotkey_is_pressed = hotkey_is_pressed
            except:
                logger.exception("An unexpected error occurred in the input loop. Continuing...")
            finally:
                time.sleep(0.01)
        logger.debug("Input thread stopped.")

    def is_virtual_hotkey_down(self):
        return self.keyboard_controller.is_hotkey_pressed() or (
                config.auto_scan_mode and config.auto_scan_mode_lookups_without_hotkey)

    def reapply_settings(self):
        logger.debug(f"InputLoop: Re-applying settings. New hotkey: '{config.hotkey}'.")
        self._load_selection_keys()
        self.hotkey_str = config.hotkey.lower()
        self.keyboard_controller = self._create_keyboard_controller()
        self._update_hotkey_consumer()

    @staticmethod
    def get_mouse_pos():
        try:
            pos = InputLoop._mouse_controller.position
        except Exception:
            InputLoop._mouse_controller = mouse.Controller()
            pos = InputLoop._mouse_controller.position
        # Convert floats to integers for QPoint compatibility
        return int(pos[0]), int(pos[1])
