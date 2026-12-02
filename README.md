# proc-synth

Linux PipeWire ambient synth daemon driven by live system load. Pure Python stdlib + `pw-cat`.

Reads `/proc/stat`, `/proc/diskstats`, `/proc/net/dev`, and optional `nvidia-smi` GPU load/temperature to modulate a subtle drone, tape hiss, and vinyl crackle in real time.

## Usage

```bash
python3 proc_synth.py --mode tape --gain 0.16
python3 proc_synth.py --mode drone --gain 0.2
python3 proc_synth.py --mode crackle --gain 0.15
python3 proc_synth.py --duration 5 --wav test.wav
```

## systemd user service

```bash
install -Dm755 proc_synth.py ~/.local/bin/proc_synth.py
install -Dm644 proc-synth.service ~/.config/systemd/user/proc-synth.service
systemctl --user enable --now proc-synth.service
```
