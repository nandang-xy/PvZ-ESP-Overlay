"""游戏窗口查找、DPI 感知与客户区坐标追踪模块。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os

import win32gui
import win32process

from config import GameProfile

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE

_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


@dataclass(frozen=True)
class WindowTarget:
    hwnd: int
    pid: int
    process_name: str
    title: str


@dataclass(frozen=True)
class WindowState:
    alive: bool
    visible: bool
    minimized: bool
    focused: bool
    left: int
    top: int
    width: int
    height: int


def enable_dpi_awareness() -> str:
    """开启 Per-Monitor V2 DPI 感知，确保高 DPI 缩放下获取真实物理像素坐标。"""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_ctx = user32.SetProcessDpiAwarenessContext
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = wintypes.BOOL
        if set_ctx(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return "Per-Monitor V2"
    except (AttributeError, OSError):
        pass

    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        set_aware = shcore.SetProcessDpiAwareness
        set_aware.argtypes = [ctypes.c_int]
        set_aware.restype = ctypes.c_long
        if set_aware(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
            return "Per-Monitor V1"
    except (AttributeError, OSError):
        pass

    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "System DPI Aware"
    except (AttributeError, OSError):
        return "Unaware"


def get_process_name(pid: int) -> str | None:
    """根据 PID 获取可执行文件名（无需 psutil，兼容 64 位查询 32 位进程）。"""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf_size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_size.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_size)):
            return os.path.basename(buf.value)
        return None
    finally:
        _kernel32.CloseHandle(handle)


def find_game_window(profile: GameProfile) -> WindowTarget | None:
    """按进程名与窗口标题自动查找《植物大战僵尸》游戏主窗口句柄。"""
    target_procs = {name.lower() for name in profile.process_names}
    title_keywords = tuple(kw.lower() for kw in profile.window_titles if kw.strip())
    target_classes = {cls.lower() for cls in profile.window_classes if cls.strip()}

    candidates: list[tuple[int, WindowTarget]] = []

    def _enum_callback(hwnd: int, _extra: object) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True

            title = win32gui.GetWindowText(hwnd) or ""
            class_name = win32gui.GetClassName(hwnd) or ""
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid <= 0:
                return True

            proc_name = get_process_name(pid) or ""
            proc_match = proc_name.lower() in target_procs if proc_name else False
            title_lower = title.lower()
            title_match = any(kw in title_lower for kw in title_keywords)
            class_match = class_name.lower() in target_classes if class_name else False

            if not (proc_match or title_match):
                return True

            # 过滤非最小化但尺寸极小的隐藏/启动器辅助窗口
            if not win32gui.IsIconic(hwnd):
                rc = win32gui.GetClientRect(hwnd)
                if (rc[2] - rc[0]) < 100 or (rc[3] - rc[1]) < 100:
                    return True

            score = 0
            if proc_match:
                score += 10
            if title_match:
                score += 5
            if class_match:
                score += 3

            candidates.append(
                (
                    score,
                    WindowTarget(
                        hwnd=hwnd,
                        pid=pid,
                        process_name=proc_name or "unknown",
                        title=title,
                    ),
                )
            )
        except win32gui.error:
            pass
        return True

    win32gui.EnumWindows(_enum_callback, None)
    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def get_window_state(hwnd: int) -> WindowState:
    """获取游戏窗口存活状态、可见性、焦点与物理像素客户区矩形（排除标题栏与边框）。"""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return WindowState(
            alive=False,
            visible=False,
            minimized=False,
            focused=False,
            left=0,
            top=0,
            width=0,
            height=0,
        )

    try:
        is_visible = bool(win32gui.IsWindowVisible(hwnd))
        is_minimized = bool(win32gui.IsIconic(hwnd))
        if not is_visible or is_minimized:
            return WindowState(
                alive=True,
                visible=False,
                minimized=is_minimized,
                focused=False,
                left=0,
                top=0,
                width=0,
                height=0,
            )

        cl_left, cl_top, cl_right, cl_bottom = win32gui.GetClientRect(hwnd)
        tl_x, tl_y = win32gui.ClientToScreen(hwnd, (cl_left, cl_top))
        br_x, br_y = win32gui.ClientToScreen(hwnd, (cl_right, cl_bottom))
        width = br_x - tl_x
        height = br_y - tl_y

        if width <= 0 or height <= 0:
            return WindowState(
                alive=True,
                visible=False,
                minimized=is_minimized,
                focused=False,
                left=0,
                top=0,
                width=0,
                height=0,
            )

        focused = win32gui.GetForegroundWindow() == hwnd
        return WindowState(
            alive=True,
            visible=True,
            minimized=False,
            focused=focused,
            left=tl_x,
            top=tl_y,
            width=width,
            height=height,
        )
    except win32gui.error:
        return WindowState(
            alive=False,
            visible=False,
            minimized=False,
            focused=False,
            left=0,
            top=0,
            width=0,
            height=0,
        )
