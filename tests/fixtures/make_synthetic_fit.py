"""Generate a tiny SYNTHETIC FIT activity for tests — no personal GPS data.

The real `sample_activity.fit` is a private run (gitignored). CI therefore
skipped the cadence regression test. This script emits a minimal but valid FIT
file (file_id + records + laps + session, NO position data) that exercises the
same `parse_fit_file` path, so the cadence guard runs everywhere.

Run:  python tests/fixtures/make_synthetic_fit.py
Out:  tests/fixtures/synthetic_activity.fit      (committed)
      tests/fixtures/synthetic_other_watch.fit   (committed, #101)

Hand-rolled encoder — no third-party FIT writer needed. Only the message fields
that `parse_fit_file` reads are emitted. Regenerate + verify with the assertions
in tests/test_helpers.py (FIT parsing section).

`synthetic_other_watch.fit` mimics the non-Garmin watch from issue #101:
big-endian definitions, multi-byte base types WITHOUT the endian bit
(0x04/0x06 instead of 0x84/0x86), records with distance and heart rate only
(no speed, altitude or position), zeros where the watch has no value, and a
pause in recording between the two laps. `build_other_watch()` returns the
bytes, so tests can build variants in memory.
"""
import struct
from datetime import datetime, timezone
from pathlib import Path

# ── FIT CRC-16 (standard FIT algorithm) ───────────────────────────────────────
_CRC_TABLE = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
              0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]


def fit_crc(data: bytes) -> int:
    crc = 0
    for byte in data:
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[byte & 0xF]
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[(byte >> 4) & 0xF]
    return crc & 0xFFFF


# ── Base types ────────────────────────────────────────────────────────────────
ENUM, UINT8, UINT16, UINT32 = 0x00, 0x02, 0x84, 0x86
SIZE = {ENUM: 1, UINT8: 1, UINT16: 2, UINT32: 4}
PACK = {ENUM: "B", UINT8: "B", UINT16: "H", UINT32: "I"}
# Base type number = low 5 bits; bit 7 only says "this type has an endianness".
BASE_TYPE_NUM_MASK = 0x1F

# FIT epoch = 1989-12-31 00:00:00 UTC
FIT_EPOCH = 631065600


def to_fit_time(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp()) - FIT_EPOCH


class FitBuilder:
    def __init__(self, big_endian=False, endian_flag=True):
        """big_endian — architecture of every definition; endian_flag=False
        writes multi-byte base types without bit 7, as the #101 watch does."""
        self.data = bytearray()
        self.big_endian = big_endian
        self.endian_flag = endian_flag
        self.order = ">" if big_endian else "<"

    def define(self, local_type, global_msg, fields):
        # fields: list of (field_def_num, base_type)
        rec = bytearray([0x40 | local_type, 0x00, 0x01 if self.big_endian else 0x00])
        rec += struct.pack(self.order + "H", global_msg)
        rec.append(len(fields))
        for fdn, base in fields:
            written = base if self.endian_flag else base & BASE_TYPE_NUM_MASK
            rec += bytes([fdn, SIZE[base], written])
        self.data += rec

    def data_msg(self, local_type, fields, values):
        rec = bytearray([local_type])
        for (fdn, base), val in zip(fields, values):
            rec += struct.pack(self.order + PACK[base], val)
        self.data += rec

    def build(self) -> bytes:
        body = bytes(self.data)
        header = bytearray()
        header.append(14)            # header size
        header.append(0x20)          # protocol 2.0
        header += struct.pack("<H", 2100)        # profile version
        header += struct.pack("<I", len(body))   # data size
        header += b".FIT"
        header += struct.pack("<H", fit_crc(bytes(header[:12])))  # header CRC
        full = bytes(header) + body
        return full + struct.pack("<H", fit_crc(full))            # file CRC


# ── Message field layouts (only what parse_fit_file reads) ────────────────────
F_FILE_ID = [(0, ENUM), (1, UINT16), (4, UINT32)]                 # type, manuf, time_created
F_RECORD  = [(253, UINT32), (3, UINT8), (4, UINT8), (5, UINT32),  # ts, hr, cad, dist
             (6, UINT16), (2, UINT16)]                            # speed, altitude
F_LAP     = [(253, UINT32), (7, UINT32), (9, UINT32), (15, UINT8),  # ts, elapsed, dist, avg_hr
             (16, UINT8), (17, UINT8), (21, UINT16)]                # max_hr, avg_cad, ascent
F_SESSION = [(253, UINT32), (2, UINT32), (7, UINT32), (9, UINT32),  # ts, start, elapsed, dist
             (11, UINT16), (16, UINT8), (17, UINT8), (18, UINT8),   # cal, avg_hr, max_hr, avg_cad
             (22, UINT16), (23, UINT16)]                            # ascent, descent
F_ACTIVITY = [(253, UINT32), (5, UINT32)]                           # ts, local_timestamp


def build_activity(start=datetime(2026, 5, 1, 6, 0, 0), local_offset_sec=None) -> bytes:
    """Garmin-like activity: little-endian, speed and altitude in records.

    start — UTC start. local_offset_sec — adds an `activity` message whose
    local_timestamp is that far from its timestamp (#107, local date); None —
    no such message, as in the committed fixture."""
    t0 = to_fit_time(start)

    fb = FitBuilder()

    # file_id (activity)
    fb.define(0, 0, F_FILE_ID)
    fb.data_msg(0, F_FILE_ID, [4, 255, t0])

    # records: 18 points @ 10s, hr 120→170, speed ~3.3 m/s, altitude 60→75 m
    fb.define(1, 20, F_RECORD)
    n = 18
    for i in range(n):
        ts = t0 + i * 10
        hr = 120 + i * 3
        cad = 86
        dist_m = i * 33                       # ~3.3 m/s
        alt_m = 60 + i                        # rising
        fb.data_msg(1, F_RECORD, [
            ts, hr, cad,
            dist_m * 100,                     # distance scale 100
            int(3.3 * 1000),                  # speed scale 1000
            int((alt_m + 500) * 5),           # altitude scale 5 offset 500
        ])

    # laps: 3 × 1 km @ 5:00 (300s), cadence 86/87/88, hr rising
    fb.define(2, 19, F_LAP)
    for i in range(3):
        ts = t0 + (i + 1) * 300
        fb.data_msg(2, F_LAP, [
            ts,
            300 * 1000,                       # elapsed scale 1000
            1000 * 100,                       # distance scale 100 → 1 km
            145 + i * 5,                      # avg_hr
            160 + i * 5,                      # max_hr
            86 + i,                           # avg_cadence (per-leg)
            8,                                # ascent
        ])

    # session: 3 km, 900s, avg_cadence 88 → _spm = 176 spm (the regression guard)
    fb.define(3, 18, F_SESSION)
    fb.data_msg(3, F_SESSION, [
        t0 + 900, t0,
        900 * 1000,                           # elapsed
        3000 * 100,                           # distance → 3 km
        210,                                  # calories
        150, 170,                             # avg_hr, max_hr
        88,                                   # avg_cadence → ×2 = 176
        24, 22,                               # ascent, descent
    ])
    if local_offset_sec is not None:
        fb.define(4, 34, F_ACTIVITY)
        fb.data_msg(4, F_ACTIVITY, [t0 + 900, t0 + 900 + local_offset_sec])
    return fb.build()


# ── «Другие часы» (#101) ──────────────────────────────────────────────────────
F_OTHER_FILE_ID = [(0, ENUM), (1, UINT16), (2, UINT16), (4, UINT32)]  # type, manuf, product, created
F_OTHER_RECORD  = [(253, UINT32), (3, UINT8), (4, UINT8), (5, UINT32)]  # ts, hr, cad, dist — no speed/alt
F_OTHER_LAP     = [(253, UINT32), (2, UINT32), (7, UINT32), (9, UINT32),  # ts, start, elapsed, dist
                   (15, UINT8)]                                           # avg_hr (written as 0)
F_OTHER_SESSION = [(253, UINT32), (2, UINT32), (7, UINT32), (8, UINT32),  # ts, start, elapsed, timer
                   (9, UINT32), (11, UINT16), (16, UINT8), (17, UINT8),   # dist, cal, avg_hr, max_hr
                   (18, UINT8), (22, UINT16), (23, UINT16)]               # avg_cad (0), ascent, descent

OTHER_SPEED_MPS = 3.0     # ровный бег → темп 1000 / 3,0 = 333 с/км (5:33)
OTHER_LAP_SEC = 180       # два круга по 180 с, точка раз в секунду
OTHER_PAUSE_SEC = 16      # пауза записи между кругами, как в файле из #101
OTHER_PAUSE_DRIFT_M = 2   # дистанция за паузу почти не растёт


def build_other_watch(session_hr=136, session_max_hr=164) -> bytes:
    """Activity as the #101 watch writes it (see the module docstring).

    Lap 1: t = 0…180 s, lap 2: t = 196…376 s, both at 3,0 m/s. The first
    record has heart rate 0, cadence is 0 everywhere, laps have avg HR 0.
    Session: 1082 m, elapsed 376 s, timer 360 s, HR session_hr/session_max_hr.
    """
    t0 = to_fit_time(datetime(2026, 11, 23, 9, 26, 41))
    fb = FitBuilder(big_endian=True, endian_flag=False)

    fb.define(0, 0, F_OTHER_FILE_ID)
    fb.data_msg(0, F_OTHER_FILE_ID, [4, 0, 1, t0])       # manufacturer 0, product 1

    lap2_start = OTHER_LAP_SEC + OTHER_PAUSE_SEC
    lap1_dist = OTHER_SPEED_MPS * OTHER_LAP_SEC
    lap2_base = lap1_dist + OTHER_PAUSE_DRIFT_M
    fb.define(1, 20, F_OTHER_RECORD)
    points = [(t, OTHER_SPEED_MPS * t) for t in range(0, OTHER_LAP_SEC + 1)]
    points += [(t, lap2_base + OTHER_SPEED_MPS * (t - lap2_start))
               for t in range(lap2_start, lap2_start + OTHER_LAP_SEC + 1)]
    for i, (t, dist_m) in enumerate(points):
        hr = 0 if i == 0 else 130 + t // 20
        fb.data_msg(1, F_OTHER_RECORD, [t0 + t, hr, 0, int(round(dist_m * 100))])

    end = lap2_start + OTHER_LAP_SEC
    fb.define(2, 19, F_OTHER_LAP)
    for start_s, end_s in ((0, OTHER_LAP_SEC), (lap2_start, end)):
        fb.data_msg(2, F_OTHER_LAP, [
            t0 + end_s, t0 + start_s,
            (end_s - start_s) * 1000,                        # elapsed, scale 1000
            int(round(OTHER_SPEED_MPS * (end_s - start_s) * 100)),  # distance, scale 100
            0,                                               # avg_hr: watch writes 0
        ])

    total_m = lap2_base + OTHER_SPEED_MPS * OTHER_LAP_SEC
    fb.define(3, 18, F_OTHER_SESSION)
    fb.data_msg(3, F_OTHER_SESSION, [
        t0 + end, t0,
        end * 1000,                                          # elapsed (with the pause)
        2 * OTHER_LAP_SEC * 1000,                            # timer (without it)
        int(round(total_m * 100)),
        80,                                                  # calories
        session_hr, session_max_hr,
        0,                                                   # avg_cadence: watch writes 0
        0, 0,                                                # ascent/descent: no altitude
    ])
    return fb.build()


def build_sunday_run():
    """Воскресная пробежка 15,2 км без шагов тренировки."""
    start = to_fit_time(datetime(2026, 12, 20, 8))
    fb = FitBuilder()
    fb.define(0, 0, F_FILE_ID)
    fb.data_msg(0, F_FILE_ID, [4, 255, start])
    fb.define(2, 19, F_LAP)
    fb.data_msg(2, F_LAP, [start + 4560, 4560000, 1520000, 140, 155, 85, 0])
    fb.define(3, 18, F_SESSION)
    fb.data_msg(3, F_SESSION, [start + 4560, start, 4560000, 1520000, 850, 140, 155, 85, 0, 0])
    return fb.build()


def build_workout(kind="interval", sub_sport=None, intensity=0):
    """Круги: интенсивность, шаг, метры, секунды, средний пульс."""
    count, work = {
        "interval": (4, [(1000, 270, 164), (1000, 280, 170)]),
        "strides": (4, [(90, 20, 158)]),
        "treadmill": (3, [(1450, 480, 165)]),
    }[kind]
    if sub_sport is None:
        sub_sport = 1 if kind == "treadmill" else 0
    short = kind == "strides"
    laps = [(0, 0, 6000, 2160, 130) if short else (2, 0, 3000, 1080, 130)]
    for i in range(count):
        if i:
            laps.append((4, 2, 150 if short else 300, 60 if short else 120, 140))
        laps.extend((intensity, 1, *lap) for lap in work)
    if not short:
        laps.append((3, 3, 1100, 410, 145))
    start = end = to_fit_time(datetime(2026, 12, 1, 8))
    fb = FitBuilder()
    fb.define(0, 0, F_FILE_ID)
    fb.data_msg(0, F_FILE_ID, [4, 255, start])
    fields = F_LAP + [(23, ENUM), (71, UINT16)]
    fb.define(2, 19, fields)
    fb.define(1, 20, F_RECORD)
    dist = 0
    for role, step, metres, sec, hr in laps:
        fb.data_msg(1, F_RECORD, [end, hr, 85, dist * 100, round(metres * 1000 / sec), 2500])
        end += sec
        dist += metres
        fb.data_msg(2, fields, [end, sec * 1000, metres * 100, hr, hr + 5, 85, 0, role, step])
    session = F_SESSION + [(6, ENUM)]
    fb.define(3, 18, session)
    fb.data_msg(3, session, [end, start, (end-start)*1000, dist*100, 500, 150, 175,
                             85, 0, 0, sub_sport])
    return fb.build()


def main():
    here = Path(__file__).resolve().parent
    for name, data in (("synthetic_activity.fit", build_activity()),
                       ("synthetic_other_watch.fit", build_other_watch())):
        out = here / name
        out.write_bytes(data)
        print(f"wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
