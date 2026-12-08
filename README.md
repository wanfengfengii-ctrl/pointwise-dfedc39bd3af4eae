# hipotwire

耐压台线路件（frame）打包与流式接收库。解决串线丢字节、邻件被归错测次的问题：
每个测次自带标识、长度与两级 CRC32 验真，接收端按序交付，单字节插入/删除/替换
只影响落点所在件，未受损件准时、原样交付且绝不重号。

## 接口

```python
from hipotwire import pack, Receiver

frame: bytes = pack(id, samples)
# id      : 正 u32（1 .. 2^32-1），bool 拒绝；非法抛 ValueError
# samples : 1..128 组、每组 512 字节的 bytes-like（小端 i16 原样字节）
# 返回可直接上线路的 bytes，长度 21 + g*512

rx = Receiver()
delivered = rx.feed(chunk)
# chunk   : 不超过 4 KiB 的 bytes-like；超限/类型错误抛 ValueError
# 返回本次调用交付的 [(测次号, 原样 bytes, 峰峰值 int), ...]
# 峰峰值 = 样值极差 max(i16) - min(i16)
rx.finish()   # 丢弃流末不完整截件并复位，可重新使用
```

## 合约要点

- 占线长度：`N` 字节原样 payload 占线 `21 + N <= N + 4*(N/512) + 32`。
- 件可直接首尾拼接，无需分隔符；接收端靠 8 字节 `SYNC` 重同步。
- 完整件一定在其末字节所在的 `feed` 调用中按序交付。
- 坏标识、错长（组数越界）、HCRC/FCS 验真失败均不出件。
- 全班一次单字节插入/删除/替换：未受损件准时交付；受损件只可整件丢弃，
  不得多出或重复记录。件间插一个字节，两件均准时。
- 以 `-32768、32767` 开头、其余为零的组，峰峰值为 `65535`。
- 线路格式见 [FORMAT.md](FORMAT.md)，可独立手工构造件。

## 运行

无第三方依赖，标准库即可（Python 3.8+）：

```bash
python3 -B tests/verify.py   # 合约自检，失败时非零退出
python3 -B tests/demo.py     # 业务演示：实收结果、故障丢弃、受控拒绝
```
