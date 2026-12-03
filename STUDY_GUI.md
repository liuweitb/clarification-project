# Local study logger

A browser GUI for running ROB 340's clarification study. The server uses only the
Python standard library. It does not control the robot, record audio/video, or
call any cloud service.

## Run

```bash
uv run --no-project python main.py            # opens http://127.0.0.1:8765
uv run --no-project python main.py --port 8766 --no-browser --data-dir ./study_data
```

Data is stored as one JSON file per session in `study_data/`, which Git ignores.
Do not use a cloud-synced folder, and do not expose the port to other computers.

## Workflow

Every change **saves automatically**. The header shows `Saved <time>`, or the
error if a save failed.

1. **Session.** Create a session using an anonymous code (e.g. `P001`). Check
   *Written consent signed*. The trial and survey sections stay locked until you do.
2. **Sample tasks.** Show the example instructions to the participant before
   Trial 1. These are examples only; participants may use their own words.
3. **Trials.** There is one tab per condition. By default, no clarification comes
   first, combined comes last, and pointing and verbal are randomized in between.
   For each instruction the participant gives, click **+ Add instruction**, then
   type what they said. Record:
   - **Attempts**: the robot's tries for that instruction, counting the final one.
   - **Points / Clarifications**: how many the robot used. This is not
     shown for the no-clarification condition.
   - **Result**: whether the robot ended up with the correct object.

   Once an instruction is marked correct, its tab shows ✓ done. **← Earlier /
   Later →** changes the order. Every change is logged in
   `condition_order_history`.
4. **Post-study survey.** After all four trials, enter the 1–7 ratings for each
   trial, the overall-study response, and any other comments. A blank means the
   question was skipped; it is never scored as zero.

## Exports

- **Instructions CSV**: one row per instruction (trial, condition, instruction
  text, attempts, clarifications, result, notes).
- **Survey CSV**: one row per condition. It holds the number of instructions, total
  attempts, total clarifications, whether the trial succeeded, the ratings, and the
  free-text answers. Blank counts are left out of the totals, not counted as zero.
- **JSON**: the full session record.

CSV cells that start with `= + - @` get a leading apostrophe so spreadsheets
won't run them as formulas. JSON keeps the exact text.

Sessions from the earlier logger still open. Their old `events`, `feedback`,
`questionnaire`, and fixed-trial survey (`legacy_survey`) stay in the JSON file
unchanged.

## Privacy and safety

- This is not a robot emergency stop. Keep participants outside the arm's reach.
- Storing data locally does not encrypt it. Use an encrypted, access-controlled
  computer.
- Marking a session *Withdrawn* does not delete it. Use **Delete this session
  permanently**. That does not remove downloaded exports or recordings.

## Checks

```bash
uv run --no-project python -m unittest discover -s tests -v
node --check study_gui/static/app.js
uv run --no-project --with playwright python tests/browser_smoke.py   # optional, needs Chrome
```
