"""轻量紧凑的控制小界面：无控制台弹窗，提供开关、版本切换及隐藏日志入口。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from engine import ControlState, OverlayEngine

# 简洁暗色主题配色
BG = "#16181D"
CARD = "#20232B"
BORDER = "#2C313C"
TEXT = "#ECEFF4"
MUTED = "#949BA8"
ACCENT_ON = "#22C55E"
ACCENT_ON_HOVER = "#16A34A"
ACCENT_OFF = "#EF4444"
ACCENT_OFF_HOVER = "#DC2626"
AMBER = "#F59E0B"
BTN_BG = "#2A2F3A"
BTN_HOVER = "#353B48"

FONT_FAMILY = "Microsoft YaHei UI"


def _get_dpi_scale() -> float:
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetDpiForSystem.restype = wintypes.UINT
        dpi = user32.GetDpiForSystem()
        if dpi >= 96:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _open_path_in_shell(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
        return True
    except OSError:
        return False


def run_control_panel(
    engine: OverlayEngine,
    controls: ControlState,
    config_path: Path,
    log_path: Path,
    icon_path: Path | None = None,
) -> None:
    """启动紧凑的小型开关窗口，并在后台线程运行叠加层引擎。"""
    scale = _get_dpi_scale()
    pad = max(10, int(round(12 * scale)))

    root = tk.Tk()
    root.title("PvZ ESP")
    root.configure(bg=BG)
    root.resizable(False, False)

    if icon_path is not None and icon_path.is_file():
        try:
            root.iconbitmap(default=str(icon_path))
        except tk.TclError:
            pass

    # 配置 ttk 下拉框风格
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(
        "Dark.TCombobox",
        fieldbackground=BTN_BG,
        background=BTN_BG,
        foreground=TEXT,
        arrowcolor=TEXT,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
        padding=(6, 4),
    )
    style.map(
        "Dark.TCombobox",
        fieldbackground=[("readonly", BTN_BG)],
        foreground=[("readonly", TEXT)],
        selectbackground=[("readonly", BTN_BG)],
        selectforeground=[("readonly", TEXT)],
    )

    init_ctrl = controls.snapshot_controls()
    init_status = controls.get_status()

    esp_var = tk.BooleanVar(value=init_ctrl.esp_enabled)
    box_var = tk.BooleanVar(value=init_ctrl.box_enabled)
    tracer_var = tk.BooleanVar(value=init_ctrl.tracer_enabled)
    focused_var = tk.BooleanVar(value=init_ctrl.only_when_focused)
    log_var = tk.BooleanVar(value=init_ctrl.log_enabled)
    profile_var = tk.StringVar(value=init_ctrl.profile_name)

    container = tk.Frame(root, bg=BG, padx=pad, pady=pad)
    container.pack(fill="both", expand=True)

    # 1. 顶部实时状态卡片
    status_card = tk.Frame(
        container,
        bg=CARD,
        highlightthickness=1,
        highlightbackground=BORDER,
        padx=int(round(10 * scale)),
        pady=int(round(8 * scale)),
    )
    status_card.pack(fill="x", pady=(0, int(round(10 * scale))))

    top_row = tk.Frame(status_card, bg=CARD)
    top_row.pack(fill="x")

    dot_label = tk.Label(top_row, text="●", font=(FONT_FAMILY, 10), bg=CARD, fg=AMBER)
    dot_label.pack(side="left", padx=(0, int(round(6 * scale))))

    headline_label = tk.Label(
        top_row,
        text=init_status.headline,
        font=(FONT_FAMILY, 10, "bold"),
        bg=CARD,
        fg=TEXT,
        anchor="w",
    )
    headline_label.pack(side="left", fill="x", expand=True)

    detail_label = tk.Label(
        status_card,
        text=init_status.detail,
        font=(FONT_FAMILY, 8),
        bg=CARD,
        fg=MUTED,
        anchor="w",
    )
    detail_label.pack(fill="x", pady=(int(round(3 * scale)), 0))

    # 2. 总开关按钮
    def _refresh_master_button() -> None:
        if esp_var.get():
            master_btn.configure(
                text="●  透视已开启（点击关闭）",
                bg=ACCENT_ON,
                activebackground=ACCENT_ON_HOVER,
            )
        else:
            master_btn.configure(
                text="○  透视已关闭（点击开启）",
                bg=ACCENT_OFF,
                activebackground=ACCENT_OFF_HOVER,
            )

    def _toggle_master() -> None:
        esp_var.set(not esp_var.get())
        controls.update_controls(esp_enabled=esp_var.get())
        _refresh_master_button()

    master_btn = tk.Button(
        container,
        command=_toggle_master,
        font=(FONT_FAMILY, 10, "bold"),
        fg="#FFFFFF",
        activeforeground="#FFFFFF",
        relief="flat",
        bd=0,
        cursor="hand2",
        pady=int(round(7 * scale)),
    )
    master_btn.pack(fill="x", pady=(0, int(round(10 * scale))))
    _refresh_master_button()

    # 3. 功能开关卡片
    opts_card = tk.Frame(
        container,
        bg=CARD,
        highlightthickness=1,
        highlightbackground=BORDER,
        padx=int(round(10 * scale)),
        pady=int(round(8 * scale)),
    )
    opts_card.pack(fill="x", pady=(0, int(round(10 * scale))))

    def _on_option_change() -> None:
        controls.update_controls(
            box_enabled=box_var.get(),
            tracer_enabled=tracer_var.get(),
            only_when_focused=focused_var.get(),
            log_enabled=log_var.get(),
        )

    def _add_check(text: str, var: tk.BooleanVar) -> None:
        cb = tk.Checkbutton(
            opts_card,
            text=text,
            variable=var,
            command=_on_option_change,
            font=(FONT_FAMILY, 9),
            bg=CARD,
            fg=TEXT,
            activebackground=CARD,
            activeforeground=TEXT,
            selectcolor=BG,
            anchor="w",
            cursor="hand2",
            highlightthickness=0,
            bd=0,
        )
        cb.pack(fill="x", pady=int(round(2 * scale)))

    _add_check("显示僵尸红框", box_var)
    _add_check("显示顶部发散射线", tracer_var)
    _add_check("仅游戏前台时显示", focused_var)
    _add_check("写入调试日志（默认隐藏）", log_var)

    # 4. 游戏版本档位切换
    profile_row = tk.Frame(container, bg=BG)
    profile_row.pack(fill="x", pady=(0, int(round(10 * scale))))

    tk.Label(
        profile_row,
        text="版本档位",
        font=(FONT_FAMILY, 9),
        bg=BG,
        fg=MUTED,
    ).pack(side="left", padx=(0, int(round(8 * scale))))

    profile_combo = ttk.Combobox(
        profile_row,
        textvariable=profile_var,
        values=list(init_status.available_profiles),
        state="readonly",
        style="Dark.TCombobox",
        font=(FONT_FAMILY, 9),
    )
    profile_combo.pack(side="left", fill="x", expand=True)

    def _on_profile_selected(_event: object) -> None:
        selected = profile_var.get().strip()
        if selected:
            controls.update_controls(profile_name=selected)

    profile_combo.bind("<<ComboboxSelected>>", _on_profile_selected)

    # 5. 底部快捷按钮（打开配置 / 查看日志）
    btn_row = tk.Frame(container, bg=BG)
    btn_row.pack(fill="x")

    hint_var = tk.StringVar(value="")

    def _open_config() -> None:
        if not _open_path_in_shell(config_path):
            hint_var.set("未找到 offsets.json")

    def _open_log() -> None:
        if not _open_path_in_shell(log_path):
            hint_var.set("日志尚未生成，请先勾选“写入调试日志”")
        else:
            hint_var.set("")

    cfg_btn = tk.Button(
        btn_row,
        text="打开配置",
        command=_open_config,
        font=(FONT_FAMILY, 9),
        bg=BTN_BG,
        fg=TEXT,
        activebackground=BTN_HOVER,
        activeforeground=TEXT,
        relief="flat",
        bd=0,
        cursor="hand2",
        pady=int(round(5 * scale)),
    )
    cfg_btn.pack(side="left", fill="x", expand=True, padx=(0, int(round(4 * scale))))

    log_btn = tk.Button(
        btn_row,
        text="查看日志",
        command=_open_log,
        font=(FONT_FAMILY, 9),
        bg=BTN_BG,
        fg=TEXT,
        activebackground=BTN_HOVER,
        activeforeground=TEXT,
        relief="flat",
        bd=0,
        cursor="hand2",
        pady=int(round(5 * scale)),
    )
    log_btn.pack(side="left", fill="x", expand=True, padx=(int(round(4 * scale)), 0))

    hint_label = tk.Label(
        container,
        textvariable=hint_var,
        font=(FONT_FAMILY, 8),
        bg=BG,
        fg=AMBER,
        anchor="w",
    )
    hint_label.pack(fill="x", pady=(int(round(4 * scale)), 0))

    # 定时刷新实时连接状态与存活数量
    color_map = {
        "active": ACCENT_ON,
        "menu": "#38BDF8",
        "waiting": AMBER,
        "off": MUTED,
        "error": ACCENT_OFF,
    }

    def _poll_status() -> None:
        if controls.should_stop():
            return
        st = controls.get_status()
        dot_label.configure(fg=color_map.get(st.state, MUTED))
        headline_label.configure(text=st.headline)
        detail_label.configure(text=st.detail)
        if list(st.available_profiles) != list(profile_combo["values"]):
            profile_combo["values"] = list(st.available_profiles)
        root.after(250, _poll_status)

    def _on_close() -> None:
        engine.stop(timeout=2.5)
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)

    # 根据 DPI 自动计算合适尺寸并居中显示，避免高缩放裁切文字
    root.update_idletasks()
    min_w = int(round(300 * scale))
    req_w = max(min_w, root.winfo_reqwidth())
    req_h = root.winfo_reqheight()
    scr_w = root.winfo_screenwidth()
    scr_h = root.winfo_screenheight()
    pos_x = max(0, (scr_w - req_w) // 2)
    pos_y = max(0, (scr_h - req_h) // 2)
    root.geometry(f"{req_w}x{req_h}+{pos_x}+{pos_y}")

    # 启动后台叠加层工作线程
    engine.start_background()
    root.after(200, _poll_status)

    try:
        root.mainloop()
    finally:
        engine.stop(timeout=2.5)
