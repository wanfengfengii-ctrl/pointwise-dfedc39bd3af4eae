"""hipotwire 线路件编解码核心。

线路件（frame）字节布局，全部多字节整数为小端：

    偏移   长度  字段
    0      8     SYNC 固定标识 b"HIPT\\x01\\x00W\\r"
    8      4     id，正 u32（1 .. 2^32-1）
    12     1     groups，测次组数 g（1 .. 128）
    13     4     HCRC，CRC32，覆盖偏移 0..12 的 13 字节
    17     N     payload，g*512 字节，小端 i16 原样字节
    17+N   4     FCS，CRC32，覆盖此前全部字节（偏移 0 .. 16+N）

固定开销 21 字节，满足 N 字节占线 <= N + 4*(N/512) + 32。
"""

from __future__ import annotations

import struct
import sys
import zlib
from array import array

__all__ = ["pack", "Receiver", "GROUP_BYTES", "MAX_GROUPS", "MAX_CHUNK"]

GROUP_BYTES = 512
MAX_GROUPS = 128
MAX_CHUNK = 4096

_SYNC = b"HIPT\x01\x00W\r"
_U32_MAX = 0xFFFFFFFF
_HDR_CORE_SIZE = 13          # SYNC(8) + id(4) + groups(1)
_HDR_SIZE = _HDR_CORE_SIZE + 4   # 再加 HCRC(4)
_FCS_SIZE = 4
_MAX_PAYLOAD = MAX_GROUPS * GROUP_BYTES


def pack(frame_id, samples):
    """把一个测次打包为可直接上线路的 bytes。

    frame_id：正 u32 整数（bool 拒绝）；samples：1..128 组、每组 512 字节
    的 bytes-like（小端 i16 原样字节）。非法参数抛 ValueError。
    """
    if isinstance(frame_id, bool) or not isinstance(frame_id, int):
        raise ValueError("id 必须是正 u32 整数")
    if not 1 <= frame_id <= _U32_MAX:
        raise ValueError("id 必须落在 1 .. 2^32-1")
    try:
        view = memoryview(samples)
    except TypeError as exc:
        raise ValueError("samples 必须是 bytes-like 缓冲") from exc
    n = view.nbytes
    if n == 0 or n % GROUP_BYTES != 0 or n // GROUP_BYTES > MAX_GROUPS:
        raise ValueError("samples 必须是 1..128 组、每组 512 字节")

    groups = n // GROUP_BYTES
    core = struct.pack("<8sIB", _SYNC, frame_id, groups)
    header = core + struct.pack("<I", zlib.crc32(core) & _U32_MAX)
    crc = zlib.crc32(header)
    crc = zlib.crc32(view, crc) & _U32_MAX
    return b"".join((header, bytes(view), struct.pack("<I", crc)))


def _peak_to_peak(payload):
    """样值极差：max(i16) - min(i16)，payload 为小端 i16 字节。"""
    if sys.byteorder == "little":
        view = memoryview(payload).cast("h")
        low = high = view[0]
        for value in view:
            if value < low:
                low = value
            elif value > high:
                high = value
        return high - low
    # 可移植回退（非小端主机），零拷贝路径之外才会走到。
    iterator = struct.iter_unpack("<h", payload)
    low = high = next(iterator)[0]
    for (value,) in iterator:
        if value < low:
            low = value
        elif value > high:
            high = value
    return high - low


class Receiver:
    """单向流式接收器，逐块喂入线路字节，按序交付完整件。

    feed(chunk)：chunk 为不超过 4 KiB 的 bytes-like，返回本次调用交付的
    (测次号, 原样 bytes, 峰峰值) 列表；完整件一定在其末字节所在的调用
    中交付。坏标识、错长、验真失败的件不出记录。finish() 丢弃流末截件。
    """

    def __init__(self):
        self._buf = bytearray()

    def feed(self, chunk):
        try:
            view = memoryview(chunk)
        except TypeError as exc:
            raise ValueError("chunk 必须是 bytes-like 缓冲") from exc
        if view.nbytes > MAX_CHUNK:
            raise ValueError("单次 feed 不得超过 %d 字节" % MAX_CHUNK)

        buf = self._buf
        buf.extend(chunk)
        delivered = []
        scan = 0  # 始终相对当前 buf 的游标

        while True:
            sync_at = buf.find(_SYNC, scan)
            if sync_at == -1:
                # 没有标识：至多保留 SYNC-1 个尾字节，防止半截标识。
                keep = min(len(buf), len(_SYNC) - 1)
                if len(buf) > keep:
                    del buf[: len(buf) - keep]
                return delivered

            if len(buf) - sync_at < _HDR_SIZE:
                # 头部未到齐，保留自标识起的全部字节等后续块。
                del buf[:sync_at]
                return delivered

            header = buf[sync_at : sync_at + _HDR_SIZE]
            stored_hcrc = struct.unpack_from("<I", header, _HDR_CORE_SIZE)[0]
            if (zlib.crc32(header[:_HDR_CORE_SIZE]) & _U32_MAX) != stored_hcrc:
                # 标识撞上但头部验真不过：前移一字节继续找真标识。
                scan = sync_at + 1
                continue

            _, frame_id, groups = struct.unpack_from("<8sIB", header, 0)
            if not 1 <= groups <= MAX_GROUPS:
                # 错长（组数非法），跳过这个标识继续重同步。
                scan = sync_at + len(_SYNC)
                continue

            payload_len = groups * GROUP_BYTES
            end = sync_at + _HDR_SIZE + payload_len + _FCS_SIZE
            if end > len(buf):
                # 件未到齐（含 FCS），等后续 feed。
                del buf[:sync_at]
                return delivered

            stored_fcs = struct.unpack_from("<I", buf, end - _FCS_SIZE)[0]
            # 用 bytes 切片计算，避免 memoryview 导出缓冲导致后续无法紧缩。
            covered = bytes(buf[sync_at : end - _FCS_SIZE])
            if (zlib.crc32(covered) & _U32_MAX) != stored_fcs:
                # 整件验真失败：跳过该标识，其尾字节仍留缓冲以重同步，
                # 单字节增删后邻件标识可被重新找到。
                scan = sync_at + len(_SYNC)
                continue

            payload = bytes(buf[sync_at + _HDR_SIZE : end - _FCS_SIZE])
            delivered.append((frame_id, payload, _peak_to_peak(payload)))
            del buf[:end]
            scan = 0

    def finish(self):
        """复位接收器，丢弃流末尾不完整的截件。"""
        self._buf.clear()
        return None
