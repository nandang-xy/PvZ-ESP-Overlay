"""后台叠加层引擎：独立线程运行 Win32 叠加层、只读内存读取、配置热重载与状态同步。"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import threading
import time
from typing import Sequence

import pymem.exception

from config import AppConfig, GameProfile, load_config
from logger import close_logging, setup_logging, update_log_level
from memory_reader import ReadDiagnostics, ZombieBox, ZombieMemoryReader
from overlay import OverlayWindow
from window_tracker import (
    WindowState,
    WindowTarget,
    find_game_window,
    get_window_state,
)


def scale_boxes_to_client(
    boxes: Sequence[ZombieBox],
    logical_width: int,
    logical_height: int,
    client_width: int,
    client_height: int,
) -> list[tuple[int, int, int, int]]:
    """将游戏逻辑坐标 (默认 800x600) 映射到考虑 Windows DPI 缩放后的客户区物理像素坐标。"""
    if not boxes or client_width <= 0 or client_height <= 0:
        return []

    scale_x = client_width / float(logical_width)
    scale_y = client_height / float(logical_height)
    min_coord = -2000
    max_x = client_width + 2000
    max_y = client_height + 2000

    pixel_boxes: list[tuple[int, int, int, int]] = []
    for box in boxes:
        left = int(round(box.x * scale_x))
        top = int(round(box.y * scale_y))
        right = int(round((box.x + box.width) * scale_x))
        bottom = int(round((box.y + box.height) * scale_y))

        left = max(min_coord, min(max_x, left))
        top = max(min_coord, min(max_y, top))
        right = max(min_coord, min(max_x, right))
        bottom = max(min_coord, min(max_y, bottom))

        if right > left and bottom > top:
            pixel_boxes.append((left, top, right, bottom))

    return pixel_boxes


@dataclass(frozen=True)
class ControlSnapshot:
    esp_enabled: bool
    box_enabled: bool
    tracer_enabled: bool
    only_when_focused: bool
    log_enabled: bool
    profile_name: str
    version: int


@dataclass(frozen=True)
class StatusSnapshot:
    state: str  # "off" | "waiting" | "error" | "menu" | "active"
    headline: str
    detail: str
    zombie_count: int
    available_profiles: tuple[str, ...]
    active_profile: str


class ControlState:
    """UI 线程与叠加层工作线程之间的线程安全共享状态。"""

    def __init__(
        self,
        esp_enabled: bool,
        box_enabled: bool,
        tracer_enabled: bool,
        only_when_focused: bool,
        log_enabled: bool,
        profile_name: str,
        available_profiles: tuple[str, ...],
    ) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._esp_enabled = esp_enabled
        self._box_enabled = box_enabled
        self._tracer_enabled = tracer_enabled
        self._only_when_focused = only_when_focused
        self._log_enabled = log_enabled
        self._profile_name = profile_name
        self._version = 1
        self._status = StatusSnapshot(
            state="waiting",
            headline="等待游戏",
            detail="请以窗口模式启动《植物大战僵尸》",
            zombie_count=0,
            available_profiles=available_profiles,
            active_profile=profile_name,
        )

    def snapshot_controls(self) -> ControlSnapshot:
        with self._lock:
            return ControlSnapshot(
                esp_enabled=self._esp_enabled,
                box_enabled=self._box_enabled,
                tracer_enabled=self._tracer_enabled,
                only_when_focused=self._only_when_focused,
                log_enabled=self._log_enabled,
                profile_name=self._profile_name,
                version=self._version,
            )

    def update_controls(
        self,
        *,
        esp_enabled: bool | None = None,
        box_enabled: bool | None = None,
        tracer_enabled: bool | None = None,
        only_when_focused: bool | None = None,
        log_enabled: bool | None = None,
        profile_name: str | None = None,
    ) -> None:
        with self._lock:
            changed = False
            if esp_enabled is not None and esp_enabled != self._esp_enabled:
                self._esp_enabled = esp_enabled
                changed = True
            if box_enabled is not None and box_enabled != self._box_enabled:
                self._box_enabled = box_enabled
                changed = True
            if tracer_enabled is not None and tracer_enabled != self._tracer_enabled:
                self._tracer_enabled = tracer_enabled
                changed = True
            if only_when_focused is not None and only_when_focused != self._only_when_focused:
                self._only_when_focused = only_when_focused
                changed = True
            if log_enabled is not None and log_enabled != self._log_enabled:
                self._log_enabled = log_enabled
                changed = True
            if profile_name is not None and profile_name != self._profile_name:
                self._profile_name = profile_name
                changed = True
            if changed:
                self._version += 1

    def get_status(self) -> StatusSnapshot:
        with self._lock:
            return self._status

    def set_status(self, status: StatusSnapshot) -> None:
        with self._lock:
            self._status = status

    def request_stop(self) -> None:
        self._stop_event.set()

    def should_stop(self) -> bool:
        return self._stop_event.is_set()


def _fmt_opt_hex(value: int | None) -> str:
    return hex(value) if value is not None else "null"


def _log_profile_details(logger: logging.Logger, profile: GameProfile) -> None:
    board_chain = " -> ".join(hex(off) for off in profile.board_offsets)
    logger.info(
        "[偏移参数] profile=%s | use_module_base=%s | base=%s | board_chain=[%s] | "
        "array=%s | max_used=%s | stride=%s | data_id=%s",
        profile.name,
        profile.use_module_base,
        hex(profile.base_address),
        board_chain,
        hex(profile.zombie_array_offset),
        hex(profile.zombie_max_used_offset),
        hex(profile.zombie_stride),
        _fmt_opt_hex(profile.zombie_data_id_offset),
    )
    logger.info(
        "[字段参数] coord=%s(%s, %s) | alt=%s | is_dead=%s | status=%s(dying=%s) | "
        "hurtbox=%s(%s,%s,%s,%s) | padding=(L%.0f,T%.0f,R%.0f,B%.0f) | "
        "fallback=(+%.0f,+%.0f,%.0fx%.0f) | logical=%dx%d",
        profile.zombie_coord_type,
        hex(profile.zombie_x_offset),
        hex(profile.zombie_y_offset),
        _fmt_opt_hex(profile.zombie_altitude_offset),
        _fmt_opt_hex(profile.zombie_is_dead_offset),
        _fmt_opt_hex(profile.zombie_status_offset),
        sorted(profile.dying_statuses),
        profile.use_hurtbox,
        _fmt_opt_hex(profile.hurtbox_x_offset),
        _fmt_opt_hex(profile.hurtbox_y_offset),
        _fmt_opt_hex(profile.hurtbox_w_offset),
        _fmt_opt_hex(profile.hurtbox_h_offset),
        profile.box_padding.left,
        profile.box_padding.top,
        profile.box_padding.right,
        profile.box_padding.bottom,
        profile.fallback_box.offset_x,
        profile.fallback_box.offset_y,
        profile.fallback_box.width,
        profile.fallback_box.height,
        profile.logical_width,
        profile.logical_height,
    )


def _log_diagnostics(
    logger: logging.Logger,
    diag: ReadDiagnostics,
    state: WindowState,
    profile: GameProfile,
) -> None:
    if diag.stage == "null_app":
        logger.warning(
            "[内存诊断] base=0x%08X 读出 app_ptr=0x%08X（无效指针）。"
            "请确认 offsets.json 中 base_address 是否匹配当前 PvZ 版本。",
            diag.resolved_base,
            diag.app_ptr,
        )
        return

    if diag.stage == "null_board":
        logger.info(
            "[内存诊断] base=0x%08X -> app=0x%08X -> board=0x%08X（主菜单/非对局状态，或 board_offsets 需调整）。",
            diag.resolved_base,
            diag.app_ptr,
            diag.board_ptr,
        )
        return

    if diag.stage == "empty_array":
        logger.info(
            "[内存诊断] base=0x%08X -> app=0x%08X -> board=0x%08X | array=0x%08X max_used=%d（暂无僵尸，或数组偏移需核对）。",
            diag.resolved_base,
            diag.app_ptr,
            diag.board_ptr,
            diag.array_ptr,
            diag.max_used,
        )
        return

    if diag.stage == "read_error":
        logger.warning(
            "[内存诊断] 读取僵尸数组失败: board=0x%08X array=0x%08X max_used=%d | err=%s",
            diag.board_ptr,
            diag.array_ptr,
            diag.max_used,
            diag.error_detail,
        )
        return

    logger.info(
        "[内存诊断] board=0x%08X array=0x%08X max_used=%d(cap=%d) | 存活绘制=%d | "
        "过滤(empty_id=%d, dead=%d, dying=%d, zero/nan=%d, range=%d, offscreen=%d) | "
        "框来源(hurtbox=%d, fallback=%d)",
        diag.board_ptr,
        diag.array_ptr,
        diag.max_used,
        diag.slot_count,
        diag.valid_count,
        diag.skipped_empty_id,
        diag.skipped_dead,
        diag.skipped_dying,
        diag.skipped_zero_or_nan,
        diag.skipped_out_of_range,
        diag.skipped_offscreen,
        diag.hurtbox_used_count,
        diag.fallback_used_count,
    )

    scale_x = state.width / float(profile.logical_width)
    scale_y = state.height / float(profile.logical_height)
    for sample in diag.valid_samples:
        b = sample.box
        px_l = int(round(b.x * scale_x))
        px_t = int(round(b.y * scale_y))
        px_r = int(round((b.x + b.width) * scale_x))
        px_b = int(round((b.y + b.height) * scale_y))
        logger.debug(
            "  [存活样本] slot[%d] addr=0x%08X id=%s dead=%s status=%s raw=(%.1f, %.1f) "
            "logic_box=(%.1f, %.1f, %.1fx%.1f, %s) -> client_px=(%d, %d, %d, %d)",
            sample.slot_index,
            sample.slot_addr,
            _fmt_opt_hex(sample.data_id),
            sample.is_dead,
            sample.status,
            sample.raw_x,
            sample.raw_y,
            b.x,
            b.y,
            b.width,
            b.height,
            "hurtbox" if sample.used_hurtbox else "fallback",
            px_l,
            px_t,
            px_r,
            px_b,
        )

    if diag.filtered_samples and (diag.valid_count == 0 or logger.isEnabledFor(logging.DEBUG)):
        log_fn = logger.info if diag.valid_count == 0 else logger.debug
        for fs in diag.filtered_samples:
            pos_str = (
                f"({fs.raw_x:.1f}, {fs.raw_y:.1f})"
                if fs.raw_x is not None and fs.raw_y is not None
                else "N/A"
            )
            log_fn(
                "  [过滤样本] slot[%d] addr=0x%08X reason=%s id=%s dead=%s status=%s raw=%s",
                fs.slot_index,
                fs.slot_addr,
                fs.reason,
                _fmt_opt_hex(fs.data_id),
                fs.is_dead,
                fs.status,
                pos_str,
            )


class OverlayEngine:
    """管理叠加层窗口与内存读取循环（可运行在后台线程或前台 CLI 线程）。"""

    def __init__(
        self,
        config: AppConfig,
        config_path: Path,
        log_path: Path,
        dpi_mode: str,
        controls: ControlState,
        target_fps_override: int | None = None,
        log_level_override: str | None = None,
        enable_console_log: bool = False,
        created_default_config: bool = False,
    ) -> None:
        self._config = config
        self._config_path = config_path
        self._log_path = log_path
        self._dpi_mode = dpi_mode
        self.controls = controls
        self._fps_override = target_fps_override
        self._log_level_override = log_level_override
        self._enable_console_log = enable_console_log
        self._created_default_config = created_default_config
        self._thread: threading.Thread | None = None

    def start_background(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self.run_loop, name="PvZOverlayWorker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self.controls.request_stop()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _sleep_responsive(
        self,
        overlay: OverlayWindow,
        seconds: float,
        ctrl_version: int | None = None,
    ) -> None:
        deadline = time.perf_counter() + seconds
        while not self.controls.should_stop():
            if ctrl_version is not None and self.controls.snapshot_controls().version != ctrl_version:
                break
            overlay.pump_messages()
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            time.sleep(min(0.03, remaining))

    def _apply_logging(self, log_enabled: bool, level_name: str) -> logging.Logger:
        return setup_logging(
            log_file=self._log_path,
            level_name=level_name,
            enable_console=self._enable_console_log,
            enable_file=log_enabled,
        )

    def run_loop(self) -> None:
        config = self._config
        ctrl = self.controls.snapshot_controls()
        active_log_level = self._log_level_override or config.logging.level
        active_log_enabled = ctrl.log_enabled
        logger = self._apply_logging(active_log_enabled, active_log_level)

        target_fps = max(1, min(144, self._fps_override if self._fps_override is not None else config.render.target_fps))
        frame_interval = 1.0 / float(target_fps)

        logger.info("============================================================")
        logger.info(" PvZ 外部红框与射线叠加层启动 (DPI=%s, FPS=%d)", self._dpi_mode, target_fps)
        logger.info(
            " 配置文件: %s%s",
            self._config_path,
            "（首次运行自动生成）" if self._created_default_config else "",
        )
        _log_profile_details(logger, config.profile)
        logger.info("============================================================")

        overlay = OverlayWindow(
            box_enabled=ctrl.box_enabled,
            box_color_rgb=config.render.box_color_rgb,
            box_thickness=config.render.box_thickness,
            tracer_enabled=ctrl.tracer_enabled,
            tracer_anchor_x_ratio=config.render.tracer_anchor_x_ratio,
            tracer_anchor_y=config.render.tracer_anchor_y,
            tracer_dot_radius=config.render.tracer_dot_radius,
            tracer_thickness=config.render.tracer_thickness,
            tracer_color_rgb=config.render.tracer_color_rgb,
            logical_height=config.profile.logical_height,
        )
        reader = ZombieMemoryReader(config.profile)

        target: WindowTarget | None = None
        waiting_notified = False
        access_error_notified = False

        last_config_mtime_ns = self._config_path.stat().st_mtime_ns if self._config_path.is_file() else 0
        last_reload_check = time.perf_counter()
        applied_ctrl_version = ctrl.version

        last_diag_time = 0.0
        last_diag_signature: tuple[str, int, int] | None = None
        last_window_visible: bool | None = None

        try:
            while not self.controls.should_stop():
                now = time.perf_counter()

                # 1. 响应来自小界面的即时开关 / 档位切换
                ctrl = self.controls.snapshot_controls()
                if ctrl.version != applied_ctrl_version:
                    applied_ctrl_version = ctrl.version

                    # 切换日志开关
                    if ctrl.log_enabled != active_log_enabled:
                        active_log_enabled = ctrl.log_enabled
                        logger = self._apply_logging(active_log_enabled, active_log_level)
                        if active_log_enabled:
                            logger.info("[日志开关] 已开启文件调试日志: %s", self._log_path)
                            _log_profile_details(logger, config.profile)

                    # 切换游戏版本配置档
                    if ctrl.profile_name != config.profile.name:
                        try:
                            config = load_config(self._config_path, profile_override=ctrl.profile_name)
                            reader.update_profile(config.profile)
                            last_diag_signature = None
                            logger.info("[版本切换] 已切换配置档 -> %s", config.profile.name)
                            _log_profile_details(logger, config.profile)
                        except Exception as exc:
                            logger.warning("[版本切换失败] %s", exc)

                    overlay.update_style(
                        box_enabled=ctrl.box_enabled,
                        box_color_rgb=config.render.box_color_rgb,
                        box_thickness=config.render.box_thickness,
                        tracer_enabled=ctrl.tracer_enabled,
                        tracer_anchor_x_ratio=config.render.tracer_anchor_x_ratio,
                        tracer_anchor_y=config.render.tracer_anchor_y,
                        tracer_dot_radius=config.render.tracer_dot_radius,
                        tracer_thickness=config.render.tracer_thickness,
                        tracer_color_rgb=config.render.tracer_color_rgb,
                        logical_height=config.profile.logical_height,
                    )
                    if not ctrl.esp_enabled:
                        overlay.hide()

                # 2. 每秒检查 offsets.json 是否有外部编辑（自动热重载）
                if now - last_reload_check >= 1.0:
                    last_reload_check = now
                    try:
                        if self._config_path.is_file():
                            cur_mtime = self._config_path.stat().st_mtime_ns
                            if cur_mtime != last_config_mtime_ns:
                                new_cfg = load_config(self._config_path, profile_override=ctrl.profile_name)
                                last_config_mtime_ns = cur_mtime
                                config = new_cfg
                                reader.update_profile(config.profile)
                                if self._fps_override is None:
                                    target_fps = max(1, min(144, config.render.target_fps))
                                    frame_interval = 1.0 / float(target_fps)
                                if self._log_level_override is None:
                                    active_log_level = config.logging.level
                                    update_log_level(logger, active_log_level)
                                overlay.update_style(
                                    box_enabled=ctrl.box_enabled,
                                    box_color_rgb=config.render.box_color_rgb,
                                    box_thickness=config.render.box_thickness,
                                    tracer_enabled=ctrl.tracer_enabled,
                                    tracer_anchor_x_ratio=config.render.tracer_anchor_x_ratio,
                                    tracer_anchor_y=config.render.tracer_anchor_y,
                                    tracer_dot_radius=config.render.tracer_dot_radius,
                                    tracer_thickness=config.render.tracer_thickness,
                                    tracer_color_rgb=config.render.tracer_color_rgb,
                                    logical_height=config.profile.logical_height,
                                )
                                last_diag_signature = None
                                logger.info("[配置热重载] 已应用更新后的 offsets.json (profile=%s)", config.profile.name)
                                _log_profile_details(logger, config.profile)
                    except Exception as exc:
                        last_config_mtime_ns = self._config_path.stat().st_mtime_ns if self._config_path.is_file() else 0
                        logger.warning("[配置热重载失败] %s", exc)

                # 3. 总开关关闭时：隐藏叠加层并低功耗休眠
                if not ctrl.esp_enabled:
                    overlay.hide()
                    self.controls.set_status(
                        StatusSnapshot(
                            state="off",
                            headline="透视已关闭",
                            detail="点击上方开关随时重新启用",
                            zombie_count=0,
                            available_profiles=config.available_profiles,
                            active_profile=config.profile.name,
                        )
                    )
                    self._sleep_responsive(overlay, 0.1, applied_ctrl_version)
                    continue

                # 4. 查找并绑定 PvZ 窗口
                if target is None:
                    found = find_game_window(config.profile)
                    if found is None:
                        overlay.hide()
                        self.controls.set_status(
                            StatusSnapshot(
                                state="waiting",
                                headline="等待游戏",
                                detail="请以窗口模式启动《植物大战僵尸》",
                                zombie_count=0,
                                available_profiles=config.available_profiles,
                                active_profile=config.profile.name,
                            )
                        )
                        if not waiting_notified:
                            logger.info(
                                "[等待游戏] 未找到 PvZ 窗口（进程=%s，标题=%s）",
                                list(config.profile.process_names),
                                list(config.profile.window_titles),
                            )
                            waiting_notified = True
                        self._sleep_responsive(overlay, 0.8, applied_ctrl_version)
                        continue

                    try:
                        reader.attach(found.pid)
                    except (pymem.exception.CouldNotOpenProcess, pymem.exception.ProcessError, OSError) as exc:
                        overlay.hide()
                        self.controls.set_status(
                            StatusSnapshot(
                                state="error",
                                headline="权限不足",
                                detail="请右键以管理员身份运行本程序",
                                zombie_count=0,
                                available_profiles=config.available_profiles,
                                active_profile=config.profile.name,
                            )
                        )
                        if not access_error_notified:
                            logger.error(
                                "[附加失败] %s (PID=%d): %s",
                                found.process_name,
                                found.pid,
                                exc,
                            )
                            access_error_notified = True
                        self._sleep_responsive(overlay, 1.2, applied_ctrl_version)
                        continue

                    target = found
                    waiting_notified = False
                    access_error_notified = False
                    last_diag_signature = None
                    last_diag_time = 0.0
                    last_window_visible = None
                    logger.info(
                        "[已绑定] hwnd=0x%X 标题='%s' 进程=%s (PID=%d) 基址=0x%08X",
                        target.hwnd,
                        target.title,
                        target.process_name,
                        target.pid,
                        reader.resolved_base_address,
                    )

                # 5. 同步窗口、读取存活僵尸并绘制
                frame_start = time.perf_counter()
                state = get_window_state(target.hwnd)

                if not state.alive:
                    logger.info("[窗口关闭] 游戏窗口已关闭，等待重新绑定...")
                    reader.close()
                    overlay.hide()
                    target = None
                    self._sleep_responsive(overlay, 0.4)
                    continue

                if last_window_visible != state.visible:
                    logger.info(
                        "[窗口状态] visible=%s minimized=%s rect=(%d,%d,%dx%d)",
                        state.visible,
                        state.minimized,
                        state.left,
                        state.top,
                        state.width,
                        state.height,
                    )
                    last_window_visible = state.visible

                is_shown = overlay.sync_to_target(
                    state=state,
                    target_hwnd=target.hwnd,
                    only_when_focused=ctrl.only_when_focused,
                )

                if is_shown:
                    logging_active = active_log_enabled or self._enable_console_log
                    want_periodic_diag = logging_active and (
                        frame_start - last_diag_time >= config.logging.diagnostic_interval_sec
                    )
                    result = reader.read_zombie_boxes_with_diag(
                        collect_samples=want_periodic_diag or (logging_active and last_diag_signature is None),
                        valid_sample_limit=config.logging.sample_zombies_limit,
                        filtered_sample_limit=config.logging.log_filtered_samples,
                    )
                    diag = result.diag

                    if logging_active:
                        cur_sig = (diag.stage, diag.valid_count, diag.max_used)
                        if cur_sig != last_diag_signature or want_periodic_diag:
                            if not (want_periodic_diag or last_diag_signature is None) and (
                                diag.valid_count > 0 or diag.max_used > 0
                            ):
                                result = reader.read_zombie_boxes_with_diag(
                                    collect_samples=True,
                                    valid_sample_limit=config.logging.sample_zombies_limit,
                                    filtered_sample_limit=config.logging.log_filtered_samples,
                                )
                                diag = result.diag
                            _log_diagnostics(logger, diag, state, config.profile)
                            last_diag_signature = cur_sig
                            last_diag_time = frame_start

                    # 更新小界面实时状态
                    if diag.stage == "null_app":
                        self.controls.set_status(
                            StatusSnapshot(
                                state="error",
                                headline="偏移不匹配",
                                detail=f"{target.process_name} · 请切换下方游戏版本档位",
                                zombie_count=0,
                                available_profiles=config.available_profiles,
                                active_profile=config.profile.name,
                            )
                        )
                    elif diag.stage == "null_board":
                        self.controls.set_status(
                            StatusSnapshot(
                                state="menu",
                                headline="已连接 · 主菜单",
                                detail=f"{target.process_name} ({state.width}×{state.height})",
                                zombie_count=0,
                                available_profiles=config.available_profiles,
                                active_profile=config.profile.name,
                            )
                        )
                    else:
                        self.controls.set_status(
                            StatusSnapshot(
                                state="active",
                                headline=f"已连接 · 存活僵尸 {diag.valid_count}",
                                detail=f"{target.process_name} ({state.width}×{state.height})",
                                zombie_count=diag.valid_count,
                                available_profiles=config.available_profiles,
                                active_profile=config.profile.name,
                            )
                        )

                    pixel_boxes = scale_boxes_to_client(
                        boxes=result.boxes,
                        logical_width=config.profile.logical_width,
                        logical_height=config.profile.logical_height,
                        client_width=state.width,
                        client_height=state.height,
                    )
                    overlay.update_boxes(pixel_boxes)
                    overlay.pump_messages()

                    elapsed = time.perf_counter() - frame_start
                    sleep_time = frame_interval - elapsed
                    if sleep_time > 0.001:
                        time.sleep(sleep_time)
                else:
                    self.controls.set_status(
                        StatusSnapshot(
                            state="menu",
                            headline="已连接 · 窗口隐藏",
                            detail="游戏最小化或未获焦点，叠加层已暂停",
                            zombie_count=0,
                            available_profiles=config.available_profiles,
                            active_profile=config.profile.name,
                        )
                    )
                    overlay.pump_messages()
                    time.sleep(0.08)

        except KeyboardInterrupt:
            logger.info("[退出] 收到中断信号，正在清理资源...")
        finally:
            reader.close()
            overlay.destroy()
            logger.info("[已退出] 资源清理完成。")
            close_logging(logger)
