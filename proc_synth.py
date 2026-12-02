#!/usr/bin/env python3
"""proc-synth — Linux PipeWire ambient synth driven by live system load.

Reads /proc/stat, /proc/diskstats, /proc/net/dev, and optional nvidia-smi,
then streams subtle drone, tape hiss, and crackle to PipeWire via pw-cat.
Pure Python stdlib.
"""
import argparse
import array
import math
import random
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

RATE = 44100
CHUNK_SEC = 0.1
CHUNK_SAMPLES = int(RATE * CHUNK_SEC)


def read_cpu():
    line = Path("/proc/stat").read_text().splitlines()[0].split()
    vals = [int(x) for x in line[1:8]]
    idle = vals[3] + vals[4]
    return idle, sum(vals)


def read_disk_sectors():
    total = 0
    for line in Path("/proc/diskstats").read_text().splitlines():
        parts = line.split()
        if len(parts) >= 10:
            total += int(parts[5]) + int(parts[9])
    return total


def read_net_bytes():
    total = 0
    for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        if iface.strip() == "lo":
            continue
        parts = rest.split()
        if len(parts) >= 9:
            total += int(parts[0]) + int(parts[8])
    return total


def read_gpu():
    if not shutil.which("nvidia-smi"):
        return 0.0, 40.0
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
            text=True,
            timeout=0.5,
            stderr=subprocess.DEVNULL,
        )
        rows = [r.split(",") for r in out.strip().splitlines() if "," in r]
        if not rows:
            return 0.0, 40.0
        util = sum(float(r[0]) for r in rows) / len(rows) / 100.0
        temp = sum(float(r[1]) for r in rows) / len(rows)
        return min(1.0, max(0.0, util)), temp
    except Exception:
        return 0.0, 40.0


class Metrics:
    def __init__(self):
        self.cpu_prev = read_cpu()
        self.disk_prev = read_disk_sectors()
        self.net_prev = read_net_bytes()
        self.t_prev = time.monotonic()
        self.cpu = 0.0
        self.io = 0.0
        self.net = 0.0
        self.gpu = 0.0
        self.gpu_temp = 40.0
        self.last_gpu = 0.0

    def sample(self):
        now = time.monotonic()
        dt = max(0.05, now - self.t_prev)
        self.t_prev = now

        idle, total = read_cpu()
        d_total = max(1, total - self.cpu_prev[1])
        d_idle = idle - self.cpu_prev[0]
        self.cpu_prev = (idle, total)
        raw_cpu = max(0.0, min(1.0, 1.0 - d_idle / d_total))

        disk = read_disk_sectors()
        d_disk = max(0, disk - self.disk_prev) / dt
        self.disk_prev = disk
        raw_io = min(1.0, math.log1p(d_disk) / 10.0)

        net = read_net_bytes()
        d_net = max(0, net - self.net_prev) / dt
        self.net_prev = net
        raw_net = min(1.0, math.log1p(d_net) / 14.0)

        if now - self.last_gpu >= 1.0:
            self.gpu, self.gpu_temp = read_gpu()
            self.last_gpu = now

        self.cpu = 0.7 * self.cpu + 0.3 * raw_cpu
        self.io = 0.7 * self.io + 0.3 * raw_io
        self.net = 0.7 * self.net + 0.3 * raw_net


class Synth:
    def __init__(self, mode="tape", gain=0.18):
        self.mode = mode
        self.gain = gain
        self.phase1 = 0.0
        self.phase2 = 0.0
        self.lp = 0.0

    def render_chunk(self, m):
        buf = array.array("h")
        base_f = 55.0 + m.cpu * 28.0 + m.gpu * 22.0
        detune = 1.004 + (m.gpu_temp - 40.0) * 0.0002
        hiss_lvl = (0.08 + m.io * 0.25 + m.net * 0.2) * (1.2 if self.mode == "tape" else 0.4)
        drone_lvl = 0.35 if self.mode in ("tape", "drone") else 0.1
        crackle_p = (0.0004 + (m.io + m.net) * 0.004) * (2.5 if self.mode == "crackle" else 1.0)
        inc1 = 2.0 * math.pi * base_f / RATE
        inc2 = 2.0 * math.pi * (base_f * detune * 1.5) / RATE
        alpha = 0.18 + m.cpu * 0.25

        for _ in range(CHUNK_SAMPLES):
            self.phase1 += inc1
            self.phase2 += inc2
            drone = (math.sin(self.phase1) + 0.45 * math.sin(self.phase2)) * drone_lvl
            white = random.uniform(-1.0, 1.0)
            self.lp += alpha * (white - self.lp)
            hiss = self.lp * hiss_lvl
            pop = random.uniform(-0.8, 0.8) if random.random() < crackle_p else 0.0
            sample = max(-0.98, min(0.98, (drone + hiss + pop) * self.gain))
            buf.append(int(sample * 32767))
        return buf.tobytes()


def open_sink(wav_path):
    if wav_path:
        wf = wave.open(wav_path, "wb")
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(RATE)
        return wf, None
    cmd = ["pw-cat", "--playback", "--raw", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    return None, proc


def main():
    ap = argparse.ArgumentParser(description="PipeWire system-load ambient synth.")
    ap.add_argument("--mode", choices=["tape", "drone", "crackle"], default="tape")
    ap.add_argument("--gain", type=float, default=0.18, help="Output level 0.0-1.0")
    ap.add_argument("--duration", type=float, default=0.0, help="Stop after N seconds (0 = forever)")
    ap.add_argument("--wav", help="Write WAV file instead of streaming to PipeWire")
    args = ap.parse_args()

    metrics = Metrics()
    synth = Synth(mode=args.mode, gain=max(0.0, min(1.0, args.gain)))
    wf, proc = open_sink(args.wav)
    start = time.monotonic()
    chunks = 0
    try:
        while True:
            if chunks % 3 == 0:
                metrics.sample()
            raw = synth.render_chunk(metrics)
            if wf:
                wf.writeframes(raw)
            else:
                proc.stdin.write(raw)
                proc.stdin.flush()
            chunks += 1
            if args.duration > 0 and (chunks * CHUNK_SEC) >= args.duration:
                break
            if wf:
                continue
            elapsed = time.monotonic() - start
            ahead = chunks * CHUNK_SEC - elapsed
            if ahead > 0.02:
                time.sleep(ahead - 0.01)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        if wf:
            wf.close()
        if proc:
            proc.stdin.close()
            proc.wait(timeout=2)


if __name__ == "__main__":
    main()
