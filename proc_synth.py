#!/usr/bin/env python3
"""proc-synth — Linux PipeWire ambient synth mapped to live hardware telemetry.

Mapping:
  CPU      -> Drone pitch & harmonic depth
  RAM      -> Tape warmth, low-pass cutoff & slow wow
  Disk I/O -> Vinyl / mechanical crackle bursts
  Network  -> Tape hiss / air level
  GPU      -> Upper harmonic shimmer & temperature detune

Pure Python stdlib + pw-cat.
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
    return vals[3] + vals[4], sum(vals)


def read_ram():
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":", 1)
        info[k] = int(v.strip().split()[0])
    total = max(1, info.get("MemTotal", 1))
    avail = info.get("MemAvailable", total)
    return max(0.0, min(1.0, 1.0 - avail / total))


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
        name = iface.strip()
        if name == "lo" or name.startswith(("docker", "veth", "br-", "virbr")):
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
        self.ram = read_ram()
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

        raw_ram = read_ram()

        disk = read_disk_sectors()
        d_disk = max(0, disk - self.disk_prev) / dt
        self.disk_prev = disk
        raw_io = min(1.0, math.log1p(d_disk / 64.0) / 9.0)

        net = read_net_bytes()
        d_net = max(0, net - self.net_prev) / dt
        self.net_prev = net
        raw_net = min(1.0, math.log1p(d_net / 4096.0) / 10.2)

        if now - self.last_gpu >= 1.0:
            self.gpu, self.gpu_temp = read_gpu()
            self.last_gpu = now

        self.cpu = 0.7 * self.cpu + 0.3 * raw_cpu
        self.ram = 0.85 * self.ram + 0.15 * raw_ram
        self.io = 0.6 * self.io + 0.4 * raw_io
        self.net = 0.65 * self.net + 0.35 * raw_net


class Synth:
    def __init__(self, gain=0.18, drone=1.0, tape=1.0, crackle=1.0):
        self.gain = gain
        self.w_drone = drone
        self.w_tape = tape
        self.w_crackle = crackle
        self.p_cpu = 0.0
        self.p_gpu = 0.0
        self.p_wow = 0.0
        self.lp_tape = 0.0

    def render_chunk(self, m):
        buf = array.array("h")
        # CPU -> drone pitch & harmonic body
        base_f = 55.0 + m.cpu * 35.0
        drone_lvl = (0.18 + m.cpu * 0.32) * self.w_drone
        # GPU -> upper 5th shimmer + thermal detune
        detune = 1.498 + max(0.0, m.gpu_temp - 40.0) * 0.0003
        gpu_lvl = (0.04 + m.gpu * 0.28) * self.w_drone
        # RAM -> tape low-pass warmth + slow pitch wow
        alpha = max(0.04, 0.32 - m.ram * 0.24)
        wow_depth = 0.001 + m.ram * 0.004
        # Network -> tape hiss / air
        hiss_lvl = (0.04 + m.net * 0.32) * self.w_tape
        # Disk I/O -> crackle burst density
        crackle_p = (0.00015 + m.io * 0.008) * self.w_crackle

        inc_wow = 2.0 * math.pi * (0.35 + m.ram * 0.4) / RATE
        for _ in range(CHUNK_SAMPLES):
            self.p_wow += inc_wow
            wow = 1.0 + math.sin(self.p_wow) * wow_depth
            self.p_cpu += 2.0 * math.pi * (base_f * wow) / RATE
            self.p_gpu += 2.0 * math.pi * (base_f * detune * wow) / RATE

            drone = math.sin(self.p_cpu) * drone_lvl + math.sin(self.p_gpu) * gpu_lvl
            white = random.uniform(-1.0, 1.0)
            self.lp_tape += alpha * (white - self.lp_tape)
            tape = self.lp_tape * hiss_lvl
            pop = random.uniform(-0.85, 0.85) if random.random() < crackle_p else 0.0
            sample = max(-0.98, min(0.98, (drone + tape + pop) * self.gain))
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
    ap.add_argument("--gain", type=float, default=0.18, help="Master gain 0.0-1.0")
    ap.add_argument("--drone", type=float, default=1.0, help="CPU/GPU drone mix weight")
    ap.add_argument("--tape", type=float, default=1.0, help="RAM/Network tape hiss mix weight")
    ap.add_argument("--crackle", type=float, default=1.0, help="Disk I/O crackle mix weight")
    ap.add_argument("--status", action="store_true", help="Print live telemetry to stderr")
    ap.add_argument("--duration", type=float, default=0.0, help="Stop after N seconds (0 = forever)")
    ap.add_argument("--wav", help="Write WAV file instead of streaming to PipeWire")
    args = ap.parse_args()

    metrics = Metrics()
    synth = Synth(
        gain=max(0.0, min(1.0, args.gain)),
        drone=max(0.0, args.drone),
        tape=max(0.0, args.tape),
        crackle=max(0.0, args.crackle),
    )
    wf, proc = open_sink(args.wav)
    start = time.monotonic()
    chunks = 0
    try:
        while True:
            if chunks % 3 == 0:
                metrics.sample()
            if args.status and chunks % 10 == 0:
                sys.stderr.write(
                    f"\rCPU(drone)={metrics.cpu:4.0%}  RAM(warmth)={metrics.ram:4.0%}  "
                    f"IO(crackle)={metrics.io:4.0%}  NET(hiss)={metrics.net:4.0%}  "
                    f"GPU={metrics.gpu:4.0%} {metrics.gpu_temp:2.0f}C   "
                )
                sys.stderr.flush()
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
        if args.status:
            sys.stderr.write("\n")
        if wf:
            wf.close()
        if proc:
            proc.stdin.close()
            proc.wait(timeout=2)


if __name__ == "__main__":
    main()
