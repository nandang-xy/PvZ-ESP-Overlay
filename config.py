"""配置加载与十六进制偏移解析模块。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def parse_hex_int(value: Any, field_name: str) -> int:
    """解析十进制整数或十六进制字符串（如 '0x6A9EC0'）。"""
    if isinstance(value, bool):
        raise ValueError(f"配置项 {field_name} 不能为布尔值: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text, 0)
        except ValueError as exc:
            raise ValueError(f"配置项 {field_name} 不是有效的整数/十六进制值: {value!r}") from exc
    raise ValueError(f"配置项 {field_name} 类型无效: {type(value).__name__}")


def parse_optional_hex_int(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    return parse_hex_int(value, field_name)


@dataclass(frozen=True)
class BoxPadding:
    left: float
    top: float
    right: float
    bottom: float


@dataclass(frozen=True)
class FallbackBox:
    offset_x: float
    offset_y: float
    width: float
    height: float


@dataclass(frozen=True)
class RenderConfig:
    target_fps: int
    box_enabled: bool
    box_color_rgb: tuple[int, int, int]
    box_thickness: int
    only_when_focused: bool
    tracer_enabled: bool
    tracer_anchor_x_ratio: float
    tracer_anchor_y: float
    tracer_dot_radius: int
    tracer_thickness: int
    tracer_color_rgb: tuple[int, int, int]


@dataclass(frozen=True)
class LoggingConfig:
    enabled: bool
    level: str
    file: str
    diagnostic_interval_sec: float
    sample_zombies_limit: int
    log_filtered_samples: int


@dataclass(frozen=True)
class GameProfile:
    name: str
    process_names: tuple[str, ...]
    window_titles: tuple[str, ...]
    window_classes: tuple[str, ...]

    use_module_base: bool
    base_address: int
    board_offsets: tuple[int, ...]

    zombie_array_offset: int
    zombie_max_used_offset: int
    zombie_stride: int
    zombie_data_id_offset: int | None

    zombie_coord_type: str  # "float" or "int"
    zombie_x_offset: int
    zombie_y_offset: int
    zombie_altitude_offset: int | None

    zombie_is_dead_offset: int | None
    zombie_status_offset: int | None
    dying_statuses: frozenset[int]

    use_hurtbox: bool
    hurtbox_x_offset: int | None
    hurtbox_y_offset: int | None
    hurtbox_w_offset: int | None
    hurtbox_h_offset: int | None
    box_padding: BoxPadding
    fallback_box: FallbackBox

    logical_width: int
    logical_height: int
    max_slots_cap: int


@dataclass(frozen=True)
class AppConfig:
    profile: GameProfile
    render: RenderConfig
    logging: LoggingConfig
    available_profiles: tuple[str, ...]


def load_config(config_path: str | Path, profile_override: str | None = None) -> AppConfig:
    path = Path(config_path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到配置文件: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)

    profiles_raw = raw.get("profiles")
    if not isinstance(profiles_raw, dict) or not profiles_raw:
        raise ValueError("配置文件缺少有效的 profiles 节点")

    profile_name = profile_override or raw.get("active_profile")
    if profile_name not in profiles_raw:
        available = ", ".join(profiles_raw.keys())
        raise ValueError(f"未找到配置档 '{profile_name}'，可用配置档: {available}")

    p = profiles_raw[profile_name]
    r = raw.get("render", {})
    log_raw = raw.get("logging", {})

    rgb_raw = r.get("box_color_rgb", [255, 0, 0])
    if not (isinstance(rgb_raw, list) and len(rgb_raw) == 3):
        raise ValueError("render.box_color_rgb 必须是长度为 3 的 [R, G, B] 列表")
    box_color = (
        max(0, min(255, int(rgb_raw[0]))),
        max(0, min(255, int(rgb_raw[1]))),
        max(0, min(255, int(rgb_raw[2]))),
    )

    tr_rgb_raw = r.get("tracer_color_rgb", rgb_raw)
    if not (isinstance(tr_rgb_raw, list) and len(tr_rgb_raw) == 3):
        raise ValueError("render.tracer_color_rgb 必须是长度为 3 的 [R, G, B] 列表")
    tracer_color = (
        max(0, min(255, int(tr_rgb_raw[0]))),
        max(0, min(255, int(tr_rgb_raw[1]))),
        max(0, min(255, int(tr_rgb_raw[2]))),
    )

    render_cfg = RenderConfig(
        target_fps=max(1, min(144, int(r.get("target_fps", 60)))),
        box_enabled=bool(r.get("box_enabled", True)),
        box_color_rgb=box_color,
        box_thickness=max(1, min(8, int(r.get("box_thickness", 2)))),
        only_when_focused=bool(r.get("only_when_focused", False)),
        tracer_enabled=bool(r.get("tracer_enabled", True)),
        tracer_anchor_x_ratio=max(0.0, min(1.0, float(r.get("tracer_anchor_x_ratio", 0.5)))),
        tracer_anchor_y=max(0.0, min(600.0, float(r.get("tracer_anchor_y", 8.0)))),
        tracer_dot_radius=max(0, min(16, int(r.get("tracer_dot_radius", 4)))),
        tracer_thickness=max(1, min(6, int(r.get("tracer_thickness", 1)))),
        tracer_color_rgb=tracer_color,
    )

    log_cfg = LoggingConfig(
        enabled=bool(log_raw.get("enabled", False)),
        level=str(log_raw.get("level", "DEBUG")).strip().upper(),
        file=str(log_raw.get("file", "pvz-esp-overlay.log")).strip() or "pvz-esp-overlay.log",
        diagnostic_interval_sec=max(0.2, float(log_raw.get("diagnostic_interval_sec", 2.0))),
        sample_zombies_limit=max(0, min(20, int(log_raw.get("sample_zombies_limit", 5)))),
        log_filtered_samples=max(0, min(20, int(log_raw.get("log_filtered_samples", 3)))),
    )

    coord_type = str(p.get("zombie_coord_type", "float")).strip().lower()
    if coord_type not in ("float", "int"):
        raise ValueError(f"zombie_coord_type 只能为 'float' 或 'int'，当前值: {coord_type!r}")

    pad_raw = p.get("box_padding", {})
    box_padding = BoxPadding(
        left=float(pad_raw.get("left", 18)),
        top=float(pad_raw.get("top", 16)),
        right=float(pad_raw.get("right", 18)),
        bottom=float(pad_raw.get("bottom", 6)),
    )

    fb = p.get("fallback_box", {})
    fallback = FallbackBox(
        offset_x=float(fb.get("offset_x", 18)),
        offset_y=float(fb.get("offset_y", -16)),
        width=float(fb.get("width", 78)),
        height=float(fb.get("height", 137)),
    )

    board_offsets_raw = p.get("board_offsets", ["0x768"])
    if not isinstance(board_offsets_raw, list):
        raise ValueError("board_offsets 必须为偏移列表，例如 [\"0x768\"]")

    stride = parse_hex_int(p["zombie_stride"], "zombie_stride")
    if stride <= 0 or stride > 0x2000:
        raise ValueError(f"zombie_stride 异常: {hex(stride)}")

    profile = GameProfile(
        name=profile_name,
        process_names=tuple(str(x) for x in p.get("process_names", ["PlantsVsZombies.exe"])),
        window_titles=tuple(str(x) for x in p.get("window_titles", ["Plants vs. Zombies"])),
        window_classes=tuple(str(x) for x in p.get("window_classes", ["MainWindow"])),
        use_module_base=bool(p.get("use_module_base", False)),
        base_address=parse_hex_int(p["base_address"], "base_address"),
        board_offsets=tuple(
            parse_hex_int(off, f"board_offsets[{idx}]")
            for idx, off in enumerate(board_offsets_raw)
        ),
        zombie_array_offset=parse_hex_int(p["zombie_array_offset"], "zombie_array_offset"),
        zombie_max_used_offset=parse_hex_int(
            p["zombie_max_used_offset"], "zombie_max_used_offset"
        ),
        zombie_stride=stride,
        zombie_data_id_offset=parse_optional_hex_int(
            p.get("zombie_data_id_offset"), "zombie_data_id_offset"
        ),
        zombie_coord_type=coord_type,
        zombie_x_offset=parse_hex_int(p["zombie_x_offset"], "zombie_x_offset"),
        zombie_y_offset=parse_hex_int(p["zombie_y_offset"], "zombie_y_offset"),
        zombie_altitude_offset=parse_optional_hex_int(
            p.get("zombie_altitude_offset"), "zombie_altitude_offset"
        ),
        zombie_is_dead_offset=parse_optional_hex_int(
            p.get("zombie_is_dead_offset"), "zombie_is_dead_offset"
        ),
        zombie_status_offset=parse_optional_hex_int(
            p.get("zombie_status_offset"), "zombie_status_offset"
        ),
        dying_statuses=frozenset(int(x) for x in p.get("dying_statuses", [1, 2, 3])),
        use_hurtbox=bool(p.get("use_hurtbox", True)),
        hurtbox_x_offset=parse_optional_hex_int(p.get("hurtbox_x_offset"), "hurtbox_x_offset"),
        hurtbox_y_offset=parse_optional_hex_int(p.get("hurtbox_y_offset"), "hurtbox_y_offset"),
        hurtbox_w_offset=parse_optional_hex_int(p.get("hurtbox_w_offset"), "hurtbox_w_offset"),
        hurtbox_h_offset=parse_optional_hex_int(p.get("hurtbox_h_offset"), "hurtbox_h_offset"),
        box_padding=box_padding,
        fallback_box=fallback,
        logical_width=max(1, int(p.get("logical_width", 800))),
        logical_height=max(1, int(p.get("logical_height", 600))),
        max_slots_cap=max(1, min(4096, int(p.get("max_slots_cap", 1024)))),
    )

    return AppConfig(
        profile=profile,
        render=render_cfg,
        logging=log_cfg,
        available_profiles=tuple(profiles_raw.keys()),
    )
