"""Win32 透明、置顶、点击穿透、双缓冲 GDI 叠加层窗口（绘制红色空心框与顶部锚点发散射线）。"""

from __future__ import annotations

import os
from typing import Sequence

import win32api
import win32con
import win32gui

from window_tracker import WindowState

# 透明色键（仅用于 LWA_COLORKEY 抠除背景，与纯红 RGB(255, 0, 0) 完全分离）
TRANSPARENT_COLOR_KEY = win32api.RGB(1, 0, 1)


class OverlayWindow:
    """独立外部叠加窗口：透明背景 + 点击穿透 + 不抢焦点 + 僵尸红框 + 顶部锚点发散线。"""

    def __init__(
        self,
        box_enabled: bool = True,
        box_color_rgb: tuple[int, int, int] = (255, 0, 0),
        box_thickness: int = 2,
        tracer_enabled: bool = True,
        tracer_anchor_x_ratio: float = 0.5,
        tracer_anchor_y: float = 8.0,
        tracer_dot_radius: int = 4,
        tracer_thickness: int = 1,
        tracer_color_rgb: tuple[int, int, int] = (255, 0, 0),
        logical_height: int = 600,
    ) -> None:
        self._hinstance = win32api.GetModuleHandle(None)
        self._class_name = f"PvZMinimalBoxOverlay_{os.getpid()}"
        self._class_atom: int | None = None
        self.hwnd: int = 0

        self._boxes: tuple[tuple[int, int, int, int], ...] = ()
        self._width: int = 1
        self._height: int = 1
        self._rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._visible: bool = False
        self._is_topmost: bool = True
        self._destroyed: bool = False

        # 绘制样式配置
        self._box_enabled = box_enabled
        self._box_color_rgb = box_color_rgb
        self._box_thickness = max(1, box_thickness)
        self._tracer_enabled = tracer_enabled
        self._tracer_anchor_x_ratio = max(0.0, min(1.0, tracer_anchor_x_ratio))
        self._tracer_anchor_y = max(0.0, tracer_anchor_y)
        self._tracer_dot_radius = max(0, tracer_dot_radius)
        self._tracer_thickness = max(1, tracer_thickness)
        self._tracer_color_rgb = tracer_color_rgb
        self._logical_height = max(1, logical_height)

        # GDI 绘制资源（复用以避免每帧创建/销毁开销与句柄泄漏）
        self._bg_brush = win32gui.CreateSolidBrush(TRANSPARENT_COLOR_KEY)
        self._null_brush = win32gui.GetStockObject(win32con.NULL_BRUSH)
        self._box_pen = win32gui.CreatePen(
            win32con.PS_SOLID,
            self._box_thickness,
            win32api.RGB(*self._box_color_rgb),
        )
        self._tracer_pen = win32gui.CreatePen(
            win32con.PS_SOLID,
            self._tracer_thickness,
            win32api.RGB(*self._tracer_color_rgb),
        )
        self._dot_brush = win32gui.CreateSolidBrush(win32api.RGB(*self._tracer_color_rgb))

        # 双缓冲内存 DC / 位图缓存
        self._mem_dc: int = 0
        self._mem_bmp: int = 0
        self._old_bmp: int = 0
        self._buf_w: int = 0
        self._buf_h: int = 0

        self._create_window()

    def _create_window(self) -> None:
        wc = win32gui.WNDCLASS()
        wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        wc.lpfnWndProc = self._wnd_proc
        wc.hInstance = self._hinstance
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        wc.hbrBackground = 0  # 禁止默认背景擦除，消除闪烁
        wc.lpszClassName = self._class_name
        self._class_atom = win32gui.RegisterClass(wc)

        ex_style = (
            win32con.WS_EX_TOPMOST
            | win32con.WS_EX_LAYERED
            | win32con.WS_EX_TRANSPARENT
            | win32con.WS_EX_NOACTIVATE
            | win32con.WS_EX_TOOLWINDOW
        )
        style = win32con.WS_POPUP

        self.hwnd = win32gui.CreateWindowEx(
            ex_style,
            self._class_atom,
            "",
            style,
            0,
            0,
            1,
            1,
            0,
            0,
            self._hinstance,
            None,
        )
        win32gui.SetLayeredWindowAttributes(
            self.hwnd,
            TRANSPARENT_COLOR_KEY,
            0,
            win32con.LWA_COLORKEY,
        )
        win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)

    def _ensure_backbuffer(self, ref_hdc: int, width: int, height: int) -> None:
        width = max(1, width)
        height = max(1, height)
        if self._mem_dc and self._mem_bmp and self._buf_w == width and self._buf_h == height:
            return

        self._release_backbuffer()
        self._mem_dc = win32gui.CreateCompatibleDC(ref_hdc)
        self._mem_bmp = win32gui.CreateCompatibleBitmap(ref_hdc, width, height)
        self._old_bmp = win32gui.SelectObject(self._mem_dc, self._mem_bmp)
        self._buf_w = width
        self._buf_h = height

    def _release_backbuffer(self) -> None:
        if self._mem_dc:
            if self._old_bmp:
                try:
                    win32gui.SelectObject(self._mem_dc, self._old_bmp)
                except win32gui.error:
                    pass
                self._old_bmp = 0
            if self._mem_bmp:
                try:
                    win32gui.DeleteObject(self._mem_bmp)
                except win32gui.error:
                    pass
                self._mem_bmp = 0
            try:
                win32gui.DeleteDC(self._mem_dc)
            except win32gui.error:
                pass
            self._mem_dc = 0
        self._buf_w = 0
        self._buf_h = 0

    def _paint(self, hwnd: int) -> None:
        hdc, ps = win32gui.BeginPaint(hwnd)
        try:
            w = max(1, self._width)
            h = max(1, self._height)
            self._ensure_backbuffer(hdc, w, h)

            # 清空为透明色键
            win32gui.FillRect(self._mem_dc, (0, 0, w, h), self._bg_brush)

            scale_y = h / float(self._logical_height)
            anchor_x = max(0, min(w - 1, int(round(w * self._tracer_anchor_x_ratio))))
            anchor_y = max(0, min(h - 1, int(round(self._tracer_anchor_y * scale_y))))
            dot_r = max(0, int(round(self._tracer_dot_radius * scale_y)))

            # 1. 绘制从屏幕上方锚点发散到每个僵尸方框顶边中点的射线
            if self._tracer_enabled and self._boxes:
                old_pen = win32gui.SelectObject(self._mem_dc, self._tracer_pen)
                try:
                    for left, top, right, _bottom in self._boxes:
                        target_x = (left + right) // 2
                        target_y = top
                        win32gui.MoveToEx(self._mem_dc, anchor_x, anchor_y)
                        win32gui.LineTo(self._mem_dc, target_x, target_y)
                finally:
                    win32gui.SelectObject(self._mem_dc, old_pen)

            # 2. 绘制每个存活僵尸的空心红色矩形框
            if self._box_enabled and self._boxes:
                old_pen = win32gui.SelectObject(self._mem_dc, self._box_pen)
                old_brush = win32gui.SelectObject(self._mem_dc, self._null_brush)
                try:
                    for left, top, right, bottom in self._boxes:
                        win32gui.Rectangle(self._mem_dc, left, top, right, bottom)
                finally:
                    win32gui.SelectObject(self._mem_dc, old_brush)
                    win32gui.SelectObject(self._mem_dc, old_pen)

            # 3. 绘制屏幕上方发散锚点（实心红点）
            if self._tracer_enabled and dot_r > 0:
                old_pen = win32gui.SelectObject(self._mem_dc, self._tracer_pen)
                old_brush = win32gui.SelectObject(self._mem_dc, self._dot_brush)
                try:
                    win32gui.Ellipse(
                        self._mem_dc,
                        anchor_x - dot_r,
                        anchor_y - dot_r,
                        anchor_x + dot_r + 1,
                        anchor_y + dot_r + 1,
                    )
                finally:
                    win32gui.SelectObject(self._mem_dc, old_brush)
                    win32gui.SelectObject(self._mem_dc, old_pen)

            win32gui.BitBlt(hdc, 0, 0, w, h, self._mem_dc, 0, 0, win32con.SRCCOPY)
        finally:
            win32gui.EndPaint(hwnd, ps)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == win32con.WM_ERASEBKGND:
            return 1
        if msg == win32con.WM_NCHITTEST:
            return win32con.HTTRANSPARENT
        if msg == win32con.WM_MOUSEACTIVATE:
            return win32con.MA_NOACTIVATE
        if msg == win32con.WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == win32con.WM_DESTROY:
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def hide(self) -> None:
        if self._destroyed or not self.hwnd:
            return
        if self._visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
            self._visible = False
        if self._boxes:
            self._boxes = ()

    def sync_to_target(
        self,
        state: WindowState,
        target_hwnd: int,
        only_when_focused: bool = False,
    ) -> bool:
        """使叠加层与游戏客户区坐标、尺寸、可见性及 Z 序保持同步。"""
        if self._destroyed or not self.hwnd:
            return False

        if not state.alive or not state.visible or (only_when_focused and not state.focused):
            self.hide()
            return False

        new_rect = (state.left, state.top, state.width, state.height)
        geom_changed = new_rect != self._rect
        size_changed = (state.width != self._width) or (state.height != self._height)

        flags = win32con.SWP_NOACTIVATE
        insert_after: int = win32con.HWND_TOP
        need_z_update = False

        was_visible = self._visible
        if state.focused:
            insert_after = win32con.HWND_TOPMOST
            if not self._is_topmost or not self._visible:
                need_z_update = True
            self._is_topmost = True
        else:
            prev_hwnd = win32gui.GetWindow(target_hwnd, win32con.GW_HWNDPREV)
            if prev_hwnd == self.hwnd:
                need_z_update = False
            elif prev_hwnd:
                insert_after = prev_hwnd
                need_z_update = True
                self._is_topmost = False
            else:
                insert_after = win32con.HWND_NOTOPMOST
                if self._is_topmost or not self._visible:
                    need_z_update = True
                self._is_topmost = False

        if not need_z_update:
            flags |= win32con.SWP_NOZORDER
        if not geom_changed:
            flags |= win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
        if not self._visible:
            flags |= win32con.SWP_SHOWWINDOW

        if geom_changed or need_z_update or not self._visible:
            try:
                if (
                    not state.focused
                    and not self._is_topmost
                    and insert_after not in (win32con.HWND_TOPMOST, win32con.HWND_NOTOPMOST)
                ):
                    win32gui.SetWindowPos(
                        self.hwnd,
                        win32con.HWND_NOTOPMOST,
                        0,
                        0,
                        0,
                        0,
                        win32con.SWP_NOACTIVATE | win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
                    )
                win32gui.SetWindowPos(
                    self.hwnd,
                    insert_after,
                    state.left,
                    state.top,
                    state.width,
                    state.height,
                    flags,
                )
            except win32gui.error:
                win32gui.SetWindowPos(
                    self.hwnd,
                    0,
                    state.left,
                    state.top,
                    state.width,
                    state.height,
                    win32con.SWP_NOACTIVATE
                    | win32con.SWP_NOZORDER
                    | (win32con.SWP_SHOWWINDOW if not self._visible else 0),
                )
            self._rect = new_rect
            self._width = state.width
            self._height = state.height
            self._visible = True
            if size_changed or not was_visible:
                self._force_repaint()

        return True

    def _force_repaint(self) -> None:
        if self._destroyed or not self.hwnd or not self._visible:
            return
        win32gui.InvalidateRect(self.hwnd, None, False)
        win32gui.UpdateWindow(self.hwnd)

    def update_style(
        self,
        box_color_rgb: tuple[int, int, int],
        box_thickness: int,
        box_enabled: bool = True,
        tracer_enabled: bool = True,
        tracer_anchor_x_ratio: float = 0.5,
        tracer_anchor_y: float = 8.0,
        tracer_dot_radius: int = 4,
        tracer_thickness: int = 1,
        tracer_color_rgb: tuple[int, int, int] = (255, 0, 0),
        logical_height: int = 600,
    ) -> None:
        """热更新方框与顶部发散射线样式（自动释放旧 GDI 对象，避免句柄泄漏）。"""
        if self._destroyed:
            return

        changed = False
        thickness = max(1, box_thickness)
        if box_color_rgb != self._box_color_rgb or thickness != self._box_thickness:
            new_pen = win32gui.CreatePen(
                win32con.PS_SOLID,
                thickness,
                win32api.RGB(*box_color_rgb),
            )
            old_pen = self._box_pen
            self._box_pen = new_pen
            self._box_color_rgb = box_color_rgb
            self._box_thickness = thickness
            if old_pen:
                try:
                    win32gui.DeleteObject(old_pen)
                except win32gui.error:
                    pass
            changed = True

        tr_thickness = max(1, tracer_thickness)
        if tracer_color_rgb != self._tracer_color_rgb or tr_thickness != self._tracer_thickness:
            new_tpen = win32gui.CreatePen(
                win32con.PS_SOLID,
                tr_thickness,
                win32api.RGB(*tracer_color_rgb),
            )
            old_tpen = self._tracer_pen
            self._tracer_pen = new_tpen
            self._tracer_thickness = tr_thickness
            if old_tpen:
                try:
                    win32gui.DeleteObject(old_tpen)
                except win32gui.error:
                    pass
            changed = True

        if tracer_color_rgb != self._tracer_color_rgb:
            new_dbrush = win32gui.CreateSolidBrush(win32api.RGB(*tracer_color_rgb))
            old_dbrush = self._dot_brush
            self._dot_brush = new_dbrush
            self._tracer_color_rgb = tracer_color_rgb
            if old_dbrush:
                try:
                    win32gui.DeleteObject(old_dbrush)
                except win32gui.error:
                    pass
            changed = True

        x_ratio = max(0.0, min(1.0, tracer_anchor_x_ratio))
        y_val = max(0.0, tracer_anchor_y)
        dot_r = max(0, tracer_dot_radius)
        log_h = max(1, logical_height)
        if (
            box_enabled != self._box_enabled
            or tracer_enabled != self._tracer_enabled
            or x_ratio != self._tracer_anchor_x_ratio
            or y_val != self._tracer_anchor_y
            or dot_r != self._tracer_dot_radius
            or log_h != self._logical_height
        ):
            self._box_enabled = box_enabled
            self._tracer_enabled = tracer_enabled
            self._tracer_anchor_x_ratio = x_ratio
            self._tracer_anchor_y = y_val
            self._tracer_dot_radius = dot_r
            self._logical_height = log_h
            changed = True

        if changed and self._visible:
            self._force_repaint()

    def update_boxes(self, boxes: Sequence[tuple[int, int, int, int]]) -> None:
        """仅当矩形列表发生变化时重绘，保持低 CPU 占用。"""
        if self._destroyed or not self.hwnd or not self._visible:
            return
        new_boxes = tuple(boxes)
        if new_boxes == self._boxes:
            return
        self._boxes = new_boxes
        self._force_repaint()

    def pump_messages(self) -> None:
        """非阻塞派发 Win32 窗口消息。"""
        if self._destroyed:
            return
        while True:
            has_msg, msg = win32gui.PeekMessage(None, 0, 0, win32con.PM_REMOVE)
            if not has_msg:
                break
            win32gui.TranslateMessage(msg)
            win32gui.DispatchMessage(msg)

    def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        self._release_backbuffer()

        if self.hwnd:
            try:
                win32gui.DestroyWindow(self.hwnd)
            except win32gui.error:
                pass
            self.hwnd = 0

        for gdi_obj in (self._bg_brush, self._box_pen, self._tracer_pen, self._dot_brush):
            if gdi_obj:
                try:
                    win32gui.DeleteObject(gdi_obj)
                except win32gui.error:
                    pass
        self._bg_brush = 0
        self._box_pen = 0
        self._tracer_pen = 0
        self._dot_brush = 0

        if self._class_atom is not None:
            try:
                win32gui.UnregisterClass(self._class_atom, self._hinstance)
            except win32gui.error:
                pass
            self._class_atom = None
