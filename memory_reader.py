"""外部进程只读内存解析模块：读取 PvZ 僵尸实体列表、过滤无效槽位并输出诊断信息。"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import struct

import pymem
import pymem.exception

from config import GameProfile

# PopCap SexyAppFramework DataArray 槽位 ID 的高 16 位为代际键，为 0 表示空槽位/已释放
DATA_ID_KEY_MASK = 0xFFFF0000
MIN_VALID_PTR = 0x00010000


@dataclass(frozen=True)
class ZombieBox:
    """游戏逻辑坐标系（默认 800x600）下的存活僵尸矩形框。"""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class SlotSample:
    slot_index: int
    slot_addr: int
    data_id: int | None
    is_dead: int | None
    status: int | None
    raw_x: float
    raw_y: float
    box: ZombieBox
    used_hurtbox: bool


@dataclass(frozen=True)
class FilteredSlotSample:
    slot_index: int
    slot_addr: int
    reason: str
    data_id: int | None
    is_dead: int | None
    status: int | None
    raw_x: float | None
    raw_y: float | None


@dataclass
class ReadDiagnostics:
    stage: str = "not_attached"
    resolved_base: int = 0
    app_ptr: int = 0
    board_ptr: int = 0
    array_ptr: int = 0
    max_used: int = 0
    slot_count: int = 0
    valid_count: int = 0
    skipped_empty_id: int = 0
    skipped_dead: int = 0
    skipped_dying: int = 0
    skipped_zero_or_nan: int = 0
    skipped_out_of_range: int = 0
    skipped_offscreen: int = 0
    hurtbox_used_count: int = 0
    fallback_used_count: int = 0
    valid_samples: list[SlotSample] = field(default_factory=list)
    filtered_samples: list[FilteredSlotSample] = field(default_factory=list)
    error_detail: str | None = None


@dataclass(frozen=True)
class ReadResult:
    boxes: list[ZombieBox]
    diag: ReadDiagnostics


def parse_zombie_buffer_with_diag(
    raw: bytes,
    slot_count: int,
    profile: GameProfile,
    array_base_addr: int = 0,
    collect_samples: bool = False,
    valid_sample_limit: int = 5,
    filtered_sample_limit: int = 3,
) -> tuple[list[ZombieBox], ReadDiagnostics]:
    """解析整块僵尸数组缓冲区，并返回存活僵尸框及详细过滤统计。"""
    diag = ReadDiagnostics(stage="ok", array_ptr=array_base_addr, slot_count=slot_count)
    stride = profile.zombie_stride
    expected_len = slot_count * stride
    if len(raw) < expected_len or slot_count <= 0:
        diag.stage = "read_error"
        diag.error_detail = f"缓冲区长度不足: got={len(raw)}, expected={expected_len}"
        return [], diag

    coord_fmt = "<f" if profile.zombie_coord_type == "float" else "<i"
    data_id_off = profile.zombie_data_id_offset
    dead_off = profile.zombie_is_dead_offset
    status_off = profile.zombie_status_offset
    dying_statuses = profile.dying_statuses

    can_read_hurtbox = (
        profile.use_hurtbox
        and profile.hurtbox_x_offset is not None
        and profile.hurtbox_y_offset is not None
        and profile.hurtbox_w_offset is not None
        and profile.hurtbox_h_offset is not None
        and max(
            profile.hurtbox_x_offset,
            profile.hurtbox_y_offset,
            profile.hurtbox_w_offset,
            profile.hurtbox_h_offset,
        )
        + 4
        <= stride
    )

    fb = profile.fallback_box
    pad = profile.box_padding
    alt_off = profile.zombie_altitude_offset
    logical_w = float(profile.logical_width)
    logical_h = float(profile.logical_height)
    boxes: list[ZombieBox] = []

    def _record_filtered(
        idx: int,
        slot_addr: int,
        reason: str,
        data_id: int | None,
        is_dead: int | None,
        status: int | None,
        rx: float | None,
        ry: float | None,
    ) -> None:
        if collect_samples and len(diag.filtered_samples) < filtered_sample_limit:
            diag.filtered_samples.append(
                FilteredSlotSample(
                    slot_index=idx,
                    slot_addr=slot_addr,
                    reason=reason,
                    data_id=data_id,
                    is_dead=is_dead,
                    status=status,
                    raw_x=rx,
                    raw_y=ry,
                )
            )

    for idx in range(slot_count):
        base = idx * stride
        slot_addr = array_base_addr + base

        data_id: int | None = None
        is_dead: int | None = None
        status: int | None = None

        # 1. 过滤 DataArray 空槽位/已回收槽位
        if data_id_off is not None and base + data_id_off + 4 <= expected_len:
            (data_id,) = struct.unpack_from("<I", raw, base + data_id_off)
            if (data_id & DATA_ID_KEY_MASK) == 0:
                diag.skipped_empty_id += 1
                _record_filtered(idx, slot_addr, "empty_id", data_id, None, None, None, None)
                continue

        # 2. 过滤已死亡/已消失僵尸
        if dead_off is not None and base + dead_off < expected_len:
            is_dead = raw[base + dead_off]
            if is_dead != 0:
                diag.skipped_dead += 1
                _record_filtered(idx, slot_addr, "dead", data_id, is_dead, None, None, None)
                continue

        # 3. 过滤正在播放倒地/烧焦/碾压等死亡动画的僵尸
        if (
            status_off is not None
            and dying_statuses
            and base + status_off + 4 <= expected_len
        ):
            (status,) = struct.unpack_from("<i", raw, base + status_off)
            if status in dying_statuses:
                diag.skipped_dying += 1
                _record_filtered(idx, slot_addr, "dying_status", data_id, is_dead, status, None, None)
                continue

        # 4. 读取僵尸坐标并过滤 NaN / (0, 0) / 异常值
        if base + max(profile.zombie_x_offset, profile.zombie_y_offset) + 4 > expected_len:
            diag.skipped_out_of_range += 1
            continue
        (x_val,) = struct.unpack_from(coord_fmt, raw, base + profile.zombie_x_offset)
        (y_val,) = struct.unpack_from(coord_fmt, raw, base + profile.zombie_y_offset)
        x = float(x_val)
        y = float(y_val)

        if not (math.isfinite(x) and math.isfinite(y)):
            diag.skipped_zero_or_nan += 1
            _record_filtered(idx, slot_addr, "nan_or_inf", data_id, is_dead, status, x, y)
            continue
        if abs(x) < 1e-3 and abs(y) < 1e-3:
            diag.skipped_zero_or_nan += 1
            _record_filtered(idx, slot_addr, "zero_pos", data_id, is_dead, status, x, y)
            continue
        if abs(x) > 5000.0 or abs(y) > 5000.0:
            diag.skipped_out_of_range += 1
            _record_filtered(idx, slot_addr, "absurd_pos", data_id, is_dead, status, x, y)
            continue

        # 4.5 读取腾空高度 mAltitude（如撑杆跳/气球/蹦极/跳跳僵尸），向上修正视觉 Y
        altitude = 0.0
        if alt_off is not None and base + alt_off + 4 <= expected_len:
            (alt_val,) = struct.unpack_from("<f", raw, base + alt_off)
            if math.isfinite(alt_val) and -50.0 <= alt_val <= 400.0:
                altitude = float(alt_val)

        # 5. 计算矩形框（优先受击框 hurtbox + 外扩 padding 完整包住整只僵尸；否则回退固定框）
        bx = x + fb.offset_x
        by = y - altitude + fb.offset_y
        bw = fb.width
        bh = fb.height
        used_hurtbox = False

        if can_read_hurtbox:
            (hx,) = struct.unpack_from("<i", raw, base + profile.hurtbox_x_offset)  # type: ignore[operator]
            (hy,) = struct.unpack_from("<i", raw, base + profile.hurtbox_y_offset)  # type: ignore[operator]
            (hw,) = struct.unpack_from("<i", raw, base + profile.hurtbox_w_offset)  # type: ignore[operator]
            (hh,) = struct.unpack_from("<i", raw, base + profile.hurtbox_h_offset)  # type: ignore[operator]
            if 5 <= hw <= 400 and 5 <= hh <= 400 and -300 <= hx <= 300 and -300 <= hy <= 300:
                bx = x + float(hx) - pad.left
                by = y - altitude + float(hy) - pad.top
                bw = float(hw) + pad.left + pad.right
                bh = float(hh) + pad.top + pad.bottom
                used_hurtbox = True

        if bw <= 0.0 or bh <= 0.0:
            diag.skipped_out_of_range += 1
            continue

        # 6. 过滤完全离开屏幕可视区域的僵尸（例如选卡预览区或已走出屏幕）
        if bx + bw <= 0.0 or bx >= logical_w or by + bh <= 0.0 or by >= logical_h:
            diag.skipped_offscreen += 1
            _record_filtered(idx, slot_addr, "offscreen", data_id, is_dead, status, x, y)
            continue

        box = ZombieBox(x=bx, y=by, width=bw, height=bh)
        boxes.append(box)
        if used_hurtbox:
            diag.hurtbox_used_count += 1
        else:
            diag.fallback_used_count += 1

        if collect_samples and len(diag.valid_samples) < valid_sample_limit:
            diag.valid_samples.append(
                SlotSample(
                    slot_index=idx,
                    slot_addr=slot_addr,
                    data_id=data_id,
                    is_dead=is_dead,
                    status=status,
                    raw_x=x,
                    raw_y=y,
                    box=box,
                    used_hurtbox=used_hurtbox,
                )
            )

    diag.valid_count = len(boxes)
    return boxes, diag


def parse_zombie_buffer(raw: bytes, slot_count: int, profile: GameProfile) -> list[ZombieBox]:
    """从整块读取的僵尸数组字节缓冲区中解析存活且位于屏幕内的僵尸框。"""
    boxes, _ = parse_zombie_buffer_with_diag(raw, slot_count, profile, collect_samples=False)
    return boxes


class ZombieMemoryReader:
    """只读方式附加到单机 PvZ 进程并按帧批量读取僵尸列表。"""

    def __init__(self, profile: GameProfile) -> None:
        self.profile = profile
        self._pm: pymem.Pymem | None = None
        self._pid: int | None = None
        self._module_base: int = 0
        self._resolved_base: int = 0

    @property
    def attached_pid(self) -> int | None:
        return self._pid

    @property
    def module_base_address(self) -> int:
        return self._module_base

    @property
    def resolved_base_address(self) -> int:
        return self._resolved_base

    def _compute_resolved_base(self) -> int:
        if self.profile.use_module_base:
            return self._module_base + self.profile.base_address
        return self.profile.base_address

    def update_profile(self, profile: GameProfile) -> None:
        """热更新配置档（无需重新附加进程）。"""
        self.profile = profile
        if self._pm is not None:
            self._resolved_base = self._compute_resolved_base()

    def attach(self, pid: int) -> None:
        self.close()
        pm = pymem.Pymem()
        pm.open_process_from_id(pid)

        module_base = 0
        try:
            module_base = int(pm.process_base.lpBaseOfDll)
        except Exception:
            if self.profile.use_module_base:
                pm.close_process()
                raise

        self._pm = pm
        self._pid = pid
        self._module_base = module_base
        self._resolved_base = self._compute_resolved_base()

    def close(self) -> None:
        if self._pm is not None:
            try:
                self._pm.close_process()
            except Exception:
                pass
        self._pm = None
        self._pid = None
        self._module_base = 0
        self._resolved_base = 0

    def _read_uint32(self, address: int) -> int | None:
        if self._pm is None or address < MIN_VALID_PTR:
            return None
        try:
            return int(self._pm.read_uint(address))
        except (pymem.exception.MemoryReadError, pymem.exception.ProcessError, OSError):
            return None

    def read_zombie_boxes_with_diag(
        self,
        collect_samples: bool = False,
        valid_sample_limit: int = 5,
        filtered_sample_limit: int = 3,
    ) -> ReadResult:
        """遍历当前对局 Board 中的 DataArray<Zombie>，返回存活僵尸列表及诊断快照。"""
        diag = ReadDiagnostics(resolved_base=self._resolved_base)
        if self._pm is None:
            diag.stage = "not_attached"
            return ReadResult(boxes=[], diag=diag)

        # [base_address] -> LawnApp 指针
        app_ptr = self._read_uint32(self._resolved_base)
        if not app_ptr or app_ptr < MIN_VALID_PTR:
            diag.stage = "null_app"
            diag.app_ptr = app_ptr or 0
            return ReadResult(boxes=[], diag=diag)
        diag.app_ptr = app_ptr

        # 逐级解引用进入当前对局 Board 指针（主菜单/图鉴等非对局场景时通常为 0）
        ptr = app_ptr
        for offset in self.profile.board_offsets:
            next_ptr = self._read_uint32(ptr + offset)
            if not next_ptr or next_ptr < MIN_VALID_PTR:
                diag.stage = "null_board"
                diag.board_ptr = next_ptr or 0
                return ReadResult(boxes=[], diag=diag)
            ptr = next_ptr

        board_ptr = ptr
        diag.board_ptr = board_ptr

        array_ptr = self._read_uint32(board_ptr + self.profile.zombie_array_offset)
        max_used = self._read_uint32(board_ptr + self.profile.zombie_max_used_offset)
        diag.array_ptr = array_ptr or 0
        diag.max_used = max_used or 0

        if not array_ptr or array_ptr < MIN_VALID_PTR or not max_used or max_used <= 0:
            diag.stage = "empty_array"
            return ReadResult(boxes=[], diag=diag)

        slot_count = min(max_used, self.profile.max_slots_cap)
        total_bytes = slot_count * self.profile.zombie_stride

        try:
            raw = self._pm.read_bytes(array_ptr, total_bytes)
        except (pymem.exception.MemoryReadError, pymem.exception.ProcessError, OSError) as exc:
            diag.stage = "read_error"
            diag.slot_count = slot_count
            diag.error_detail = str(exc)
            return ReadResult(boxes=[], diag=diag)

        boxes, parse_diag = parse_zombie_buffer_with_diag(
            raw=raw,
            slot_count=slot_count,
            profile=self.profile,
            array_base_addr=array_ptr,
            collect_samples=collect_samples,
            valid_sample_limit=valid_sample_limit,
            filtered_sample_limit=filtered_sample_limit,
        )
        parse_diag.resolved_base = self._resolved_base
        parse_diag.app_ptr = app_ptr
        parse_diag.board_ptr = board_ptr
        parse_diag.max_used = max_used
        return ReadResult(boxes=boxes, diag=parse_diag)

    def read_zombie_boxes(self) -> list[ZombieBox]:
        return self.read_zombie_boxes_with_diag(collect_samples=False).boxes
