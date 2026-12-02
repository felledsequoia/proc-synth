# proc-synth

Linux PipeWire ambient synth daemon mapped to live hardware telemetry. Pure Python stdlib + `pw-cat`.

## Telemetry mapping

- **CPU** (`/proc/stat`) -> drone pitch and body
- **RAM** (`/proc/meminfo`) -> tape low-pass warmth and slow wow
- **Disk I/O** (`/proc/diskstats`) -> vinyl / mechanical crackle bursts
- **Network** (`/proc/net/dev`) -> tape hiss / air level
- **GPU** (`nvidia-smi`, optional) -> upper 5th harmonic shimmer and thermal detune

## Usage

```bash
python3 proc_synth.py --status --gain 0.18
python3 proc_synth.py --drone 1.0 --tape 0.8 --crackle 1.2
python3 proc_synth.py --duration 5 --wav test.wav
```

## systemd user service

```bash
install -Dm755 proc_synth.py ~/.local/bin/proc_synth.py
install -Dm644 proc-synth.service ~/.config/systemd/user/proc-synth.service
systemctl --user enable --now proc-synth.service
```
