"""单机版《植物大战僵尸》(PvZ) 外部红框与射线叠加层主入口（默认轻量开关界面，隐藏控制台与日志）。"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys

from config import AppConfig, load_config
from engine import ControlState, OverlayEngine, scale_boxes_to_client
from logger import setup_logging
from window_tracker import enable_dpi_awareness

__all__ = ["scale_boxes_to_client", "main"]


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_dir() -> Path:
    """获取程序运行目录：打包为 EXE 时返回 EXE 所在目录，源码运行时返回脚本目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_bundled_resource(filename: str) -> Path | None:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / filename
        if candidate.is_file():
            return candidate
    local = Path(__file__).resolve().parent / filename
    return local if local.is_file() else None


def ensure_config_exists(config_path: Path) -> bool:
    """若外部 offsets.json 不存在，则从内置模板自动释放一份到程序同目录。"""
    if config_path.is_file():
        return False
    bundled = get_bundled_resource("offsets.json")
    if bundled is not None and bundled.resolve() != config_path.resolve():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bundled, config_path)
        return True
    return False


def _resolve_log_path(config: AppConfig, cli_log_file: Path | None) -> Path:
    if cli_log_file is not None:
        return cli_log_file.resolve()
    cfg_path = Path(config.logging.file)
    if cfg_path.is_absolute():
        return cfg_path
    return (get_app_dir() / cfg_path).resolve()


def parse_args() -> argparse.Namespace:
    default_config = get_app_dir() / "offsets.json"
    parser = argparse.ArgumentParser(
        description="单机版《植物大战僵尸》(PvZ) 外部红框与顶部射线叠加层"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=default_config,
        help="偏移配置文件路径（默认程序同目录 offsets.json）",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=None,
        help="指定 offsets.json 中的配置档名称（如 pvz_goty_1_2_0_1096 / pvz_1_0_0_1051）",
    )
    parser.add_argument(
        "--fps",
        type=int,
        default=None,
        help="覆盖刷新率上限（建议 30-60，默认读取配置文件）",
    )
    parser.add_argument(
        "--only-focused",
        action="store_true",
        help="仅当 PvZ 窗口处于前台焦点时显示叠加层",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="以无界面控制台模式运行并实时输出日志（适用于终端调试）",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default=None,
        help="覆盖日志级别（DEBUG / INFO / WARNING / ERROR）",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="覆盖日志文件路径（默认程序同目录 pvz-esp-overlay.log）",
    )
    return parser.parse_args()


def _show_error_box(title: str, message: str) -> None:
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
    except Exception:
        pass


def main() -> int:
    args = parse_args()
    dpi_mode = enable_dpi_awareness()

    config_path = args.config.resolve()
    try:
        created_default = ensure_config_exists(config_path)
        config = load_config(config_path, profile_override=args.profile)
    except Exception as exc:
        err_msg = f"配置文件加载失败：\n{exc}\n\n配置路径：{config_path}"
        if args.cli and sys.stderr is not None:
            print(f"[配置错误] {exc}", file=sys.stderr)
        else:
            _show_error_box("PvZ ESP - 配置错误", err_msg)
        return 1

    log_path = _resolve_log_path(config, args.log_file)
    log_enabled = bool(args.cli or config.logging.enabled or args.log_file is not None)

    controls = ControlState(
        esp_enabled=True,
        box_enabled=config.render.box_enabled,
        tracer_enabled=config.render.tracer_enabled,
        only_when_focused=args.only_focused or config.render.only_when_focused,
        log_enabled=log_enabled,
        profile_name=config.profile.name,
        available_profiles=config.available_profiles,
    )

    engine = OverlayEngine(
        config=config,
        config_path=config_path,
        log_path=log_path,
        dpi_mode=dpi_mode,
        controls=controls,
        target_fps_override=args.fps,
        log_level_override=args.log_level,
        enable_console_log=bool(args.cli),
        created_default_config=created_default,
    )

    try:
        if args.cli:
            engine.run_loop()
        else:
            from ui import run_control_panel

            icon_path = get_bundled_resource("app.ico")
            run_control_panel(
                engine=engine,
                controls=controls,
                config_path=config_path,
                log_path=log_path,
                icon_path=icon_path,
            )
        return 0
    except Exception as exc:
        try:
            err_logger = setup_logging(
                log_file=log_path,
                level_name="ERROR",
                enable_console=bool(args.cli),
                enable_file=True,
            )
            err_logger.exception("[致命错误] 程序异常退出: %s", exc)
        except Exception:
            pass
        if not args.cli:
            _show_error_box(
                "PvZ ESP - 运行错误",
                f"程序遇到异常并已将详细信息写入日志：\n{log_path}\n\n{exc}",
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
