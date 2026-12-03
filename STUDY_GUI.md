# Local study logger

A researcher-facing browser GUI for ROB 340's clarification study. The server
uses only the Python standard library. It **does not** import LeRobot, move the
arm, record audio/video, transcribe speech, or call any cloud service.

## Run

From the `clarification-project` root:

```bash
uv run --no-project python main.py
```

Open the printed `http://127.0.0.1:8765` URL if the browser does not open
automatically. Keep the terminal running; press Ctrl+C to stop.

Optional:

```bash
uv run --no-project python main.py --port 8766 --no-browser --data-dir ./study_data
```

Do not use a cloud-synced folder for data. The default `study_data/` directory is
Git-ignored. For a custom directory, ensure it is outside version control and
not backed up to a cloud service. Do not expose or forward this local server's
port: it has no user authentication and is intended for one trusted computer.

## Workflow

1. Create a session using an anonymous code (e.g. `P001`), never a name or email.
   Written consent forms must be kept separately.
2. Confirm written consent, set permissions, study start time, and entry mode;
   click **Save session details**. Audio/video permission checkboxes only document
   permission; the app never records media. Participants may decline recordings.
3. The default order is no clarification first, pointing and verbal in a
   randomized middle order, combined last. Use the **← / →** controls to manually
   change the order if necessary, and confirm the change. Every change is saved
   immediately, retained on reopening, and recorded in JSON
   `condition_order_history` with timestamp, previous order, and new order.
   Existing events keep their condition labels. Document any departure from the
   approved protocol in notes; changing the order here does not amend the protocol.
4. Add participant instructions, clarification events, replies/corrections,
   selection attempts, outcomes, and objective observations. Repeat failed
   attempts within the same condition. Attempt numbers are optional and manually
   entered; use the same number to link related events.
5. **After-study transcription is the default.** Enter the actual event date and
   time from the recording (required, no default). Use session start + recording
   offset to calculate it. Note estimates or uncertainty in event text.
   Event timestamps are editable; the app separately records the original
   entry time and most recent modification time. Local-time inputs are converted
   to timezone-aware timestamps on save.
6. Every **Save event** writes to local disk. Use **Edit** or **Delete** in the
   timeline to correct records, including timestamps, conditions, and text.
   The timeline sorts by event time. Session details and feedback have separate
   Save buttons. Unsaved forms warn before leaving; drafts are not persisted.
7. After all four trials, fill in the **User study survey** and click
   **Save survey**. It records, per trial (1: green on orange, no clarification;
   2: orange on green, verbal; 3: orange on red, pointing; 4: yellow on purple +
   green on yellow, combined): number of trials, success (yes/no), and the
   clarification count (questions for verbal, points for pointing). It also records
   the open-ended overall-study response and 1–7 ratings per trial for trust,
   satisfaction, effort (1 = easiest), insecurity/stress/frustration, and
   likeability. Blank means skipped and is never scored as zero. **Download survey
   CSV** gives one row per trial.
8. For any other approved questionnaire items, use **Post-study questionnaire**:
   enter one record per question and condition: exact question wording, condition
   (or overall study), rating/free-text type, actual scale/anchors, response status,
   and verbatim answer. **Save questionnaire entry** stores it locally. Use
   Edit/Delete to correct entries; reopen the session to continue later. Skipped and
   missing responses have blank answers, not zero. **Download questionnaire CSV**
   exports one row per entry; JSON includes all entries and their entry/modification
   timestamps. Use **Additional feedback** for anything else. Mark the session
   completed when appropriate.
9. Download **JSON** for the full editable structured record or **CSV** for
   spreadsheet analysis (one row per event; session metadata and feedback repeat).
   Reopen sessions from the sidebar to edit in the GUI. JSON is also readable and
   editable with a text editor **while the server is stopped**; preserve its schema.

### Manage sessions

- Use **↑ / ↓** beside a session in the sidebar to arrange the session list
  manually. The order is stored locally and persists across restarts. Editing a
  session does not move it; new sessions appear at the top.
- Open a session and click **Delete session permanently** to delete its saved JSON
  record (all events, notes, feedback, and condition-order history). A confirmation
  names the participant code and warns about discarding any unsaved changes.
  Cancel leaves everything intact. A stale tab cannot delete a newer revision.
- Deletion is irreversible through the GUI, but is not forensic disk erasure.
  Downloaded JSON/CSV copies, backups, and separately recorded audio/video are
  not removed. Follow the approved data handling policy for those copies.

Exports include saved changes only. CSV preserves Unicode, quotes, commas, and
multiline text. Formula-like spreadsheet cells are prefixed with an apostrophe;
JSON preserves the original text exactly. An empty session exports one metadata
row. JSON contains the assigned order, permissions, notes, feedback, and events.
CSV is an analysis export, not an import/round-trip format.

## Optional prompts

Participant introduction:

> Choose one of the objects in front of the robot. Tell the robot what you would
> like it to do using your own words. You may verbally respond to the robot.

Examples, using only objects actually present:

- “Pick up the red block.”
- “Pick up the red block and place it on top of the blue block.”

These are examples rather than mandatory participant instructions. Preserve
open-vocabulary interaction. Do not suggest how participants should feel or
how much they should trust the robot.

Researcher reminders for each condition appear in the GUI. Record what actually
happened, including protocol deviations; the GUI does not prevent entering
out-of-order or unusual events during retrospective annotation.

## Privacy, safety, and limitations

- Robot teleoperation and audio/video recording remain separate. This is not a
  robot emergency stop. Keep participants outside the moving arm's reach.
- Local-only storage is not encryption. Use an encrypted, access-controlled
  computer and restrict access to the study team. Session files are created with
  owner-only permissions on POSIX systems.
- There is no automatic retention purge. Marking a session withdrawn **does not
  remove its data**; use the separate confirmed deletion action when required.
  Follow the approved protocol for exported copies and recordings separately.
- The supplied documents have conflicting retention language (including signed
  consent forms). Confirm the governing approved policy with the advisor. The
  app does not choose a retention deadline or claim research approval.
- Event edits replace the current record; entry/modification times are retained.
  Condition-order overrides have a JSON change history, but this is not a full
  revision audit trail or an ELAN/video annotation system.
- Two tabs editing the same session cannot silently overwrite each other: a
  stale revision fails with a reload instruction. Save or copy unsaved text
  before reloading.

## Checks

```bash
uv run --no-project python -m unittest discover -s tests -v
node --check study_gui/static/app.js
```

The unit tests use temporary synthetic records, never real participant data.

An optional browser smoke test uses installed Google Chrome and an ephemeral
Playwright dependency (no change to project dependencies):

```bash
uv run --no-project --with playwright python tests/browser_smoke.py
```
