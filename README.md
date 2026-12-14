# clarification-project

ROB 340 clarification study: a local browser GUI for running and logging study
sessions, plus setup notes for SO-101 leader → follower teleoperation (LeRobot 0.7.0).

## Study GUI

The GUI uses only the Python standard library. It does not control the robot,
record audio/video, or call any cloud service.

### Run

```bash
uv run --no-project python main.py        # opens http://127.0.0.1:8765
uv run --no-project python main.py --lan  # participant uses a second device on the same Wi-Fi
```

Other options: `--port 8766`, `--no-browser`, `--data-dir ./study_data`.

Each session is saved as one JSON file in `study_data/` (Git-ignored). Every
change saves automatically; the header shows `Saved <time>` or the error.

![Researcher page](docs/images/researcher.png)

### Running a session

1. **Create a session** with an anonymous code (e.g. `P001`). Each session gets
   a random order of the four conditions, saved with it.
2. **Send the participant the link and PIN** shown in *Participant screen*
   (**Copy full message**). On the same computer, they open
   `http://127.0.0.1:8765/participant`; with `--lan`, use the URL printed at
   startup. The PIN works only while the session is *In progress*.
3. **Consent.** The participant reads and signs the form on their screen, and
   *Consent signed* / *Audio OK* / *Video OK* update on your page. For paper
   consent, tick the boxes yourself. Trials stay locked until consent is recorded.
4. **Drive their screen** with **Participant sees**:
   - *Waiting*: shows the sample tasks (before Trial 1 and between trials).
   - *Trial N — give instructions*: they type instructions and press **Send**.
     Each one appears in your trial table within ~2 s, marked **P**.
   - *Trial N — rating questions*: they answer five 1–7 questions, which fill the
     post-study survey table.
   - *Finished*: thank-you screen.
5. **Log each instruction** in the trial tab: **Attempts** (robot tries,
   including the final one), **Clarifications** (not shown for the
   no-clarification condition), and **Result**. Use **+ Add instruction** for
   spoken instructions. A trial shows ✓ done once an instruction is correct.
6. **Post-study survey.** Check or enter the ratings, plus the overall-study
   response and comments. Blank means skipped, never zero.
7. Set the status to *Completed* and download the exports.

| Participant: giving instructions | Participant: rating a trial |
| --- | --- |
| ![Participant trial screen](docs/images/participant_trial.png) | ![Participant rating screen](docs/images/participant_rating.png) |

Participants see only the current trial, the sample tasks, and their own
instructions and answers. They can edit instructions in the current trial; you
see the original wording too. They never see condition names or other sessions.

### Consent records

The on-screen form is `docs/ROB 340 Consent Form.md`, shown word for word.
Signatures are saved separately in `study_data/consent/`, with no participant
code or session ID; the session file never holds the name. Download them all
with **Signed consent forms (CSV)** in the sidebar. Deleting a session does not
delete its consent record.

### Exports

- **Instructions CSV**: one row per instruction.
- **Survey CSV**: one row per condition, with totals and ratings.
- **JSON**: the full session record.

For data analysis, see [analysis/README.md](analysis/README.md).

### Privacy and safety

- The GUI is not a robot emergency stop. Keep participants outside the arm's reach.
- Data is stored unencrypted; use an encrypted, access-controlled computer, not
  a cloud-synced folder. With `--lan`, use a trusted network.
- *Withdrawn* does not delete data; use **Delete this session permanently**.

### Tests

```bash
uv run --no-project python -m unittest discover -s tests -v
uv run --no-project --with playwright python tests/browser_smoke.py   # optional, needs Chrome
```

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

Connect and power on both arms, then run this once per arm, unplugging that
arm's USB cable when prompted:

```bash
uv run lerobot-find-port
```

Ports (e.g. `/dev/ttyACM0`) can swap after replugging or rebooting, so check
them at the start of each session.

### 3. Set motor IDs (new motors only)

**Skip this if the arm is pre-assembled.** Otherwise, connect **exactly one**
motor at a time when prompted:

```bash
uv run lerobot-setup-motors --robot.type=so101_follower --robot.port=<FOLLOWER_PORT>
uv run lerobot-setup-motors --teleop.type=so101_leader  --teleop.port=<LEADER_PORT>
```

### 4. Calibrate (once per arm)

Put the arm in the middle of its range, press Enter, then move each joint
through its full range:

```bash
uv run lerobot-calibrate --robot.type=so101_follower --robot.port=<FOLLOWER_PORT> --robot.id=follower
uv run lerobot-calibrate --teleop.type=so101_leader  --teleop.port=<LEADER_PORT>  --teleop.id=leader
```

Calibrations are saved under `~/.cache/huggingface/lerobot/calibration/` by
`id`; always use the same `id` for the same arm.

### 5. Teleoperate

Move the follower close to the leader's pose first; it jumps to match as soon
as the command starts.

```bash
uv run lerobot-teleoperate \
    --robot.type=so101_follower --robot.port=<FOLLOWER_PORT> --robot.id=follower \
    --teleop.type=so101_leader  --teleop.port=<LEADER_PORT>  --teleop.id=leader
```

Press **Ctrl+C** to stop. The follower then goes limp, so support it first.

Optional flags:

- `--robot.max_relative_target=10` limits per-step joint motion (safer with participants).
- `--display_data=true` shows live joint values in Rerun.
- `--robot.cameras="{ front: {type: opencv, index_or_path: 0, width: 640, height: 480, fps: 30}}"`
  adds a camera (find indexes with `uv run lerobot-find-cameras opencv`).

Keep the follower's power supply within reach. If it jerks or moves the wrong
way at startup, stop and recalibrate.
