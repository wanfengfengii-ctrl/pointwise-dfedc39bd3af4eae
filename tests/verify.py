#!/usr/bin/env python3
"""hipotwire 合约自检（无第三方依赖，失败非零退出）。"""

import os
import random
import struct
import sys
import tracemalloc
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hipotwire
from hipotwire import Receiver, pack

PASS = 0
FAIL = 0
FAILED = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILED.append((name, detail))
        print("FAIL: %s %s" % (name, detail))


def expect_value_error(name, fn):
    try:
        fn()
    except ValueError:
        check(name, True)
    except Exception as exc:  # noqa: BLE001
        check(name, False, "抛了 %r 而非 ValueError" % (exc,))
    else:
        check(name, False, "未抛 ValueError")


def ref_p2p(payload):
    vals = struct.unpack("<%dh" % (len(payload) // 2), payload)
    return max(vals) - min(vals)


def feed_in_chunks(rx, blob, rng, max_chunk=4096):
    out = []
    i = 0
    while i < len(blob):
        size = rng.randint(1, max_chunk)
        out.extend(rx.feed(blob[i : i + size]))
        i += size
    return out


def test_pack_validation():
    good = b"\x00" * 512
    for bad_id in (0, -1, 2**32, 2**64, 1.5, "1", None, True, False):
        expect_value_error("非法 id=%r" % (bad_id,), lambda b=bad_id: pack(b, good))
    for bad_samples in (
        b"",
        b"\x00" * 511,
        b"\x00" * 513,
        b"\x00" * (512 * 129),
        b"\x00" * 1024 + b"\x00",
        None,
        7,
    ):
        expect_value_error(
            "非法 samples len=%s" % (None if bad_samples is None else len(bad_samples)
                                      if isinstance(bad_samples, (bytes, bytearray))
                                      else bad_samples),
            lambda s=bad_samples: pack(1, s),
        )


def test_roundtrip_all_sizes():
    rng = random.Random(2024)
    for g in range(1, 129):
        payload = rng.randbytes(g * 512)
        frame_id = rng.randint(1, 2**32 - 1)
        frame = pack(frame_id, payload)
        check("帧长 g=%d" % g, len(frame) == 17 + g * 512 + 4)
        # 原样字节逐字节内嵌
        check("原样内嵌 g=%d" % g, frame[17 : 17 + g * 512] == payload)
        rx = Receiver()
        # 随机 1..4096 分块
        got = feed_in_chunks(rx, frame, rng)
        check("单件交付 g=%d" % g, len(got) == 1)
        if got:
            rid, rpayload, rp2p = got[0]
            check("回读 id g=%d" % g, rid == frame_id)
            check("回读原样 g=%d" % g, rpayload == payload)
            check("峰峰值 g=%d" % g, rp2p == ref_p2p(payload))
        rx.finish()
        check("finish 后无残留 g=%d" % g, len(rx.feed(b"")) == 0)


def test_concat_and_order():
    rng = random.Random(77)
    parts = []
    expect = []
    for frame_id in (1, 2, 3, 2**32 - 1, 999):
        g = rng.randint(1, 128)
        payload = rng.randbytes(g * 512)
        parts.append(pack(frame_id, payload))
        expect.append((frame_id, payload, ref_p2p(payload)))
    blob = b"".join(parts)
    rx = Receiver()
    got = feed_in_chunks(rx, blob, rng)
    check("拼接件全部按序交付", got == expect)


def test_peak_special():
    payload = struct.pack("<hh", -32768, 32767) + b"\x00" * (512 - 4)
    frame = pack(42, payload)
    rx = Receiver()
    got = rx.feed(frame)
    check("特殊组交付一条", len(got) == 1)
    if got:
        check("峰峰值 65535", got[0][2] == 65535, "got=%r" % (got[0][2],))
        check("特殊组原样", got[0][1] == payload)
        check("特殊组号", got[0][0] == 42)
    check("极差数学含义", 32767 - (-32768) == 65535)


def test_overhead_bound():
    # N <= N + 4*(N/512) + 32，N=1..128 组全覆盖
    for g in range(1, 129):
        n = g * 512
        wire = len(pack(1, b"\x00" * n))
        bound = n + 4 * (n // 512) + 32
        check("占线上界 g=%d" % g, wire <= bound, "%d > %d" % (wire, bound))
    check("固定开销 21", len(pack(1, b"\x00" * 512)) - 512 == 21)


def test_delivery_on_last_byte_call():
    rng = random.Random(5)
    payload = rng.randbytes(512)
    frame = pack(7, payload)
    rx = Receiver()
    before = len(frame) - 1
    out = rx.feed(frame[:before])
    check("末字节前不交付", out == [])
    out = rx.feed(frame[before:])
    check("末字节所在调用交付", len(out) == 1 and out[0][0] == 7)

    # 多件拼流，逐字节喂，记录每件最后一个字节所在的调用序号
    blob = b"".join(pack(i, rng.randbytes(512)) for i in (1, 2, 3))
    rx = Receiver()
    deliver_calls = {}
    call_no = 0
    for byte in blob:
        call_no += 1
        for rid, _, _ in rx.feed(bytes((byte,))):
            deliver_calls[rid] = call_no
    sizes = [len(pack(i, b"\x00" * 512)) for i in (1, 2, 3)]
    ends = [sizes[0], sizes[0] + sizes[1], sizes[0] + sizes[1] + sizes[2]]
    check("逐字节交付时序", [deliver_calls.get(i) for i in (1, 2, 3)] == ends)


def test_bad_frames_rejected():
    rng = random.Random(11)
    good_payload = rng.randbytes(1024)
    good_frame = pack(55, good_payload)

    # 1) FCS 被改（验真失败）
    bad = bytearray(good_frame)
    bad[-1] ^= 0xFF
    rx = Receiver()
    check("FCS 篡改不出件", rx.feed(bytes(bad)) == [])

    # 2) HCRC 被改
    bad = bytearray(good_frame)
    bad[13] ^= 0x01
    rx = Receiver()
    check("HCRC 篡改不出件", rx.feed(bytes(bad)) == [])

    # 3) groups 字段错长（保持 HCRC 合法以单独检验长度路径）
    core = b"HIPT\x01\x00W\r" + struct.pack("<IB", 55, 99)
    hdr = core + struct.pack("<I", zlib.crc32(core) & 0xFFFFFFFF)
    fake = hdr + b"\x00" * 1024 + struct.pack("<I", 42)
    rx = Receiver()
    check("错长不出件", rx.feed(fake) == [])

    # 4) 损坏件后跟好件，好件仍在其末字节调用准时交付
    bad = bytearray(good_frame)
    bad[20] ^= 0x80  # payload 单字节替换
    blob = bytes(bad) + good_frame
    rx = Receiver()
    calls = []
    i = 0
    while i < len(blob):
        step = rng.randint(1, 4096)
        got = rx.feed(blob[i : i + step])
        for item in got:
            calls.append((item[0], i + step >= len(blob)))
        i += step
    check("受损件丢弃、邻件交付", [c[0] for c in calls] == [55])
    check("邻件在末字节调用交付", calls and calls[0][1] is True)


def test_single_byte_faults():
    rng = random.Random(31337)
    frames = []
    payloads = {}
    for frame_id in (1, 2, 3):
        g = rng.randint(1, 128)
        payload = rng.randbytes(g * 512)
        payloads[frame_id] = payload
        frames.append(pack(frame_id, payload))
    blob = b"".join(frames)
    length = len(blob)

    def run_fault(kind, pos, injected=None):
        if kind == "sub":
            damaged = blob[:pos] + bytes(((blob[pos] ^ 0xA5),)) + blob[pos + 1 :]
        elif kind == "del":
            damaged = blob[:pos] + blob[pos + 1 :]
        else:
            damaged = blob[:pos] + bytes((injected,)) + blob[pos:]
        rx = Receiver()
        return feed_in_chunks(rx, damaged, random.Random(pos + 17))

    # 替换：抽测若干位置（含头、payload、FCS）
    positions = sorted({0, 1, 7, 8, 12, 13, 16, 17, length // 2, length - 5, length - 1})
    bounds = []
    acc = 0
    for frame in frames:
        acc += len(frame)
        bounds.append(acc)
    for pos in positions:
        damaged_id = next(fid for fid, end in zip((1, 2, 3), bounds) if pos < end)
        survivors = [fid for fid in (1, 2, 3) if fid != damaged_id]
        got = run_fault("sub", pos)
        ids = sorted(item[0] for item in got)
        check("替换@%d 无多余记录" % pos, len(got) == len(set(ids)))
        check("替换@%d 受损件丢弃、未受损件存活" % pos, ids == sorted(survivors),
              "got=%r want=%r" % (ids, sorted(survivors)))
        for rid, rpayload, rp2p in got:
            check("替换@%d 件%r 原样" % (pos, rid), rpayload == payloads[rid])
            check("替换@%d 件%r 峰峰值" % (pos, rid), rp2p == ref_p2p(payloads[rid]))

    # 删除：全位置代价高，抽测（含边界附近）。删除会使落点所在件错位失效，
    # 其余件须原样存活且不重号。
    for pos in sorted({0, 8, 16, 17, 100, length // 3, length // 2, length - 2, length - 1}):
        got = run_fault("del", pos)
        ids = [item[0] for item in got]
        check("删除@%d 不重号" % pos, len(ids) == len(set(ids)))
        check("删除@%d 有序" % pos, ids == sorted(ids))
        check("删除@%d 至少邻件存活" % pos, len(ids) >= 2, "got=%r" % (ids,))
        for rid, rpayload, rp2p in got:
            check("删除@%d 件%r 原样" % (pos, rid), rpayload == payloads[rid])

    # 插入：抽测（帧内）。插入会使落点所在件失效，其余件须存活。
    for pos in sorted({0, 1, 17, length // 2, length - 1}):
        got = run_fault("ins", pos, injected=rng.randrange(256))
        ids = [item[0] for item in got]
        check("插入@%d 无重号" % pos, len(ids) == len(set(ids)))
        check("插入@%d 至少邻件存活" % pos, len(ids) >= 2, "got=%r" % (ids,))
        for rid, rpayload, _ in got:
            check("插入@%d 件%r 原样" % (pos, rid), rpayload == payloads[rid])


def test_insertion_between_frames():
    rng = random.Random(88)
    f1 = pack(1, rng.randbytes(512))
    f2 = pack(2, rng.randbytes(2 * 512))
    # 在两件之间插一个字节（逐字节插入值也测一遍若干取值）
    for byte_val in (0x00, 0xFF, ord("H"), 0x5A):
        blob = f1 + bytes((byte_val,)) + f2
        rx = Receiver()
        got = feed_in_chunks(rx, blob, random.Random(byte_val + 3))
        check("件间插 0x%02x 两件均交付" % byte_val, [x[0] for x in got] == [1, 2])
        check("件间插无重复", len(got) == 2)


def test_feed_validation_and_finish():
    rx = Receiver()
    expect_value_error("feed 超 4 KiB", lambda: rx.feed(b"\x00" * 4097))
    check("4096 字节合法", rx.feed(b"\x00" * 4096) == [])
    expect_value_error("feed 非缓冲", lambda: rx.feed(123))
    check("空 feed 合法", rx.feed(b"") == [])

    # finish 丢弃流末截件
    payload = b"\x11" * 512
    frame = pack(9, payload)
    rx = Receiver()
    rx.feed(frame[:30])
    rx.finish()
    check("finish 后截件被弃", rx.feed(frame[30:]) == [])

    # 垃圾字节流不产出，且缓冲不无限增长
    rx = Receiver()
    junk = random.Random(4).randbytes(8000)
    out = []
    for i in range(0, len(junk), 4096):
        out.extend(rx.feed(junk[i : i + 4096]))
    check("垃圾流不出件", out == [])
    check("垃圾流缓冲有界", len(rx._buf) <= 65557 + 7)
    rx.finish()


def test_memory_budget_256_max_frames():
    rng = random.Random(9173)
    rx = Receiver()
    expected_count = 256
    received = 0

    def build_and_verify():
        nonlocal received
        for idx in range(expected_count):
            payload = rng.randbytes(128 * 512)
            frame_id = rng.randint(1, 2**32 - 1)
            frame = pack(frame_id, payload)
            expect_p2p = ref_p2p(payload)
            # 随机 <=4 KiB 分块送
            i = 0
            got_this = []
            while i < len(frame):
                size = rng.randint(1, 4096)
                got_this.extend(rx.feed(frame[i : i + size]))
                i += size
            check_peak = None  # 占位，循环内不做重操作
            assert len(got_this) == 1, "第 %d 件未单件交付" % idx
            rid, rpayload, rp2p = got_this[0]
            assert rid == frame_id, "第 %d 件测次号不符" % idx
            assert rpayload == payload, "第 %d 件原样不符" % idx
            assert rp2p == expect_p2p, "第 %d 件峰峰值不符" % idx
            received += 1

    tracemalloc.start()
    baseline = tracemalloc.take_snapshot()
    build_and_verify()
    peak = tracemalloc.take_snapshot()
    stats = peak.compare_to(baseline, "lineno")
    delta = sum(stat.size_diff for stat in stats if stat.size_diff > 0)
    tracemalloc.stop()
    check("256 个最大件全部核对", received == expected_count)
    check("tracemalloc 峰值增量 <=2 MiB", delta <= 2 * 1024 * 1024,
          "delta=%d 字节" % delta)


def main():
    test_pack_validation()
    test_roundtrip_all_sizes()
    test_concat_and_order()
    test_peak_special()
    test_overhead_bound()
    test_delivery_on_last_byte_call()
    test_bad_frames_rejected()
    test_single_byte_faults()
    test_insertion_between_frames()
    test_feed_validation_and_finish()
    test_memory_budget_256_max_frames()

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    if FAIL:
        for name, detail in FAILED:
            print("  - %s %s" % (name, detail))
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
