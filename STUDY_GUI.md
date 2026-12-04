# Local study logger

A browser GUI for running ROB 340's clarification study. The server uses only the
Python standard library. It does not control the robot, record audio/video, or
call any cloud service.

## Run

```bash
uv run --no-project python main.py            # opens http://127.0.0.1:8765
uv run --no-project python main.py --port 8766 --no-browser --data-dir ./study_data
uv run --no-project python main.py --lan      # participant uses a second device (see below)
```

Data is stored as one JSON file per session in `study_data/`, which Git ignores.
Do not use a cloud-synced folder, and do not expose the port to other computers.

## Workflow

Every change **saves automatically**. The header shows `Saved <time>`, or the
error if a save failed.

1. **Session.** Create a session using an anonymous code (e.g. `P001`). The trial
   and survey sections stay locked until consent is recorded, in one of two ways:
   - **On the participant's screen** (default): after entering the PIN, the
     participant reads the consent form, ticks the recording opt-outs, answers the
     follow-up question, and types their name to sign. *Consent signed*, *Audio OK*,
     and *Video OK* then update automatically on your page.
   - **On paper:** tick *Consent signed* (and the audio/video boxes) yourself. The
     participant then skips the on-screen form.
2. **Participant screen.** Open the participant page (link shown in this section)
   and give the participant the session's 6-digit **PIN**. Use **Participant sees**
   to control their screen:
   - *Waiting*: shows the sample tasks. Use this before Trial 1 and between trials.
   - *Trial N — give instructions*: they type an instruction and press Enter or
     **Send**.
   - *Trial N — rating questions*: after the trial, they answer the five 1–7
     questions for that trial and press **Submit answers**. Their answers fill in
     the post-study survey table, labelled "✓ answered by participant". Skipped
     questions stay blank. They can press **Change my answers** while that screen
     is showing, and you can still correct any rating yourself.
   - *Finished*: shows a thank-you screen.

   Instructions they send appear in your trial table within about 2 seconds,
   marked **P**. You fill in attempts, clarifications, and the result.
3. **Trials.** There is one tab per condition. The tab the participant is
   currently on shows ● participant. Each new session gets its own random
   order of all four conditions, drawn when the session is created and saved
   with it. Reopening a session never reshuffles it.
   Each instruction is either sent from the participant page or added by you
   with **+ Add instruction** (e.g. for a spoken instruction). Record:
   - **Attempts**: the robot's tries for that instruction, counting the final one.
   - **Points / Clarifications**: how many the robot used. This is not
     shown for the no-clarification condition.
   - **Result**: whether the robot ended up with the correct object.

   Once an instruction is marked correct, its tab shows ✓ done. **← Earlier /
   Later →** changes the order. Every change is logged in
   `condition_order_history`.
4. **Post-study survey.** Holds the 1–7 ratings for each trial, whether the
   participant answered them on their screen or you entered them, plus the
   overall-study response and any other comments. Each question also has a
   Notes box for your own observations; participants never see it. A blank means the
   question was skipped; it is never scored as zero.

## Participant page

The participant can only see the current trial number, the sample tasks, and
the instructions they have sent. They can **edit** instructions they sent
in the current trial (not earlier trials). The first wording is kept: you see
"Edited by participant · originally: …" under the instruction, and exports
include `original_instruction` and `edited_at`. If you and the participant
change the same instruction at the same moment, the participant's wording wins.
They see the rating questions only for the trial you choose, and only their own
answers. They cannot see condition names, delete instructions, or open other
sessions. Their PIN
works only while the session status is *In progress*. After 10 wrong PINs in a
minute, logins are paused for a minute.

- **Same computer** (second window or external monitor): open
  `http://127.0.0.1:8765/participant`. No extra setup is needed.
- **Second device** (e.g. a tablet on the same Wi-Fi): start with `--lan` and
  open the `http://<this computer's IP>:8765/participant` URL printed at
  startup. In this mode, other devices can reach only the participant page; the
  researcher workspace and data still work only on this computer. Traffic is
  plain HTTP on the local network, so use a trusted network (not public Wi-Fi).
  Your firewall may ask to allow incoming connections.

## Consent records

The on-screen form is `docs/ROB 340 Consent Form.md`, shown word for word. As the
form promises, signed consent is kept **separate** from study data:

- Each signature is saved to its own file in `study_data/consent/`. It holds the
  typed name, date, recording choices, follow-up answer, and a fingerprint
  (SHA-256) of the exact form text that was signed. It does **not** contain the
  participant code, session ID, or time of day.
- The session file only records that consent was given, the date, and the
  audio/video permissions. It never contains the name.
- **Signed consent forms (CSV)** in the sidebar downloads all records.
- Deleting a session does not delete its consent record, and there is no link
  between them. If a participant withdraws, find their consent record by name.

If you edit the form file, new signatures record the new fingerprint, so you can
always tell which version each person signed.

## Exports

- **Instructions CSV**: one row per instruction (trial, condition, instruction
  text, attempts, clarifications, result, notes, who entered it, and the original
  wording if the participant edited it).
- **Survey CSV**: one row per condition. It holds the number of instructions, total
  attempts, total clarifications, whether the trial succeeded, the ratings, your
  note for each question (`<question>_note`, repeated on every row), and the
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
