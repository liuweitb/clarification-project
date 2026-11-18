# clarification-project

ROB 340 clarification study. The researcher GUI for logging sessions is documented
in [STUDY_GUI.md](STUDY_GUI.md). This page covers setting up two LeRobot SO-101
arms for leader → follower teleoperation (LeRobot 0.7.0).

## SO-101 leader/follower teleoperation

### 1. Install

The base `lerobot` install does not include the Feetech motor driver. Add it once:

```bash
uv add "lerobot[core_scripts,feetech]>=0.7.0"
```

On Linux, allow your user to access USB serial ports, then log out and back in:

```bash
sudo usermod -aG dialout $USER
```

### 2. Find each arm's port

Connect both arms by USB and power them on. Run the following once per arm. When
prompted, unplug that arm's USB cable and press Enter:

```bash
uv run lerobot-find-port
```

Ports usually look like `/dev/ttyACM0` and `/dev/ttyACM1`. They can swap after
replugging or rebooting, so check them again at the start of each session. In the
commands below, replace `<FOLLOWER_PORT>` and `<LEADER_PORT>` with your ports.

### 3. Set motor IDs (once per new arm)

**Skip this step if the arm is pre-assembled** (most kits already have IDs 1–6).
Running it with the whole chain connected renames the first motor it finds and
creates a duplicate ID ("Parsing error"). Only for new motors: when prompted,
connect **exactly one** motor to the board, press Enter, then move on to the next:

```bash
uv run lerobot-setup-motors --robot.type=so101_follower --robot.port=<FOLLOWER_PORT>
uv run lerobot-setup-motors --teleop.type=so101_leader  --teleop.port=<LEADER_PORT>
```

### 4. Calibrate (once per arm)

Follow the prompts: put the arm in the middle of its range, press Enter, then
move each joint through its full range.

```bash
uv run lerobot-calibrate --robot.type=so101_follower --robot.port=<FOLLOWER_PORT> --robot.id=follower
uv run lerobot-calibrate --teleop.type=so101_leader  --teleop.port=<LEADER_PORT>  --teleop.id=leader
```

Calibrations are saved under `~/.cache/huggingface/lerobot/calibration/`, keyed
by `id`. Always use the same `id` for the same physical arm.

### 5. Teleoperate

Before starting, move the follower close to the leader's pose. The follower
moves to match the leader as soon as the command starts.

```bash
uv run lerobot-teleoperate \
    --robot.type=so101_follower --robot.port=<FOLLOWER_PORT> --robot.id=follower \
    --teleop.type=so101_leader  --teleop.port=<LEADER_PORT>  --teleop.id=leader
```

Move the leader by hand; the follower mirrors it. Press **Ctrl+C** to stop.
When it stops, the follower's torque is turned off and the arm goes limp, so
support it or rest it in a safe pose first.

Optional flags:

- `--robot.max_relative_target=10` limits how far each joint can move per step,
  which is safer for participant sessions.
- `--display_data=true` shows live joint values in Rerun.
- `--robot.cameras="{ front: {type: opencv, index_or_path: 0, width: 640, height: 480, fps: 30}}"`
  adds a camera feed. Find camera indexes with `uv run lerobot-find-cameras opencv`.

### Safety

- Keep participants outside the follower's reach. Ctrl+C in the terminal is the
  software stop; also keep the follower's power supply within reach.
- If the follower jerks at startup or moves the wrong way, stop and recalibrate
  it. Check that the `id` values match those used during calibration.

### Troubleshooting

| Problem | Fix |
| --- | --- |
| `Permission denied: '/dev/ttyACM0'` | Join the `dialout` group (step 1) and log in again. |
| `No module named 'scservo_sdk'` | Install the `feetech` extra (step 1). |
| `Missing motor IDs` / `Incorrect status packet` | Check the power and the daisy-chain cables, and confirm the ports (step 2). |
| `Parsing error` during `lerobot-setup-motors` | More than one motor was connected, so two motors may now share an ID. Connect only the affected motor and set it up again. |
| Arms are swapped | The ports changed; run `lerobot-find-port` again. |
| Port `8765` already in use | Foxglove display mode (`--display_mode=foxglove`) and the study GUI both use 8765 by default; run the GUI with `--port 8766`. |
