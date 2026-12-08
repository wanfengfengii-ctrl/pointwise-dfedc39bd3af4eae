"""hipotwire：耐压台线路件打包与流式接收库。

公开接口：

- pack(frame_id, samples) -> bytes：构造一个线路件。
- Receiver.feed(chunk) -> list[(id, 原样 bytes, 峰峰值 int)]：流式接收。
- Receiver.finish()：丢弃流末截件并复位。

线路格式见 FORMAT.md，可脱离本库手工构造。
"""

from ._wire import (
    GROUP_BYTES,
    MAX_CHUNK,
    MAX_GROUPS,
    Receiver,
    pack,
)

__all__ = ["pack", "Receiver", "GROUP_BYTES", "MAX_GROUPS", "MAX_CHUNK"]
__version__ = "1.0.0"
