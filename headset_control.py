#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""耳机线控 -> 切歌/播放暂停，Windows 常驻服务（纯 ctypes，无第三方依赖）。"""

import argparse
import ctypes as C
import json
import logging
import math
import os
import struct
import sys
import time
import threading
import traceback
from ctypes import wintypes as W
from logging.handlers import RotatingFileHandler

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
LOG_DIR = os.path.join(BASE, "logs")
ICON_PATH = os.path.join(BASE, "headset.ico")

MUTEX_NAME = "Local\\HeadsetInlineCtrl.Mutex"
STOP_EVENT_NAME = "Local\\HeadsetInlineCtrl.Stop"
SELF_MAGIC = 0x48454144  # 自己注入的按键带这个标记，钩子里必须放行，否则自激

WPARAM = C.c_size_t
LPARAM = C.c_ssize_t
LRESULT = C.c_ssize_t

user32 = C.WinDLL("user32", use_last_error=True)
kernel32 = C.WinDLL("kernel32", use_last_error=True)
shell32 = C.WinDLL("shell32", use_last_error=True)
hid = C.WinDLL("hid", use_last_error=True)

# ---------------------------------------------------------------- 常量

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

MEDIA_VK = {
    VK_MEDIA_NEXT_TRACK: "next",
    VK_MEDIA_PREV_TRACK: "prev",
    VK_MEDIA_PLAY_PAUSE: "play_pause",
    VK_MEDIA_STOP: "stop",
    VK_VOLUME_MUTE: "mute",
    VK_VOLUME_DOWN: "vol_down",
    VK_VOLUME_UP: "vol_up",
}

HID_CONSUMER = {
    0x00B5: "next",
    0x00B6: "prev",
    0x00B7: "stop",
    0x00CD: "play_pause",
    0x00E2: "mute",
    0x00E9: "vol_up",
    0x00EA: "vol_down",
}

ACTION_VK = {
    "next": VK_MEDIA_NEXT_TRACK,
    "prev": VK_MEDIA_PREV_TRACK,
    "play_pause": VK_MEDIA_PLAY_PAUSE,
    "stop": VK_MEDIA_STOP,
    "mute": VK_VOLUME_MUTE,
    "vol_up": VK_VOLUME_UP,
    "vol_down": VK_VOLUME_DOWN,
}

ACTION_LABEL = {
    "next": "下一曲",
    "prev": "上一曲",
    "play_pause": "播放/暂停",
    "stop": "停止",
    "mute": "静音",
    "vol_up": "音量+",
    "vol_down": "音量-",
    "none": "无动作",
}

WM_APPCOMMAND = 0x0319
SMTO_NORMAL = 0x0000
APPCOMMAND = {
    "next": 11, "prev": 12, "stop": 13, "play_pause": 14,
    "mute": 8, "vol_down": 9, "vol_up": 10,
    "play": 46, "pause": 47,
}

WH_KEYBOARD_LL = 13
WM_INPUT = 0x00FF
WM_TIMER = 0x0113
WM_DESTROY = 0x0002
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_COMMAND = 0x0111
RID_INPUT = 0x10000003
RIM_TYPEHID = 2
RIDI_DEVICENAME = 0x20000007
RIDI_DEVICEINFO = 0x2000000B
RIDEV_INPUTSINK = 0x00000100
RIDEV_PAGEONLY = 0x00000020
RIDEV_REMOVE = 0x00000001
HIDP_INPUT = 0
QS_ALLINPUT = 0x04FF
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
INFINITE = 0xFFFFFFFF
ERROR_ALREADY_EXISTS = 183
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
LLKHF_INJECTED = 0x10
MAPVK_VK_TO_VSC = 0
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
MF_GRAYED = 0x0001
NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2
NIF_MESSAGE = 0x01
NIF_ICON = 0x02
NIF_TIP = 0x04
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
TIMER_GESTURE = 1
HWND_MESSAGE = -3

DEFAULT_CONFIG = {
    "click_window_ms": 320,
    "dedup_ms": 60,
    "gestures": {"1": "play_pause", "2": "next", "3": "prev"},
    "capture_keyboard": True,
    "capture_hid": True,
    "hid_system_acts": False,
    "dispatch": "appcommand",
    "player_process": "Spotify.exe",
    "hotkeys": {
        "next": "ctrl+alt+right",
        "prev": "ctrl+alt+left",
        "play_pause": "ctrl+alt+p",
        "stop": "ctrl+alt+s",
    },
    "tray": True,
    "log_events": True,
}

log = logging.getLogger("headset")


# ---------------------------------------------------------------- 结构体

class RAWINPUTDEVICE(C.Structure):
    _fields_ = [("usUsagePage", W.USHORT), ("usUsage", W.USHORT),
                ("dwFlags", W.DWORD), ("hwndTarget", W.HWND)]


class RAWINPUTHEADER(C.Structure):
    _fields_ = [("dwType", W.DWORD), ("dwSize", W.DWORD),
                ("hDevice", W.HANDLE), ("wParam", W.WPARAM)]


class RAWHID(C.Structure):
    _fields_ = [("dwSizeHid", W.DWORD), ("dwCount", W.DWORD),
                ("bRawData", W.BYTE * 1)]


class RAWINPUT(C.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("hid", RAWHID)]


class RAWINPUTDEVICELIST(C.Structure):
    _fields_ = [("hDevice", W.HANDLE), ("dwType", W.DWORD)]


class RID_DEVICE_INFO_HID(C.Structure):
    _fields_ = [("dwVendorId", W.DWORD), ("dwProductId", W.DWORD),
                ("dwVersionNumber", W.DWORD), ("usUsagePage", W.USHORT),
                ("usUsage", W.USHORT)]


class RID_DEVICE_INFO_KEYBOARD(C.Structure):
    _fields_ = [("dwType", W.DWORD), ("dwSubType", W.DWORD),
                ("dwKeyboardMode", W.DWORD), ("dwNumberOfFunctionKeys", W.DWORD),
                ("dwNumberOfIndicators", W.DWORD), ("dwNumberOfKeysTotal", W.DWORD)]


class RID_DEVICE_INFO_UNION(C.Union):
    _fields_ = [("hid", RID_DEVICE_INFO_HID),
                ("keyboard", RID_DEVICE_INFO_KEYBOARD),
                ("pad", C.c_byte * 24)]


class RID_DEVICE_INFO(C.Structure):
    _fields_ = [("dwSize", W.DWORD), ("dwType", W.DWORD),
                ("u", RID_DEVICE_INFO_UNION)]


class HIDP_CAPS(C.Structure):
    _fields_ = [("Usage", W.USHORT), ("UsagePage", W.USHORT),
                ("InputReportByteLength", W.USHORT),
                ("OutputReportByteLength", W.USHORT),
                ("FeatureReportByteLength", W.USHORT),
                ("Reserved", W.USHORT * 17),
                ("NumberLinkCollectionNodes", W.USHORT),
                ("NumberInputButtonCaps", W.USHORT),
                ("NumberInputValueCaps", W.USHORT),
                ("NumberInputDataIndices", W.USHORT),
                ("NumberOutputButtonCaps", W.USHORT),
                ("NumberOutputValueCaps", W.USHORT),
                ("NumberOutputDataIndices", W.USHORT),
                ("NumberFeatureButtonCaps", W.USHORT),
                ("NumberFeatureValueCaps", W.USHORT),
                ("NumberFeatureDataIndices", W.USHORT)]


class HIDP_BUTTON_RANGE(C.Structure):
    _fields_ = [("UsageMin", W.USHORT), ("UsageMax", W.USHORT),
                ("StringMin", W.USHORT), ("StringMax", W.USHORT),
                ("DesignatorMin", W.USHORT), ("DesignatorMax", W.USHORT),
                ("DataIndexMin", W.USHORT), ("DataIndexMax", W.USHORT)]


class HIDP_BUTTON_NOTRANGE(C.Structure):
    _fields_ = [("Usage", W.USHORT), ("Reserved1", W.USHORT),
                ("StringIndex", W.USHORT), ("Reserved2", W.USHORT),
                ("DesignatorIndex", W.USHORT), ("Reserved3", W.USHORT),
                ("DataIndex", W.USHORT), ("Reserved4", W.USHORT)]


class HIDP_BUTTON_UNION(C.Union):
    _fields_ = [("Range", HIDP_BUTTON_RANGE), ("NotRange", HIDP_BUTTON_NOTRANGE)]


class HIDP_BUTTON_CAPS(C.Structure):
    _fields_ = [("UsagePage", W.USHORT), ("ReportID", W.BYTE),
                ("IsAlias", W.BYTE), ("BitField", W.USHORT),
                ("LinkCollection", W.USHORT), ("LinkUsage", W.USHORT),
                ("LinkUsagePage", W.USHORT), ("IsRange", W.BYTE),
                ("IsStringRange", W.BYTE), ("IsDesignatorRange", W.BYTE),
                ("IsAbsolute", W.BYTE), ("Reserved", W.DWORD * 10),
                ("u", HIDP_BUTTON_UNION)]


class HIDD_ATTRIBUTES(C.Structure):
    _fields_ = [("Size", W.ULONG), ("VendorID", W.USHORT),
                ("ProductID", W.USHORT), ("VersionNumber", W.USHORT)]


class KBDLLHOOKSTRUCT(C.Structure):
    _fields_ = [("vkCode", W.DWORD), ("scanCode", W.DWORD),
                ("flags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", C.c_size_t)]


class KEYBDINPUT(C.Structure):
    _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD),
                ("time", W.DWORD), ("dwExtraInfo", C.c_size_t)]


class INPUT_UNION(C.Union):
    _fields_ = [("ki", KEYBDINPUT), ("pad", C.c_byte * 32)]


class INPUT(C.Structure):
    _fields_ = [("type", W.DWORD), ("u", INPUT_UNION)]


class WNDCLASSW(C.Structure):
    _fields_ = [("style", W.UINT), ("lpfnWndProc", C.c_void_p),
                ("cbClsExtra", C.c_int), ("cbWndExtra", C.c_int),
                ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                ("hCursor", W.HANDLE), ("hbrBackground", W.HANDLE),
                ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR)]


class NOTIFYICONDATAW(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT),
                ("uFlags", W.UINT), ("uCallbackMessage", W.UINT),
                ("hIcon", W.HICON), ("szTip", W.WCHAR * 128),
                ("dwState", W.DWORD), ("dwStateMask", W.DWORD),
                ("szInfo", W.WCHAR * 256), ("uVersion", W.UINT),
                ("szInfoTitle", W.WCHAR * 64), ("dwInfoFlags", W.DWORD),
                ("guidItem", C.c_byte * 16), ("hBalloonIcon", W.HICON)]


WNDPROC = C.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, WPARAM, LPARAM)
HOOKPROC = C.WINFUNCTYPE(LRESULT, C.c_int, WPARAM, LPARAM)


def _sig(fn, argtypes, restype):
    fn.argtypes = argtypes
    fn.restype = restype


_sig(user32.DefWindowProcW, [W.HWND, W.UINT, WPARAM, LPARAM], LRESULT)
_sig(user32.RegisterClassW, [C.POINTER(WNDCLASSW)], W.ATOM)
_sig(user32.CreateWindowExW,
     [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, C.c_int, C.c_int, C.c_int,
      C.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID], W.HWND)
_sig(user32.DestroyWindow, [W.HWND], W.BOOL)
_sig(user32.SetWindowsHookExW, [C.c_int, HOOKPROC, W.HINSTANCE, W.DWORD], W.HANDLE)
_sig(user32.UnhookWindowsHookEx, [W.HANDLE], W.BOOL)
_sig(user32.CallNextHookEx, [W.HANDLE, C.c_int, WPARAM, LPARAM], LRESULT)
_sig(user32.GetRawInputData, [W.HANDLE, W.UINT, W.LPVOID, C.POINTER(W.UINT), W.UINT], W.UINT)
_sig(user32.RegisterRawInputDevices, [C.POINTER(RAWINPUTDEVICE), W.UINT, W.UINT], W.BOOL)
_sig(user32.GetRawInputDeviceList, [C.POINTER(RAWINPUTDEVICELIST), C.POINTER(W.UINT), W.UINT], W.UINT)
_sig(user32.GetRawInputDeviceInfoW, [W.HANDLE, W.UINT, W.LPVOID, C.POINTER(W.UINT)], W.UINT)
_sig(user32.SendInput, [W.UINT, C.POINTER(INPUT), C.c_int], W.UINT)
_sig(user32.MapVirtualKeyW, [W.UINT, W.UINT], W.UINT)
_sig(user32.SetTimer, [W.HWND, C.c_size_t, W.UINT, C.c_void_p], C.c_size_t)
_sig(user32.KillTimer, [W.HWND, C.c_size_t], W.BOOL)
_sig(user32.MsgWaitForMultipleObjects,
     [W.DWORD, C.POINTER(W.HANDLE), W.BOOL, W.DWORD, W.DWORD], W.DWORD)
_sig(user32.PeekMessageW, [C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT], W.BOOL)
_sig(user32.TranslateMessage, [C.POINTER(W.MSG)], W.BOOL)
_sig(user32.DispatchMessageW, [C.POINTER(W.MSG)], LRESULT)
_sig(user32.PostQuitMessage, [C.c_int], None)
_sig(user32.CreatePopupMenu, [], W.HMENU)
_sig(user32.AppendMenuW, [W.HMENU, W.UINT, C.c_size_t, W.LPCWSTR], W.BOOL)
_sig(user32.DestroyMenu, [W.HMENU], W.BOOL)
_sig(user32.TrackPopupMenu,
     [W.HMENU, W.UINT, C.c_int, C.c_int, C.c_int, W.HWND, C.POINTER(W.RECT)], C.c_int)
_sig(user32.GetCursorPos, [C.POINTER(W.POINT)], W.BOOL)
_sig(user32.SetForegroundWindow, [W.HWND], W.BOOL)
_sig(user32.PostMessageW, [W.HWND, W.UINT, WPARAM, LPARAM], W.BOOL)
_sig(user32.LoadImageW, [W.HINSTANCE, W.LPCWSTR, W.UINT, C.c_int, C.c_int, W.UINT], W.HANDLE)
_sig(user32.DestroyIcon, [W.HICON], W.BOOL)
_sig(user32.SetProcessDPIAware, [], W.BOOL)
_sig(user32.EnumWindows, [C.c_void_p, LPARAM], W.BOOL)
_sig(user32.GetClassNameW, [W.HWND, W.LPWSTR, C.c_int], C.c_int)
_sig(user32.GetWindowTextW, [W.HWND, W.LPWSTR, C.c_int], C.c_int)
_sig(user32.IsWindow, [W.HWND], W.BOOL)
_sig(user32.IsWindowVisible, [W.HWND], W.BOOL)
_sig(user32.GetWindowThreadProcessId, [W.HWND, C.POINTER(W.DWORD)], W.DWORD)
_sig(user32.SendMessageTimeoutW,
     [W.HWND, W.UINT, WPARAM, LPARAM, W.UINT, W.DWORD, C.POINTER(W.DWORD)], LRESULT)
_sig(kernel32.OpenProcess, [W.DWORD, W.BOOL, W.DWORD], W.HANDLE)
_sig(kernel32.QueryFullProcessImageNameW,
     [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)], W.BOOL)
_sig(shell32.Shell_NotifyIconW, [W.DWORD, C.POINTER(NOTIFYICONDATAW)], W.BOOL)
_sig(kernel32.CreateMutexW, [W.LPVOID, W.BOOL, W.LPCWSTR], W.HANDLE)
_sig(kernel32.CreateEventW, [W.LPVOID, W.BOOL, W.BOOL, W.LPCWSTR], W.HANDLE)
_sig(kernel32.OpenEventW, [W.DWORD, W.BOOL, W.LPCWSTR], W.HANDLE)
_sig(kernel32.SetEvent, [W.HANDLE], W.BOOL)
_sig(kernel32.CloseHandle, [W.HANDLE], W.BOOL)
_sig(kernel32.GetModuleHandleW, [W.LPCWSTR], W.HINSTANCE)
_sig(kernel32.CreateFileW,
     [W.LPCWSTR, W.DWORD, W.DWORD, W.LPVOID, W.DWORD, W.DWORD, W.HANDLE], W.HANDLE)
_sig(kernel32.GetCurrentThreadId, [], W.DWORD)
_sig(hid.HidD_GetPreparsedData, [W.HANDLE, C.POINTER(C.c_void_p)], W.BOOL)
_sig(hid.HidD_FreePreparsedData, [C.c_void_p], W.BOOL)
_sig(hid.HidD_GetAttributes, [W.HANDLE, C.POINTER(HIDD_ATTRIBUTES)], W.BOOL)
_sig(hid.HidD_GetProductString, [W.HANDLE, W.LPVOID, W.ULONG], W.BOOL)
_sig(hid.HidP_GetCaps, [C.c_void_p, C.POINTER(HIDP_CAPS)], C.c_long)
_sig(hid.HidP_GetButtonCaps,
     [C.c_int, C.POINTER(HIDP_BUTTON_CAPS), C.POINTER(W.USHORT), C.c_void_p], C.c_long)
_sig(hid.HidP_GetUsages,
     [C.c_int, W.USHORT, W.USHORT, C.POINTER(W.USHORT), C.POINTER(W.ULONG),
      C.c_void_p, C.c_void_p, W.ULONG], C.c_long)


# ---------------------------------------------------------------- 配置 / 日志

def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            for k, v in user_cfg.items():
                if k == "gestures" and isinstance(v, dict):
                    cfg["gestures"].update({str(a): b for a, b in v.items()})
                elif k == "hotkeys" and isinstance(v, dict):
                    cfg["hotkeys"].update(v)
                else:
                    cfg[k] = v
        except Exception as e:
            print("配置读取失败，使用默认值: %s" % e)
    else:
        save_config(cfg)
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def setup_logging(verbose=False):
    os.makedirs(LOG_DIR, exist_ok=True)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(os.path.join(LOG_DIR, "headset.log"),
                             maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        log.addHandler(sh)


# ---------------------------------------------------------------- 动作派发

MOD_VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
          "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C}
KEY_VK = {"left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
          "space": 0x20, "enter": 0x0D, "return": 0x0D, "esc": 0x1B,
          "tab": 0x09, "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdn": 0x22,
          "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
          "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
          "f11": 0x7A, "f12": 0x7B, "media_next": VK_MEDIA_NEXT_TRACK,
          "media_prev": VK_MEDIA_PREV_TRACK, "media_play": VK_MEDIA_PLAY_PAUSE}


def parse_combo(text):
    mods, key = [], None
    for part in str(text).lower().replace(" ", "").split("+"):
        if not part:
            continue
        if part in MOD_VK:
            mods.append(MOD_VK[part])
        elif part in KEY_VK:
            key = KEY_VK[part]
        elif len(part) == 1:
            key = ord(part.upper())
        else:
            raise ValueError("无法识别的按键: %s" % part)
    if key is None:
        raise ValueError("组合键缺少主键: %s" % text)
    return mods, key


def _input(vk, up=False, extended=False):
    flags = 0
    if up:
        flags |= KEYEVENTF_KEYUP
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    return INPUT(type=1, u=INPUT_UNION(ki=KEYBDINPUT(
        wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=SELF_MAGIC)))


def _send(items):
    arr = (INPUT * len(items))(*items)
    sent = user32.SendInput(len(items), arr, C.sizeof(INPUT))
    if sent != len(items):
        log.warning("SendInput 只发出 %d/%d (err=%d)", sent, len(items), C.get_last_error())
    return sent == len(items)


ENUMPROC = C.WINFUNCTYPE(W.BOOL, W.HWND, LPARAM)
_player_hwnd = None
_pid_names = {}


def _exe_name(pid):
    if pid in _pid_names:
        return _pid_names[pid]
    name = ""
    h = kernel32.OpenProcess(0x1000, False, pid)
    if h:
        buf = C.create_unicode_buffer(1024)
        n = W.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, C.byref(n)):
            name = os.path.basename(buf.value)
        kernel32.CloseHandle(h)
    _pid_names[pid] = name
    return name


def find_player_hwnd(proc_name):
    global _player_hwnd
    if _player_hwnd and user32.IsWindow(_player_hwnd):
        return _player_hwnd
    want = (proc_name or "").lower()
    cands = []

    def cb(hwnd, lp):
        pid = W.DWORD()
        user32.GetWindowThreadProcessId(hwnd, C.byref(pid))
        if _exe_name(pid.value).lower() == want:
            cls = C.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            cands.append((hwnd, cls.value, bool(user32.IsWindowVisible(hwnd))))
        return True

    user32.EnumWindows(ENUMPROC(cb), 0)
    pick = None
    for hwnd, cls, vis in cands:
        if vis and cls.startswith("Chrome_WidgetWin_1"):
            pick = hwnd
            break
    if pick is None:
        for hwnd, cls, vis in cands:
            if vis:
                pick = hwnd
                break
    if pick is None and cands:
        pick = cands[0][0]
    _player_hwnd = pick
    return pick


ole32 = C.WinDLL("ole32", use_last_error=True)
_sig(ole32.CoInitializeEx, [W.LPVOID, W.DWORD], C.c_long)
_sig(ole32.CoCreateInstance,
     [C.c_void_p, W.LPVOID, W.DWORD, C.c_void_p, C.POINTER(C.c_void_p)], C.c_long)
_sig(ole32.CoUninitialize, [], None)


def _guid(s):
    import uuid
    return (C.c_byte * 16)(*uuid.UUID(s).bytes_le)


CLSID_MMDeviceEnumerator = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioSessionManager2 = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_IAudioSessionControl2 = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")


def _com(ptr, slot, restype, argtypes, *args):
    vt = C.cast(ptr, C.POINTER(C.POINTER(C.c_void_p))).contents
    fn = C.WINFUNCTYPE(restype, C.c_void_p, *argtypes)(vt[slot])
    return fn(ptr, *args)


def _release(ptr):
    if ptr:
        _com(ptr, 2, C.c_ulong, ())


def player_audio_active(proc_name):
    """WASAPI 音频会话状态：True=正在出声，False=暂停/空闲，None=查不到。"""
    want = (proc_name or "").lower()
    ole32.CoInitializeEx(None, 0x0)
    enum = C.c_void_p()
    if ole32.CoCreateInstance(C.byref(CLSID_MMDeviceEnumerator), None, 23,
                              C.byref(IID_IMMDeviceEnumerator), C.byref(enum)) != 0:
        return None
    dev = mgr = sessions = None
    try:
        dev = C.c_void_p()
        if _com(enum, 4, C.c_long, (C.c_int, C.c_int, C.POINTER(C.c_void_p)),
                0, 1, C.byref(dev)) != 0:
            return None
        mgr = C.c_void_p()
        if _com(dev, 3, C.c_long,
                (C.c_void_p, W.DWORD, C.c_void_p, C.POINTER(C.c_void_p)),
                C.byref(IID_IAudioSessionManager2), 23, None, C.byref(mgr)) != 0:
            return None
        sessions = C.c_void_p()
        if _com(mgr, 5, C.c_long, (C.POINTER(C.c_void_p),), C.byref(sessions)) != 0:
            return None
        count = C.c_int()
        _com(sessions, 3, C.c_long, (C.POINTER(C.c_int),), C.byref(count))
        found = False
        for i in range(count.value):
            ctl = C.c_void_p()
            if _com(sessions, 4, C.c_long, (C.c_int, C.POINTER(C.c_void_p)),
                    i, C.byref(ctl)) != 0:
                continue
            ctl2 = C.c_void_p()
            if _com(ctl, 0, C.c_long, (C.c_void_p, C.POINTER(C.c_void_p)),
                    C.byref(IID_IAudioSessionControl2), C.byref(ctl2)) == 0 and ctl2:
                pid = W.DWORD()
                _com(ctl2, 14, C.c_long, (C.POINTER(W.DWORD),), C.byref(pid))
                if _exe_name(pid.value).lower() == want:
                    state = C.c_int()
                    _com(ctl2, 3, C.c_long, (C.POINTER(C.c_int),), C.byref(state))
                    found = True
                    if state.value == 1:
                        _release(ctl2)
                        _release(ctl)
                        return True
                _release(ctl2)
            _release(ctl)
        return False if found else None
    finally:
        _release(sessions)
        _release(mgr)
        _release(dev)
        _release(enum)
        ole32.CoUninitialize()


def dispatch(action, cfg):
    global _player_hwnd
    if action in ("none", None):
        return False
    mode = cfg.get("dispatch")
    if mode == "appcommand":
        hwnd = find_player_hwnd(cfg.get("player_process", ""))
        cmd = APPCOMMAND.get(action)
        if hwnd and cmd is not None:
            if action == "play_pause":
                # Spotify 对 toggle 命令会处理两次，改按真实状态发明确的 play/pause
                active = player_audio_active(cfg.get("player_process", ""))
                if active is not None:
                    cmd = APPCOMMAND["pause"] if active else APPCOMMAND["play"]
                    log.info("播放状态=%s -> 发 %s",
                             "播放中" if active else "暂停/空闲",
                             "pause" if active else "play")
            res = W.DWORD()
            ok = user32.SendMessageTimeoutW(hwnd, WM_APPCOMMAND, hwnd, cmd << 16,
                                            SMTO_NORMAL, 500, C.byref(res))
            if ok:
                log.info("派发 %s -> WM_APPCOMMAND(%d) hwnd=%s", action, cmd, hwnd)
                return True
            log.warning("WM_APPCOMMAND 失败 hwnd=%s err=%d，回退媒体键",
                        hwnd, C.get_last_error())
            _player_hwnd = None
        else:
            log.warning("找不到播放器窗口 %s，回退媒体键", cfg.get("player_process"))
        mode = "media"
    if mode == "hotkey":
        combo = cfg.get("hotkeys", {}).get(action)
        if not combo:
            log.warning("hotkey 模式下没有为 %s 配置组合键", action)
            return False
        mods, key = parse_combo(combo)
        items = [_input(m) for m in mods]
        items.append(_input(key, extended=key in (0x25, 0x26, 0x27, 0x28)))
        items.append(_input(key, up=True, extended=key in (0x25, 0x26, 0x27, 0x28)))
        items += [_input(m, up=True) for m in reversed(mods)]
        return _send(items)
    vk = ACTION_VK.get(action)
    if vk is None:
        return False
    ext = vk in (VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK,
                 VK_MEDIA_PLAY_PAUSE, VK_MEDIA_STOP)
    return _send([_input(vk, extended=ext), _input(vk, up=True, extended=ext)])


# ---------------------------------------------------------------- HID 设备

def device_name(hdev):
    n = W.UINT(0)
    user32.GetRawInputDeviceInfoW(hdev, RIDI_DEVICENAME, None, C.byref(n))
    if not n.value:
        return ""
    buf = C.create_unicode_buffer(n.value + 1)
    user32.GetRawInputDeviceInfoW(hdev, RIDI_DEVICENAME, buf, C.byref(n))
    return buf.value


def open_hid(name):
    return kernel32.CreateFileW(name, 0, 0x03, None, 3, 0, None)


def hid_product(handle):
    buf = C.create_unicode_buffer(256)
    if hid.HidD_GetProductString(handle, buf, C.sizeof(buf)):
        return buf.value
    return ""


class HidDevice:
    def __init__(self, hdev):
        self.hdev = hdev
        self.name = device_name(hdev)
        self.product = ""
        self.vid = self.pid = 0
        self.preparsed = None
        self.report_len = 0
        self.consumer_usages = []
        self.last_usages = set()
        self.usage_page = 0
        self.usage = 0
        self._open()

    def _open(self):
        h = open_hid(self.name)
        if not h or h == W.HANDLE(-1).value:
            return
        try:
            attr = HIDD_ATTRIBUTES()
            attr.Size = C.sizeof(attr)
            if hid.HidD_GetAttributes(h, C.byref(attr)):
                self.vid, self.pid = attr.VendorID, attr.ProductID
            self.product = hid_product(h)
            pp = C.c_void_p()
            if not hid.HidD_GetPreparsedData(h, C.byref(pp)):
                return
            caps = HIDP_CAPS()
            if hid.HidP_GetCaps(pp, C.byref(caps)) != 0x00110000:
                hid.HidD_FreePreparsedData(pp)
                return
            self.report_len = caps.InputReportByteLength
            n = caps.NumberInputButtonCaps
            if n:
                arr = (HIDP_BUTTON_CAPS * n)()
                cnt = W.USHORT(n)
                if hid.HidP_GetButtonCaps(HIDP_INPUT, arr, C.byref(cnt), pp) == 0x00110000:
                    for i in range(cnt.value):
                        c = arr[i]
                        if c.UsagePage != 0x0C:
                            continue
                        if c.IsRange:
                            self.consumer_usages += list(range(c.u.Range.UsageMin,
                                                               c.u.Range.UsageMax + 1))
                        else:
                            self.consumer_usages.append(c.u.NotRange.Usage)
            self.preparsed = pp
        finally:
            kernel32.CloseHandle(h)

    def close(self):
        if self.preparsed:
            hid.HidD_FreePreparsedData(self.preparsed)
            self.preparsed = None

    def usages_in_report(self, report):
        if not self.preparsed:
            return []
        out = (W.USHORT * 128)()
        length = W.ULONG(128)
        st = hid.HidP_GetUsages(HIDP_INPUT, 0x0C, 0, out, C.byref(length),
                                self.preparsed, report, len(report))
        if st != 0x00110000:
            return []
        return [out[i] for i in range(length.value)]

    def describe(self):
        return "%s [VID_%04X&PID_%04X] %s" % (
            self.product or "未知 HID", self.vid, self.pid, self.name)


def list_hid_devices(only_consumer=True):
    n = W.UINT(0)
    user32.GetRawInputDeviceList(None, C.byref(n), C.sizeof(RAWINPUTDEVICELIST))
    if not n.value:
        return []
    arr = (RAWINPUTDEVICELIST * n.value)()
    got = user32.GetRawInputDeviceList(arr, C.byref(n), C.sizeof(RAWINPUTDEVICELIST))
    if got == 0xFFFFFFFF:
        log.warning("GetRawInputDeviceList 失败 err=%d", C.get_last_error())
        return []
    out = []
    for i in range(n.value):
        if arr[i].dwType != RIM_TYPEHID:
            continue
        info = RID_DEVICE_INFO()
        info.dwSize = C.sizeof(info)
        sz = W.UINT(C.sizeof(info))
        user32.GetRawInputDeviceInfoW(arr[i].hDevice, RIDI_DEVICEINFO,
                                      C.byref(info), C.byref(sz))
        page = info.u.hid.usUsagePage
        if only_consumer and page != 0x0C:
            continue
        dev = HidDevice(arr[i].hDevice)
        dev.usage_page = page
        dev.usage = info.u.hid.usUsage
        out.append(dev)
    return out


# ---------------------------------------------------------------- 图标

def ensure_icon():
    if os.path.exists(ICON_PATH):
        return ICON_PATH
    s = 32
    bg = (249, 125, 45, 255)   # BGRA
    fg = (255, 255, 255, 255)
    px = [[(0, 0, 0, 0)] * s for _ in range(s)]
    for y in range(s):
        for x in range(s):
            if math.hypot(x - 15.5, y - 15.5) <= 15.0:
                px[y][x] = bg
            band = math.hypot(x - 15.5, y - 19.0)
            if y <= 19 and 8.0 <= band <= 10.5:
                px[y][x] = fg
            if (5 <= x <= 9 or 22 <= x <= 26) and 17 <= y <= 25:
                px[y][x] = fg
    xor = b"".join(bytes(px[y][x][c] for c in range(4))
                   for y in range(s - 1, -1, -1) for x in range(s))
    and_mask = b"\x00" * (s * 4)
    dib = struct.pack("<IiiHHIIiiII", 40, s, s * 2, 1, 32, 0,
                      len(xor) + len(and_mask), 0, 0, 0, 0) + xor + and_mask
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", s, s, 0, 0, 1, 32, len(dib), 22)
    with open(ICON_PATH, "wb") as f:
        f.write(header + entry + dib)
    return ICON_PATH


# ---------------------------------------------------------------- 主服务

class Service:
    def __init__(self, cfg, monitor=False, tray=True):
        self.cfg = cfg
        self.monitor = monitor
        self.use_tray = tray and cfg.get("tray", True) and not monitor
        self.paused = False
        self.hwnd = None
        self.hook = None
        self.stop_event = None
        self.mutex = None
        self.nid = None
        self.hicon = None
        self.devices = {}
        self.clicks = 0
        self.click_source = None
        self.last_feed = {}
        self._reassert_timers = []
        self._last_state = None
        self._hookproc = HOOKPROC(self._on_key)
        self._wndproc = WNDPROC(self._on_msg)
        self._running = False

    # ---- 手势
    def _feed(self, action, source):
        now = time.monotonic()
        key = action
        if now - self.last_feed.get(key, -1.0) < self.cfg["dedup_ms"] / 1000.0:
            return
        self.last_feed[key] = now
        if self.monitor:
            log.info("[监听] %s -> %s (%s)", source, action, ACTION_LABEL.get(action, action))
            return
        if action != "play_pause":
            return
        self.clicks += 1
        self.click_source = source
        if self.cfg.get("log_events", True):
            log.info("线控点击 #%d (来源 %s)", self.clicks, source)
        user32.SetTimer(self.hwnd, TIMER_GESTURE,
                        int(self.cfg["click_window_ms"]), None)

    def _flush(self):
        user32.KillTimer(self.hwnd, TIMER_GESTURE)
        for t in self._reassert_timers:
            t.cancel()
        self._reassert_timers = []
        n, self.clicks = self.clicks, 0
        source, self.click_source = self.click_source, None
        if not n:
            return
        action = self.cfg["gestures"].get(str(n), "none")
        # HID 的每次点击系统自己已切换过一次播放/暂停，奇数次点击要抵消掉
        if source == "hid" and self.cfg.get("hid_system_acts", True):
            if action == "play_pause":
                log.info("手势 %d 击 -> 播放/暂停由硬件完成，不重复派发", n)
                return
            if n % 2 == 1 and action != "none":
                log.info("手势 %d 击 -> %s + 抵消硬件多余切换", n, action)
                if not self.paused:
                    dispatch(action, self.cfg)
                    dispatch("play_pause", self.cfg)
                return
        log.info("手势 %d 击 -> %s (%s)", n, action, ACTION_LABEL.get(action, action))
        if not self.paused:
            desired = None
            if action == "play_pause":
                active = player_audio_active(self.cfg.get("player_process", ""))
                if active is not None:
                    desired = not active
            dispatch(action, self.cfg)
            if desired is not None:
                self._schedule_reassert(desired)

    def _schedule_reassert(self, desired):
        self._reassert_timers = [
            threading.Timer(1.0, self._reassert, (desired,)),
            threading.Timer(2.2, self._reassert, (desired,)),
        ]
        for t in self._reassert_timers:
            t.daemon = True
            t.start()

    def _reassert(self, desired):
        if self.paused:
            return
        cur = player_audio_active(self.cfg.get("player_process", ""))
        if cur is None or cur == desired:
            return
        log.info("复核: 播放状态被翻回%s，纠正为%s",
                 "播放" if cur else "暂停", "播放" if desired else "暂停")
        dispatch("play_pause", self.cfg)

    # ---- 键盘钩子
    def _on_key(self, nCode, wParam, lParam):
        if nCode < 0:
            return user32.CallNextHookEx(self.hook, nCode, wParam, lParam)
        kb = C.cast(lParam, C.POINTER(KBDLLHOOKSTRUCT)).contents
        vk = kb.vkCode
        action = MEDIA_VK.get(vk)
        if action is None or kb.dwExtraInfo == SELF_MAGIC:
            return user32.CallNextHookEx(self.hook, nCode, wParam, lParam)
        down = wParam in (0x0100, 0x0104)   # WM_KEYDOWN / WM_SYSKEYDOWN
        if self.monitor:
            if down:
                log.info("[监听] 键盘 vk=0x%02X -> %s%s", vk, action,
                         " (系统注入)" if kb.flags & LLKHF_INJECTED else "")
            return user32.CallNextHookEx(self.hook, nCode, wParam, lParam)
        if self.paused:
            return user32.CallNextHookEx(self.hook, nCode, wParam, lParam)
        if action in ("next", "prev"):
            if self.cfg.get("dispatch") == "hotkey" and down:
                log.info("线控 %s -> 转发组合键", action)
                dispatch(action, self.cfg)
                return 1
            return user32.CallNextHookEx(self.hook, nCode, wParam, lParam)
        if action != "play_pause":
            return user32.CallNextHookEx(self.hook, nCode, wParam, lParam)
        if down:
            self._feed("play_pause", "keyboard")
        return 1   # 接管单击，避免系统再派发一次播放/暂停

    # ---- 原始输入
    def _on_raw(self, lparam):
        size = W.UINT(0)
        hraw = W.HANDLE(lparam & (2 ** (C.sizeof(C.c_void_p) * 8) - 1))
        user32.GetRawInputData(hraw, RID_INPUT, None, C.byref(size),
                               C.sizeof(RAWINPUTHEADER))
        if not size.value:
            return
        buf = (C.c_byte * size.value)()
        if user32.GetRawInputData(hraw, RID_INPUT, buf, C.byref(size),
                                  C.sizeof(RAWINPUTHEADER)) != size.value:
            return
        raw = C.cast(buf, C.POINTER(RAWINPUT)).contents
        if raw.header.dwType != RIM_TYPEHID:
            return
        hdev = raw.header.hDevice
        dev = self.devices.get(hdev)
        if dev is None:
            dev = HidDevice(hdev)
            self.devices[hdev] = dev
            log.info("接入 HID 设备: %s", dev.describe())
        report_len = raw.hid.dwSizeHid
        count = raw.hid.dwCount
        base = C.addressof(buf) + C.sizeof(RAWINPUTHEADER) + 8
        for i in range(count):
            report = C.string_at(base + i * report_len, report_len)
            cur = set(dev.usages_in_report(report))
            new = cur - dev.last_usages
            dev.last_usages = cur
            if self.monitor:
                log.info("[监听] HID report usage=%s 新按下=%s | %s",
                         sorted("0x%04X" % u for u in cur),
                         sorted("0x%04X" % u for u in new), dev.product or dev.name)
            for usage in new:
                if HID_CONSUMER.get(usage) == "play_pause":
                    self._feed("play_pause", "hid")

    # ---- 窗口消息
    def _on_msg(self, hwnd, msg, wparam, lparam):
        if msg == WM_INPUT:
            self._on_raw(lparam)
            return 0
        if msg == WM_TIMER and wparam == TIMER_GESTURE:
            self._flush()
            return 0
        if msg == self.tray_msg:
            ev = lparam & 0xFFFF
            if ev in (WM_RBUTTONUP, WM_LBUTTONUP):
                self._show_menu()
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # ---- 托盘
    tray_msg = 0x0400 + 0x1234

    def _tray_add(self):
        self.hicon = user32.LoadImageW(None, ensure_icon(), IMAGE_ICON, 16, 16,
                                       LR_LOADFROMFILE)
        nid = NOTIFYICONDATAW()
        nid.cbSize = C.sizeof(nid)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self.tray_msg
        nid.hIcon = self.hicon
        nid.szTip = self._tip()
        self.nid = nid
        if not shell32.Shell_NotifyIconW(NIM_ADD, C.byref(nid)):
            log.warning("托盘图标创建失败 err=%d", C.get_last_error())
            self.use_tray = False

    def _tip(self):
        if self.paused:
            return "耳机线控（已暂停）"
        g = self.cfg["gestures"]
        return "耳机线控: 1击%s / 2击%s / 3击%s" % (
            ACTION_LABEL.get(g.get("1"), "?"), ACTION_LABEL.get(g.get("2"), "?"),
            ACTION_LABEL.get(g.get("3"), "?"))

    def _tray_update(self):
        if self.use_tray and self.nid:
            self.nid.szTip = self._tip()
            self.nid.uFlags = NIF_TIP
            shell32.Shell_NotifyIconW(NIM_MODIFY, C.byref(self.nid))

    def _tray_remove(self):
        if self.use_tray and self.nid:
            shell32.Shell_NotifyIconW(NIM_DELETE, C.byref(self.nid))
        if self.hicon:
            user32.DestroyIcon(self.hicon)
            self.hicon = None

    def _show_menu(self):
        pt = W.POINT()
        user32.GetCursorPos(C.byref(pt))
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, 1, "恢复捕获" if self.paused else "暂停捕获")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, 2, "打开配置文件")
        user32.AppendMenuW(menu, MF_STRING, 3, "打开日志")
        user32.AppendMenuW(menu, MF_STRING, 4, "重新载入配置")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, 9, "退出")
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                    pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        if cmd == 1:
            self.paused = not self.paused
            self.clicks = 0
            log.info("捕获%s", "已暂停" if self.paused else "已恢复")
            self._tray_update()
        elif cmd == 2:
            os.startfile(CONFIG_PATH)
        elif cmd == 3:
            os.startfile(os.path.join(LOG_DIR, "headset.log"))
        elif cmd == 4:
            self.cfg = load_config()
            self.clicks = 0
            log.info("配置已重新载入")
            self._tray_update()
        elif cmd == 9:
            self.quit()

    # ---- 生命周期
    def start(self):
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass
        hinst = kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = C.cast(self._wndproc, C.c_void_p)
        cls.hInstance = hinst
        cls.lpszClassName = "HeadsetInlineCtrlWnd"
        if not user32.RegisterClassW(C.byref(cls)):
            raise OSError("RegisterClassW 失败 err=%d" % C.get_last_error())
        self.hwnd = user32.CreateWindowExW(0, cls.lpszClassName, "耳机线控", 0,
                                           0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW 失败 err=%d" % C.get_last_error())

        if self.cfg.get("capture_keyboard", True):
            self.hook = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._hookproc, hinst, 0)
            if not self.hook:
                raise OSError("键盘钩子安装失败 err=%d" % C.get_last_error())
            log.info("键盘钩子已安装（捕获媒体键 / 线控按键）")

        if self.monitor or self.cfg.get("capture_hid", False):
            rid = RAWINPUTDEVICE(usUsagePage=0x0C, usUsage=0x00,
                                 dwFlags=RIDEV_INPUTSINK | RIDEV_PAGEONLY,
                                 hwndTarget=self.hwnd)
            if not user32.RegisterRawInputDevices(C.byref(rid), 1, C.sizeof(rid)):
                log.warning("HID 原始输入注册失败 err=%d", C.get_last_error())
            else:
                log.info("HID 原始输入已注册（Consumer Page 0x0C）")

        if self.use_tray:
            self._tray_add()
        self._running = True

    def quit(self):
        self._running = False
        if self.stop_event:
            kernel32.SetEvent(self.stop_event)

    def run(self):
        msg = W.MSG()
        handles = (W.HANDLE * 1)(self.stop_event) if self.stop_event else None
        while self._running:
            timeout = 150
            res = user32.MsgWaitForMultipleObjects(
                1 if handles else 0, handles, False, timeout, QS_ALLINPUT)
            if handles and res == WAIT_OBJECT_0:
                log.info("收到停止信号")
                break
            while user32.PeekMessageW(C.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(C.byref(msg))
                user32.DispatchMessageW(C.byref(msg))
                if msg.message == WM_DESTROY:
                    self._running = False
            if res == WAIT_TIMEOUT and self.clicks:
                self._flush()
            st = player_audio_active(self.cfg.get("player_process", ""))
            if st != self._last_state:
                log.info("[状态] 播放 -> %s",
                         "播放" if st else ("暂停/空闲" if st is False else "未知"))
                self._last_state = st

    def cleanup(self):
        for t in self._reassert_timers:
            t.cancel()
        self._reassert_timers = []
        self._tray_remove()
        if self.hook:
            user32.UnhookWindowsHookEx(self.hook)
            self.hook = None
        if self.cfg.get("capture_hid") or self.monitor:
            rid = RAWINPUTDEVICE(usUsagePage=0x0C, usUsage=0x00,
                                 dwFlags=RIDEV_REMOVE, hwndTarget=None)
            user32.RegisterRawInputDevices(C.byref(rid), 1, C.sizeof(rid))
        for d in self.devices.values():
            d.close()
        self.devices.clear()
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None


# ---------------------------------------------------------------- 子命令

def cmd_list_devices():
    devs = list_hid_devices(only_consumer=True)
    if devs:
        print("发现 %d 个 HID Consumer Control（线控/媒体键）设备：" % len(devs))
        for d in devs:
            known = sorted(u for u in set(d.consumer_usages) if u in HID_CONSUMER)
            print("  - %s" % (d.product or "未知 HID"))
            print("    VID_%04X&PID_%04X  上报长度=%d  usage 总数=%d" % (
                d.vid, d.pid, d.report_len, len(set(d.consumer_usages))))
            print("    媒体键: %s" % (", ".join(
                "0x%04X=%s" % (u, HID_CONSUMER[u]) for u in known) or "无"))
            print("    路径: %s" % d.name)
            d.close()
        return
    print("未发现 HID Consumer Control 设备。列出全部 HID 设备供排查：")
    alldevs = list_hid_devices(only_consumer=False)
    if not alldevs:
        print("  （一个 HID 设备都没有，原始输入枚举异常）")
    for d in alldevs:
        print("  - UsagePage=0x%02X Usage=0x%02X  %s" % (
            d.usage_page, d.usage, d.describe()))
        d.close()
    print()
    print("结论：耳机线控没有被系统识别成 HID 媒体键设备。")
    print("常见原因是 3.5mm 插孔/声卡驱动不支持 CTIA 线控，此时按键不会进入系统，")
    print("软件层无法凭空收到它。可先跑 --monitor 确认键盘钩子这条路是否有事件。")


def cmd_test(action, cfg):
    if action not in ACTION_VK:
        print("可用动作: %s" % ", ".join(ACTION_VK))
        return 2
    ok = dispatch(action, cfg)
    print("已发送 %s (%s) -> %s" % (action, ACTION_LABEL[action], "成功" if ok else "失败"))
    return 0 if ok else 1


def cmd_selftest(times, cfg):
    print("向系统注入 %d 次播放/暂停键（不带自识别标记），用于验证常驻服务的手势识别。" % times)
    print("请确认服务已在运行，然后看日志 logs\\headset.log")
    vk = VK_MEDIA_PLAY_PAUSE
    for i in range(times):
        arr = (INPUT * 2)(
            INPUT(type=1, u=INPUT_UNION(ki=KEYBDINPUT(
                wVk=vk, wScan=user32.MapVirtualKeyW(vk, 0), dwFlags=KEYEVENTF_EXTENDEDKEY,
                time=0, dwExtraInfo=0))),
            INPUT(type=1, u=INPUT_UNION(ki=KEYBDINPUT(
                wVk=vk, wScan=user32.MapVirtualKeyW(vk, 0),
                dwFlags=KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0))))
        user32.SendInput(2, arr, C.sizeof(INPUT))
        print("  注入 #%d" % (i + 1))
        if i + 1 < times:
            time.sleep(0.15)
    return 0


def cmd_stop():
    h = kernel32.OpenEventW(0x0002, False, STOP_EVENT_NAME)
    if not h:
        print("没有找到正在运行的服务（事件不存在）。")
        return 1
    kernel32.SetEvent(h)
    kernel32.CloseHandle(h)
    print("已发送停止信号。")
    return 0


def cmd_status():
    h = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    running = C.get_last_error() == ERROR_ALREADY_EXISTS
    if h:
        kernel32.CloseHandle(h)
    print("服务状态: %s" % ("运行中" if running else "未运行"))
    return 0


def cmd_run(cfg, monitor, tray):
    svc = Service(cfg, monitor=monitor, tray=tray)
    if not monitor:
        svc.mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if C.get_last_error() == ERROR_ALREADY_EXISTS:
            print("已有实例在运行，退出。")
            return 0
        svc.stop_event = kernel32.CreateEventW(None, True, False, STOP_EVENT_NAME)
    try:
        svc.start()
        if monitor:
            print("监听中：按耳机线控键 / 键盘媒体键，下面会打印事件。Ctrl+C 退出。")
        log.info("服务启动 dispatch=%s gestures=%s window=%dms",
                 cfg["dispatch"], cfg["gestures"], cfg["click_window_ms"])
        svc.run()
    except KeyboardInterrupt:
        log.info("Ctrl+C 退出")
    except Exception:
        log.error("启动失败:\n%s", traceback.format_exc())
        raise
    finally:
        svc.cleanup()
        if svc.stop_event:
            kernel32.CloseHandle(svc.stop_event)
        if svc.mutex:
            kernel32.CloseHandle(svc.mutex)
        log.info("服务已停止")
    return 0


def main():
    ap = argparse.ArgumentParser(description="耳机线控切歌常驻服务")
    ap.add_argument("--monitor", action="store_true", help="只监听并打印线控事件，不做任何动作")
    ap.add_argument("--list-devices", action="store_true", help="列出系统里的 HID 线控设备")
    ap.add_argument("--test", metavar="ACTION", help="发送一次动作: next/prev/play_pause/stop")
    ap.add_argument("--selftest", type=int, metavar="N", help="注入 N 次播放暂停键验证手势识别")
    ap.add_argument("--stop", action="store_true", help="停止正在运行的常驻服务")
    ap.add_argument("--status", action="store_true", help="查看服务是否在运行")
    ap.add_argument("--no-tray", action="store_true", help="不创建托盘图标")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    setup_logging(args.verbose)
    cfg = load_config()

    if args.list_devices:
        return cmd_list_devices()
    if args.stop:
        return cmd_stop()
    if args.status:
        return cmd_status()
    if args.test:
        return cmd_test(args.test, cfg)
    if args.selftest:
        return cmd_selftest(args.selftest, cfg)
    return cmd_run(cfg, args.monitor, not args.no_tray)


if __name__ == "__main__":
    sys.exit(main())