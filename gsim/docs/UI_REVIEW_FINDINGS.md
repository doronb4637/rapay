# GSim UI review: findings and status

Status on 2026-12-19, branch `dev`. The review found 23 problems:

| Status | Count | Where in this file |
| --- | --- | --- |
| Open | 7 | Findings 1, 7, 9 to 12 and 14 |
| Partly done | 1 | Finding 15 |
| Done | 14 | "Already done" |
| Rejected by the user | 1 | "Already done" |

**To continue in a new session**, give Claude this file and say which numbers to fix, for example: "Read `gsim/docs/UI_REVIEW_FINDINGS.md` and fix findings 9 and 10."

Findings 2, 3, 4, 5, 6, 8 and 13 are fixed. The user chose to skip 1 and 7 in that round, so ask before doing them.

## Summary of what is left

"Small" means a local fix in one or two places.

| # | Severity | Problem | Size |
| --- | --- | --- | --- |
| 1 | High | Typing hex into a number field gives a wrong number | Medium |
| 7 | High | Messages in the console can't be opened from the keyboard | Medium |
| 9 | High | Keyboard focus stays behind open dialogs | Large |
| 10 | Medium | Send is greyed out with no reason shown | Small |
| 11 | Medium | Field type and allowed range are hard to find | Medium |
| 12 | Medium | Loading looks like a fault | Medium |
| 14 | Low | The panel says "Inspector" while Compose loads | Small |
| 15 | High, partly done | Compose is squeezed away in a narrow browser window | Large |

## Test setup

Use these real files, not invented ones.

**Tiful link (TCP)**, file `core/IRS/Structures/Tiful/tiful_to_dtu.py`:

1. Create a TCP **server** connection named `DTU`, unitCode `2`. Add a connected unit named `Tiful`, unitCode `1`, on any free port, with the file above.
2. Create a TCP **client** connection named `Tiful`, unitCode `1`. Add a connected unit named `DTU`, unitCode `2`, with the same port and file.

**DDS**: a DDS connection with `core/DDS/Interfaces/Radar_PSM.py` and unit `Radar`.

## Open findings

All paths are under `gsim/web/src/`. Line numbers are from before findings 2 to 8 were fixed, so some have moved by a few lines.

### 1. Typing hex into a number field gives a wrong number

- **Severity:** High
- **Where:** `components/FieldRenderer.jsx:206` (`NumberInput`)
- **Problem:** Typing `0x1F` leaves `01` in the field. No error appears, so a wrong value can be sent.
- **Why it matters:** GSim shows its own codes in hex, so typing hex is natural.
- **Try it:** `Tiful` connection, message **GeneralFlag**, type `0x1F` into `value`.
- **Fix:** Use a text input for integers that accepts decimal and hex. `maskCode` and `parseCode` in `components/ConnectionModal.jsx:99` and `:115` already do this for unit codes, so move them to a shared file. Add support for a minus sign. Floats keep the number input.
- **Confirmed:** in the running app on 2026-12-19.

### 7. Messages in the console can't be opened from the keyboard

- **Severity:** High
- **Where:** `components/Console.jsx:422`
- **Problem:** Each row in Sent and Received is a plain list item with a click handler, so Tab skips it.
- **Why it matters:** Inspect can only be opened with a mouse.
- **Fix:** Put a real `<button>` inside the row, the way `components/Sidebar.jsx` does. Keep the row's hide button separate, not nested inside it.
- **Confirmed:** in the running app during the review. The code is unchanged since.

### 9. Keyboard focus stays behind open dialogs

- **Severity:** High
- **Where:** `components/ConnectionModal.jsx:524`, `BehaviourModal.jsx:239`, `FilterModal.jsx:196`, `FilePickerModal.jsx:112`, `UnitModal.jsx:72`, `DdsTopicsModal.jsx:37`
- **Problem:** These six windows aren't marked as dialogs. In New Connection, focus stays on the page behind, so Tab moves through hidden controls.
- **Fix:** Use the browser's `<dialog>` element with `showModal()`, which handles focus and Escape. Check that dialogs opened from other dialogs still work, such as the file picker inside New Connection.
- **Confirmed:** New Connection in the running app. The other five by reading the code.

### 10. Send is greyed out with no reason shown

- **Severity:** Medium
- **Where:** `components/Inspector.jsx:321` and `components/ui.jsx:110`
- **Problem:** Send has a "not connected" tooltip, but it can never appear, because disabled buttons ignore the mouse.
- **Try it:** Stop the `DTU` connection and hover over Send in `Tiful`.
- **Fix:** Show the reason as text beside Send, such as "DTU is not connected", and remove the tooltip.
- **Confirmed:** in the running app during the review. The code is unchanged since.

### 11. Field type and allowed range are hard to find

- **Severity:** Medium
- **Where:** `components/ui.jsx:376` (`FieldRow`) and the status line at the bottom of `components/ByteRuler.jsx`
- **Problem:** The type shows only when you hover the label or look at the byte view. The allowed range shows only after you type a wrong value.
- **Why it matters:** You have to guess the limits while filling in a message.
- **Fix:** Add the range to the byte view's status line, such as `distance · UInt16 · 0 to 65535`, and keep that line visible when the bytes are hidden. DDS messages have no byte view, so decide whether they get the line too.
- **Confirmed:** by reading the code.

### 12. Loading looks like a fault

- **Severity:** Medium
- **Where:** `components/Inspector.jsx`, `LogDetails` (the request and its ignored error are near `:385`, the raw JSON at `:455`), and `components/MessagesTable.jsx:111`
- **Problem:** Inspect briefly shows raw JSON while loading. If loading fails, it stays on the JSON with no explanation. The Messages list can say "No messages registered" while it is still loading.
- **Fix:** Show the loading state Compose already uses. If loading fails, show an error and keep the raw JSON below it, since it is still useful.
- **Confirmed:** the JSON flash in the running app during the review. The Messages text by reading the code.

### 14. The panel says "Inspector" while Compose loads

- **Severity:** Low
- **Where:** `components/Inspector.jsx:259`
- **Problem:** The title says "Inspector" while a Compose form loads or fails, then changes to the message name.
- **Fix:** Say "Compose" there.
- **Confirmed:** by reading the code.

### 15. Compose is squeezed away in a narrow browser window (partly done)

- **Severity:** High
- **Where:** `App.jsx:570` and `App.jsx:704` (fixed side panel widths)
- **Done:** The desktop window now has a minimum size of 1100 x 700 (`gsim/__main__.py:256`). **This hasn't been tried in the real desktop window yet.**
- **Done:** Sent and Received get shorter as the window narrows, to leave Compose 560px, but never below their manual minimum of 300px. They return to the chosen width when the window widens. A width dragged in a narrow window holds until the next window resize. The left panel keeps its width.
- **Still open:** Below about 1100px both limits are reached. With the default left panel, Compose is 236px wide in an 800px window and 156px in a 720px window (it was 24px).
- **Fix:** Below about 900px, show one panel at a time with tabs. Skip this if nobody uses GSim in a small browser window.

```text
BEFORE (720px)                       AFTER (below about 900px)
+----------+-+--------------------+  +---------------------------------+
|Connection|C| Sent               |  | [Messages] [Compose] [Console]  |
|Messages  | +--------------------+  +---------------------------------+
|          | | Received           |  | The chosen panel, full width    |
+----------+-+--------------------+  +---------------------------------+
            156px for Compose
```

**Trade-off:** Compose becomes usable, but you no longer see the console beside it.

## Already done

These are in the code. Codes such as L1 are the names used while working on them.

| Change | What it does now |
| --- | --- |
| L1: array items fold | Click an item's header to fold or open it. The header shows only the arrow and number. The user rejected a summary of the first fields there. |
| L2: more fields per row | Fields fill the row for as long as they fit, not just two across. |
| L3: message name stays visible | The header shows the name, destination, codes and length. For DDS, Compose shows only the topic name. |
| L5: byte view and form follow each other | Hovering or selecting a field scrolls to its bytes. Clicking a byte scrolls to its field and unfolds it. |
| L6: Clear button | Sent and Received each have a trash button. It clears at once, like the right-click option. |
| C1: waiting dot | Waiting is a hollow amber ring. Running is a solid green dot. |
| C2: matching messages | Hovering a message highlights its possible matches in the other pane. Other rows no longer fade. |
| C3: input borders | Input edges have at least 3:1 contrast in all three themes. |

### Findings 2, 3, 4, 5, 6, 8 and 13

Each was tried in the running app before and after the fix, with the Tiful link above.

| # | What it does now | Screenshot |
| --- | --- | --- |
| 2 | Scrolling over a selected number field in a message leaves its value alone; the field loses focus instead. | [2-mouse-wheel.png](ui_review/2-mouse-wheel.png) |
| 3 | Clicking a bit's label selects that bit. Every field now has its own id. | [3-bitfield-label.png](ui_review/3-bitfield-label.png) |
| 4 | A failed send shows its error just above the Send row, always in view. | [4-send-error.png](ui_review/4-send-error.png) |
| 5 | "Can't reach GSim. Check that it is running, then try again." replaces "Failed to fetch" everywhere. The user rejected a Retry button, because it can't help while the server is down. | [5-server-unreachable.png](ui_review/5-server-unreachable.png) |
| 6 | After Reset, the button becomes **Undo reset** until the next edit. Opening another message or a console entry also ends the undo. | [6-undo-reset.png](ui_review/6-undo-reset.png) |
| 8 | `Field` links its label to its control, and array items are named by position, such as `ver[0]`. Unlabelled controls in New Connection (TCP) went from 14 to 0. | [8-linked-labels.png](ui_review/8-linked-labels.png) |
| 13 | Number boxes in Inspect are as wide as in Compose, with the value centered. Nine bytes fit one row in a 1440px window. | |

### Notes on the earlier changes

Finding 15's minimum window size was L7.

L1 and L2 fix one finding together ("array items are too tall"), which is why 8 changes cover 7 findings.

**Rejected, do not redo:** L4 showed automatic counts as plain text, `3 (auto)`. The user asked to remove it, so the count is back in its box with "auto — counts …".

## Notes for the next session

- **Do only what was asked.** `gsim/CLAUDE.md` says this for UI changes. Fix only the numbers the user picks.
- **Test with the real files above** and tell the user the exact steps, so they can repeat them.
- **Not part of this work:** the user's own edits in `TODOS.txt`, `core/IRS/constants.py` and `core/IRS/Structures/Tiful/tiful_to_dtu.py`.
- **After a UI edit**, run `npm run build` in `gsim/web`. The app serves the built copy in `gsim/web/ui_dist`, which git ignores.
- **Tests:** `.venv3.10/Scripts/python.exe -m pytest gsim/tests` from the repo root. All 28 passed after the last change.
- **Port 8765** may be the user's own running GSim. Use another port for testing.

## What the review covered

- **Path reviewed:** select a connection, pick a message, compose, send, inspect. This included empty, loading, error, disconnected and narrow states, and the New Connection dialog.
- **Not reviewed in depth:** DDS forms, unit folders, and the contents of the Behaviour and Filter dialogs.
- **Not tested:** real screen readers, the packaged desktop window, and right-to-left layout.
- **Animation:** no problems found.
