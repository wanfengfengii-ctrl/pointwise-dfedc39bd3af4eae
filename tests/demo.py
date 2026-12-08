#!/usr/bin/env python3
"""hipotwire 演示：正常收发、单字节故障下的受控丢弃与准时交付、非法输入拒绝。"""

import os
import random
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hipotwire import Receiver, pack


def main():
    rng = random.Random(20261208)

    print("== 1. 正常打包与流式接收 ==")
    payload_a = struct.pack("<10h", -32768, 32767, 0, 0, 0, 0, 0, 0, 0, 0)
    payload_a += b"\x00" * (512 - len(payload_a))
    payload_b = rng.randbytes(2 * 512)
    wire = pack(1001, payload_a) + pack(1002, payload_b)
    print("线路长度: %d 字节（A 组占线 %d，B 组占线 %d）"
          % (len(wire), len(pack(1001, payload_a)), len(pack(1002, payload_b))))

    rx = Receiver()
    delivered = []
    i = 0
    while i < len(wire):
        step = rng.randint(1, 4096)
        delivered.extend(rx.feed(wire[i : i + step]))
        i += step
    for fid, original, p2p in delivered:
        print("  收到测次号=%d 原样长度=%d 峰峰值=%d" % (fid, len(original), p2p))
    assert delivered[0][2] == 65535, "以 -32768/32767 开头的组峰峰值应为 65535"

    print("\n== 2. 单字节替换：受损件丢弃，邻件准时、原样、不重号 ==")
    p1, p2, p3 = (rng.randbytes(512) for _ in range(3))
    blob = pack(1, p1) + pack(2, p2) + pack(3, p3)
    damaged = bytearray(blob)
    damaged[25] ^= 0x5A  # 落在 1 号件内部
    rx = Receiver()
    got = []
    i = 0
    while i < len(damaged):
        step = rng.randint(1, 4096)
        got.extend(rx.feed(bytes(damaged[i : i + step])))
        i += step
    print("  实收测次号序列: %r（1 号件被丢弃，2、3 号件准时交付）" % [x[0] for x in got])
    assert [x[0] for x in got] == [2, 3]
    assert got[0][1] == p2 and got[1][1] == p3

    print("\n== 3. 件间插一个字节：两件均准时交付 ==")
    p11, p12 = rng.randbytes(512), rng.randbytes(512)
    f1, f2 = pack(11, p11), pack(12, p12)
    rx = Receiver()
    out = rx.feed(f1 + b"\x1a")   # 第一件完整，随后在线路上混入一个杂字节
    out += rx.feed(f2)            # 第二件完整到达
    print("  实收测次号序列: %r（杂字节被跳过，两件均准时）" % [x[0] for x in out])
    assert [x[0] for x in out] == [11, 12]
    assert out[0][1] == p11 and out[1][1] == p12

    print("\n== 4. 帧内插一个字节：受损件只丢弃、不重号，邻件仍准时 ==")
    p21, p22 = rng.randbytes(512), rng.randbytes(512)
    g1, g2 = pack(21, p21), pack(22, p22)
    corrupted = g1[:100] + b"H" + g1[100:]   # 21 号件内部插入一个字节
    rx = Receiver()
    out = rx.feed(corrupted)
    out += rx.feed(g2)
    print("  实收测次号序列: %r（21 号件验真失败被丢弃，22 号件准时）"
          % [x[0] for x in out])
    assert [x[0] for x in out] == [22]
    assert out[0][1] == p22

    print("\n== 5. 非法参数受控拒绝（ValueError）==")
    for label, fn in (
        ("id=0", lambda: pack(0, b"\x00" * 512)),
        ("id 超 u32", lambda: pack(2**32, b"\x00" * 512)),
        ("samples 511 字节", lambda: pack(1, b"\x00" * 511)),
        ("samples 129 组", lambda: pack(1, b"\x00" * (129 * 512))),
        ("feed 超 4 KiB", lambda: Receiver().feed(b"\x00" * 4097)),
    ):
        try:
            fn()
        except ValueError as exc:
            print("  %-16s -> ValueError: %s" % (label, exc))
        else:
            raise AssertionError("%s 未被拒绝" % label)

    print("\n== 6. finish() 丢弃流末截件 ==")
    frame = pack(77, rng.randbytes(512))
    rx = Receiver()
    rx.feed(frame[:40])
    rx.finish()
    tail = rx.feed(frame[40:])
    print("  截件后补喂剩余字节，实收: %r（应为空）" % (tail,))
    assert tail == []

    print("\nDEMO OK")


if __name__ == "__main__":
    main()
