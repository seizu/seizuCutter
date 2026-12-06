# Hardware test and log

## Purpose

This test determines on the real printer the machine limits and the firmware behaviour that SeizuCutter depends on. As long as a printer is marked "hardware test pending", SeizuCutter sends no movement to the real printer, no homing, no Z calibration and no job either. The camera stays usable. The P1 is released by default. X1, A1 and A1 mini are locked by default until you release your printer after the hardware test (section "Release after the hardware test").

The tool `tools/hardware_test.py` runs the steps one at a time. Every movement and every switching on of a fan happens only after you have typed `y`. With `n` you cancel the step, then no further commands are sent.

For the P1S the section "Open runs P1S" holds the instructions for the next runs in the right order.

## Release after the hardware test

The release belongs to the printer profile in SeizuCutter, no code change is needed. After the hardware test:

1. Start SeizuCutter, tab Settings, select the printer profile of the tested printer.
2. Section "Hard limits and park position": enter the measured limits left, front, right, back and top (Z max), and the park position X and Y. Empty values are not possible, "Reset to default" restores the defaults of the model.
3. Section "Machine and safety": tick "Hardware test done, release movements" and confirm the question.
4. "Save".

Unticking locks the printer again at once. Every printer profile is released on its own. A model change in the profile resets the release, the Z limit and the park position.

## Safety

- Before the first step, check: the power supply of the printer has an emergency switch or a switchable power strip that you can reach from the printer with one move (section "Emergency switch"). Do not run any step without this switch. For every step that moves something, these instructions say "Hand on the emergency switch".
- Clear the bed, remove material and tools from the travel range.
- Stay next to the printer during every step.
- The printer must be in LAN mode, and developer mode must be switched on (printer display, settings, network). This is mandatory: since firmware 01.08 (Authorization Control) the printer answers `project_file` and `gcode_line` with `result: success` without developer mode, but executes nothing.
- Close SeizuCutter during the steps with the tool, so that only one connection to the printer exists.
- The tool never sends heating commands except `M104 S0` (heater off), never `M109`, `M140`, `M190`, never AMS commands (`M620`, `M621`) and never moves with an extruder component. Every other `M104` (without `S`, `S` other than 0, further words such as `T1`) is forbidden. `G29` only exists in the step `mesh`. Every job has `M104 S0` right after `M73 P0 R0` as the first command of the executable block and again at the end before fans off, and switches the fans off at the start and at the end.
- On the SD card the tool only deletes the file it uploaded itself, and in the folder `/cache` only `<name>_plate_1.gcode` and `1_<name>.gcode.bbl` of this job (`<name>` is the file name without `.gcode.3mf`). If the job is still active, everything stays.
- On the P1S, `pause` and `M400 U1` move the head to the filament cutter (steps `stop-pause` and `hold-point`, 2026-11-08). Do not run these two steps any more with the cutter mounted.

## Credentials

The tool reads host, serial number, access code and the saved TLS fingerprint from the printer profile of SeizuCutter. The profiles are in `printers.json` in the configuration folder, on Windows `%LOCALAPPDATA%\seizucutter\printers.json`. Without an option the tool takes the active profile (the one last selected in SeizuCutter), with `--printer NAME` the profile with this name. The tool only reads the file, it writes nothing.

To create the profile: start SeizuCutter (`uv run seizucutter`), tab Settings, section Printer: enter printer IP, serial number, access code and model (P1 for P1S and P1P) and save. Then close SeizuCutter.

Values on the command line override the profile, for example for a printer without a profile:

```
uv run python tools\hardware_test.py connect --host 192.168.1.50 --serial 01P00A000000000 --access-code 12345678 --model X1
```

If host, serial number or access code are missing, the tool stops with an error message. The TLS fingerprint of the printer is shown at every start and compared with the saved value. The tool does not save it.

## Usage

The commands are written for the Windows command prompt (cmd), run from the project folder:

```
uv run python tools\hardware_test.py <step>
uv run python tools\hardware_test.py <step> --printer "Printer 1"
```

Further options:

- `--dry-run`: only prints the payloads (for jobs the G-code and the `project_file` message), does not connect and asks nothing. Useful for a look in advance, for example `uv run python tools\hardware_test.py park --dry-run`.
- `--printer NAME`: printer profile with this name instead of the active one.
- `--z`: bed height for the square of the job steps, 50 up to the maintenance height of the model, default the maintenance height (P1 200).
- `--url-template`: template for the file URL when starting a job, default `ftp:///{name}`. If a job is not accepted, try the variant `ftp:///sdcard/{name}` or another one here and note the result.
- `--interval`: only for `home-flag-watch` and `motor-hold`, seconds between two measurements, 5 to 600, default 60.
- `--hold`: only for `motor-hold`, `m84` (`M84 S0` once, default), `m17` (`M17` every 5 minutes) or `jog` (at +15 minutes X +1 mm and back once).
- `--out-dir`: folder for `hardware_mesh_reports.json`, `hardware_home_wait_reports.json`, `hardware_home_flag_reports.json`, `hardware_home_flag_watch.json` and `hardware_motor_hold.json`, default is the current folder.
- `--model`: machine profile for bed size, centre, heights and park position: `X1`, `P1`, `A1` or `A1M` (A1 mini). Default: the model of the printer profile, otherwise `P1`. The tool prints the model and its values at the start. The values in these instructions are those of the P1. On the A1 mini: bed 180 mm, centre X90 Y90, maintenance height Z150, hard Z limit Z180, park position X165 Y165, square from 40 to 140, mesh from 30 to 150. A1 and A1 mini are placeholders until their hardware test (own cutter attachment, 2026-12-04).

Exit codes of the tool: 0 on success, 1 if you cancelled a step with `n` or Ctrl+C, 2 on connection, upload or credential errors. Ending the sequence of steps in `cutter-x`, `cutter-y`, `cutter-right` and `cutter-back` with `n` counts as success.

### Job steps

In the job steps (`mesh`, `mini-job`, `hold-point`, `stop-pause`) the tool uploads the file via FTPS, starts it via `project_file` and shows state changes until the job reports `FINISH` or `FAILED`, you press Enter or 15 minutes have passed. Afterwards the uploaded file is deleted from the SD card, together with the two cache files, but only if the job is no longer active. An end only counts if the printer reported the job as active before and the job name matches the uploaded file. An old final state of the previous job is ignored. If the job is still running when the observation ends, the tool tells you to end it on the printer display, and the file stays on the SD card. After FINISH or FAILED, or if the job was active and is no longer active when the observation ends (for example `stop`), the tool sends `gcode_line M104 S0` once, because otherwise the firmware sets the nozzle target to 75 °C.

At the end of every observation the tool prints the largest gap between two status reports while the job reported RUNNING: "Largest gap between status reports: x.y s". During a job SeizuCutter reports a lost connection (red banner, emergency stop greyed out, reconnect) if no report arrives for longer than the limit of the profile: P1 8 s, X1 5 s. If the value is above 3 s, the tool points this out.

Before every job the tool requests the printer status and waits up to 10 seconds for state and `print_type` (a second `pushall` after 5 seconds). If nothing arrives, it stops with exit code 2 without uploading. If the printer reports `IDLE` and `print_type` `local`, a loaded job that was never started is still hanging. The tool then stops with exit code 2 without uploading anything. Switch the printer off and on again. The G-code of every job is at least 8192 bytes long (padded with comment lines), because the firmware does not start smaller files.

The steps `mini-job`, `hold-point` and `stop-pause` do not home. Homing X/Y and Z without the cutter must have run in the same power cycle (`home-xy`, plus Z by `mesh` or `home-z`), the cutter is mounted afterwards without switching off. They first move to the height chosen with `--z` (default `G1 Z200`, allowed 50 to 200, otherwise an error and nothing is sent) and then a square of 100 x 100 mm in the bed centre (X and Y from 78 to 178) at this height, without lowering. At the end the bed returns to Z200, so that the knife is far away from the bed. With the cutter mounted, never move below Z50 (knife tip about 38 mm below the nozzle, plus 0 to 10 mm depending on the setting).

### Approach steps

`cutter-x`, `cutter-y`, `cutter-right` and `cutter-back` move the bed to Z200, the head to X128 Y128 and then in steps that you enter (0.1 to 20 mm, decimal point), `y` repeats the last step, `n` or Enter ends. `cutter-x` moves to the left (X smaller), `cutter-y` to the front (Y smaller), `cutter-right` to the right (X larger), `cutter-back` to the back (Y larger). No target lies below 0 or above 256. At the end the tool names the last confirmed position.

`park` moves like SeizuCutter after every job and emergency stop: first absolute to Z200, then to the park position X240 Y240, each only after `y`.

`z-max` moves to Z200, then to the hard Z limit Z250, asks for the observation and moves back to Z200 after `y`. If you answer the return with `n`, the bed stays at Z250. It must then go back to Z200 before the printer is switched off and before SeizuCutter is started, for example with `z-max` again: SeizuCutter assumes that the bed never stands below the maintenance height, "Free the knife" may move down up to 56 mm relatively without a valid reference.

`jog` moves freely in any steps, **only without the cutter**: bed to Z200, head to X128 Y128 (bed centre), each only after `y`. Then inputs such as `x -30`, `y 2.5` or `z -150` (relative in mm, smaller z means bed up), `p` shows the position, `n` or Enter ends. X and Y stay between 0 and 256, Z between 1 and 200. For every position the tool shows the distance of the nozzle to the bed centre as "offset". At the end it asks whether the bed returns to Z200. Precondition: homing in this power cycle (in SeizuCutter or with `home-xy` and `home-z`), SeizuCutter closed.

## Findings P1S from 2026-11-08 (firmware 01.10.00.00)

Measured on the real P1S, in short:

- B1: Without developer mode the printer answers `project_file` and `gcode_line` with `result: success`, but executes nothing. Developer mode plus LAN mode is mandatory.
- B2: If `Metadata/plate_1.gcode` is smaller than 4096 bytes, the printer unpacks it to `/cache` but never starts the job, silently and without an error. 4072 bytes fail, 4098 bytes run, 8596 bytes of pure comment lines run. The content of header and config block and the 3mf metadata do not matter. The minimal structure from `gcode/package3mf.py` works.
- B3: A loaded job that was never started blocks every further `project_file` until the printer is switched off and on. `stop` does not help. Recognisable in the report on `pushall` by `gcode_state` `IDLE` and `print_type` `local` (after a fresh start it says `idle`).
- B4: On the change to RUNNING the firmware sets the nozzle target to 75 °C and keeps it during the whole job and afterwards. `M104 S0` right after `M73 P0 R0` as the first command of the executable block keeps the target at 0 throughout. `M104 S0` at the end before fans off and `gcode_line M104 S0` via MQTT after FINISH also set it to 0.
- B5: For every job the printer creates `/cache/<name>_plate_1.gcode`, on a real start also `/cache/1_<name>.gcode.bbl`. Deleting via FTPS with the path `/cache/<file>` works.
- B6: Starting the job via `project_file` with `url` set to `ftp:///<name>` and `ams_mapping` set to `[]` works.
- B7: Started on the display with bed levelling switched on, the firmware does not level on its own as long as the G-code contains no levelling.
- B8: A subscription to `device/<serial>/request` makes the connection drop.
- B9: The FTPS upload hung at `conn.unwrap()`. This is fixed.

If a job hangs (B3), switch the printer off and on again.

Findings on the knife and the cutter:

- B10: Turned around, the knife sticks out of the holder 1.2 mm, inserted correctly 3.0 mm. The difference of 1.8 mm applies to the setting of the user's holder.
- B11: Depending on the setting of the guide tube, the knife tip is 0 to 10 mm lower than the nozzle tip. Therefore `G28 Z` (the nozzle probes the bed) must never run with the cutter mounted.
- B12: The spring travel is currently at most 10.1 mm.
- B13: The homing direction in X/Y with the cutter mounted is unknown. Homing therefore runs without the cutter, the cutter is mounted afterwards without switching off.

## Order for a new printer

This order applies to a printer on which nothing has been checked yet (for example X1). For the P1S the section "Open runs P1S" applies. You fill in the result fields of the log table.

1. Check the emergency switch (section "Emergency switch"). Without it, no further step.
2. `connect`, then `fans`. Possible without the cutter or with the cutter removed.
3. `mesh` with the cutter removed and a clean nozzle. The step homes by itself (`G28`). Hand on the emergency switch.
4. After `mesh` the bed is at Z200 (maintenance height). With the cutter still removed, run `home-xy`, watch where the head moves and note it. `home-z` is not needed if `mesh` ran in the same power cycle, and must never run with the cutter (knife tip up to 10 mm lower than the nozzle). Hand on the emergency switch.
5. Then mount the cutter without switching the printer off and without pushing the head by hand, otherwise the reference is lost. Then `z-max`. Hand on the emergency switch.
6. `cutter-x`, `cutter-y`, `cutter-right`, `cutter-back`, then `park`. The step size can be chosen freely, for example first 10, then 1. Hand on the emergency switch.
7. `mini-job`, once with `--z 200` (report gap) and once with `--z 50`. Hand on the emergency switch.
8. `stop-pause` and `hold-point` only without the cutter, if the behaviour of `pause` and `M400 U1` on this model is still unknown.
9. Camera.

When switching between X1 and P1, go through the whole table separately.

## Open runs P1S

These are the instructions for the next runs on the P1S, in this order. Everything up to and including step 7 is done with the tool (SeizuCutter closed) or only with the camera, because before the P1 release SeizuCutter sent no movement to the P1S.

Status 2026-11-15: steps 0 to 8 done. The values are confirmed and in the P1 profile with the P1 release, the first cut in SeizuCutter and the emergency stop have run (rows "Offset", "First cut", "Emergency stop").

### Step 0: Preparation

1. Emergency switch within reach, trigger it once as a trial (section "Emergency switch" is already filled in for the P1).
2. Switch the printer on, check LAN mode and developer mode.
3. Check the printer profile in SeizuCutter (section "Credentials"), then close SeizuCutter.
4. Clear the bed, remove the cutter, clean nozzle.

### Step 1: Homing without the cutter

Hand on the emergency switch.

```
uv run python tools\hardware_test.py home-xy
uv run python tools\hardware_test.py home-z
```

`home-z` only without the cutter. Afterwards the bed is just below the nozzle and the head at the front right, where the cutter cannot be mounted. Therefore, still without the cutter, first move the bed to Z200 and the head to the bed centre:

```
uv run python tools\hardware_test.py cutter-x
```

Answer the question "Move the bed to Z200?" with `y`, the question "Move the head to X128 Y128?" with `y`, and at the question for the step size just press Enter. Then mount the cutter without switching the printer off and without pushing the head by hand. All following steps up to and including step 4 in the same power cycle.

### Step 2: z-max with Z250 and return

Hand on the emergency switch. Cutter mounted.

```
uv run python tools\hardware_test.py z-max
```

Sequence: `y` moves to Z200, `y` moves to Z250. Watch whether the bed reaches the lower end freely and without noise, then type in the observation. `y` moves back to Z200. Enter the result in the row `z-max`. If the bed does not reach Z250 cleanly, switch off with the emergency switch; then the hard Z limit of the P1 stays at 200 mm. After the emergency switch the reference is lost and the bed stands somewhere between Z200 and Z250. Before anything else: switch the printer on again, remove the cutter, home without the cutter (`home-xy`, then `home-z`) and afterwards move the bed to Z200 (`z-max`, answer the first question with `y` and the question for Z250 with `n`). Only then mount the cutter and continue. Before SeizuCutter is started, the bed must not stand lower than the maintenance height (Z at most 200), otherwise "Free the knife" can move the bed against the lower end stop.

### Step 3: Report gap

Hand on the emergency switch. Cutter mounted, the square runs at Z200, the knife is far away from the bed.

```
uv run python tools\hardware_test.py mini-job --z 200
```

Let the job run until FINISH, do not end it with Enter. At the end the tool prints "Largest gap between status reports: x.y s". Enter the value in the row "Report gap". If it is above 3 s, report it before the first cut: then a decision is needed on how SeizuCutter monitors the connection during a job (the limit in SeizuCutter was 5 s). Measured on 2026-11-15: 4.0 s. Decision of the user: limit for the P1 set to 8 s.

### Step 4: Right and back limit and park position with the cutter

Hand on the emergency switch. Cutter mounted, bed at Z200.

```
uv run python tools\hardware_test.py cutter-right
uv run python tools\hardware_test.py cutter-back
uv run python tools\hardware_test.py park
```

In `cutter-right` and `cutter-back` move in steps until just before an end stop or up to 256, for example first 20, close to the edge 1. Watch the frame, cables and tubes. In `park` watch whether the head stands clear at X240 Y240. Enter the results in the rows `cutter-right`, `cutter-back` and `park`. These values decide whether x_max 256, y_max 256 and the park position 240/240 stay in the P1 profile.

### Step 5: Enter connect and fans

Without movement, the cutter may stay mounted.

```
uv run python tools\hardware_test.py connect
uv run python tools\hardware_test.py fans
```

In `fans` watch every fan after `y` (P1 part cooling fan, P2 auxiliary fan, P3 chamber fan), the tool switches it off again afterwards. Enter the observations in the rows `connect` and `fans`.

### Step 6: Camera P1 in SeizuCutter

Works without motion approval and without the tool.

1. Start SeizuCutter: `uv run seizucutter`.
2. The printer profile contains printer IP and access code, model P1.
3. Expand the section "Camera". The image should appear after about one second.
4. Watch: image present, approximate frame rate, delay for a movement in front of the camera, behaviour after a few minutes. If the image ends, SeizuCutter shows "Camera image ended. Collapse and expand the section again." Note after which time this happened and whether collapsing and expanding helps.
5. Enter the result in the section "Camera" in the column P1.

### Step 7: Confirm profile values

Compare these values of the P1 profile with the log and confirm or correct them row by row:

| Value in the P1 profile | Now | Evidence in the log | Confirmed |
|---|---|---|---|
| Left hard limit x_min | 38 mm | `cutter-x`, `cutter-y` | 2026-11-15: 38 mm |
| Front hard limit y_min | 48 mm | `cutter-y` | 2026-11-15: 48 mm |
| Right hard limit x_max | 256 mm | `cutter-right` | 2026-11-15: 253 mm |
| Back hard limit y_max | 256 mm | `cutter-back` | 2026-11-15: 253 mm |
| Soft limits right and back (default) | 256 mm | follow x_max, y_max | 2026-11-15: 253 mm |
| Hard Z limit z_max | 200 mm (250 mm if `z-max` is clean) | `z-max` | 2026-11-15: 250 mm |
| Maintenance height | 200 mm | `z-max` | 2026-11-15: 200 mm |
| Park position | X240 Y240 | `park` | 2026-11-15: X240 Y240 |
| Bed travel bed_travel_max | 256 mm | data sheet | 2026-11-15: 256 mm |
| Limit without status report | 5 s | report gap | 2026-11-15: 8 s (measured 4.0 s) |

Only after all values are confirmed does the P1 release (a code change, not a step on the printer) set `hardware_test_pending` for the P1 to False and take over the confirmed values. Before that, no movement on the real printer is possible in SeizuCutter, not even homing. On 2026-11-15 the user confirmed all values, the P1 release took them over and lifted `hardware_test_pending` for the P1.

### Step 8: First cut in SeizuCutter (after the P1 release)

Hand on the emergency switch for every move.

1. Printer freshly switched on. Start SeizuCutter, Connect.
2. Tab Calibration, "Homing without cutter": remove the cutter, confirm "Cutter removed", watch the homing, then mount the cutter and confirm "Cutter mounted".
3. Tab Settings: check "Knife below nozzle" and "Spring travel".
4. Put vinyl on the bed. Tab Calibration, "Z calibration": confirm "Material is in place", lower with "Knife down" in small steps until the knife touches the foil, finish.
5. "Measure offset": the new flow in the app guides through the measurement (cut a cross, remove the cutter, mark the cross centre with a pen, bed up until just below the nozzle, nozzle above the point, Done, mount the cutter). The default for P1 and X1 is X -26.5 / Y -36. The tool `jog` remains as a fallback if the flow in the app is not possible: close SeizuCutter, remove the cutter, use `jog` to move the bed until just below the nozzle and bring the nozzle above the cross centre. Enter the measured offset X and Y in the row "Offset".
6. First cut: tab File, load an SVG with a square of 20 x 20 mm, for example with this content saved as `quadrat20.svg`:

```
<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" viewBox="0 0 20 20"><rect x="0" y="0" width="20" height="20"/></svg>
```

   Tab Cut, material vinyl, check the preview, "Start cutting", read and confirm the three confirmations. Watch and enter the result after the end (cut through the foil, backing paper intact, corners).
7. Emergency stop in the middle of a job: start the square again and press "Emergency stop" after about half of it. Expected: the head stops at once, no move to the filament cutter, afterwards the bed moves absolutely to the maintenance height and the head to the park position. Enter the observation in the row "Emergency stop".
8. If the red banner "Connection lost" appeared during a job although the network was fine, add this to the row "Report gap".

### Step 9: `home-wait`, detect the end of homing

Question: does the printer answer homing with an appended `M400` only when all movements are done? Then SeizuCutter could enable the step "mount the cutter" only after the real end of homing. `M400` without `U` only waits until all movements are done and moves nothing itself.

1. Remove the cutter, clear the bed, hand on the emergency switch. Close SeizuCutter.
2. Run:

   ```
   uv run python tools\hardware_test.py home-wait
   ```

   Confirm with `y`. The tool sends in one message `G28`, head to X128 Y128, bed to Z200 and `M400`. This is the homing of SeizuCutter, only with `M400` at the end.
3. Watch with a stopwatch or by feel. As soon as the printer stands still (head in the centre, bed down), press Enter.
4. At the end there are two times: "According to you the printer stood still after ... s" and "Answer to homing after ... s" (or "No answer to homing received."). In between the tool shows every change of `gcode_state`, `stg_cur`, `mc_print_stage`, `mc_print_sub_stage` and `print_error` with its time. All reports go to `hardware_home_wait_reports.json`.
5. Copy the output into the chat and enter it in the row "home-wait". If the answer is close to the time when the printer stood still, `M400` is usable as a done signal. If it comes after less than one second, the printer already answers on receipt.

### Step 10: `home-flag`, does the printer keep the reference?

Question: do the bits X, Y and Z in `home_flag` stay set after homing until the printer is switched off? Then SeizuCutter could recognise after its own restart that the reference is still valid, and no new homing would be needed. In the run `home-wait` on 2026-11-27 the bits were 0 before the `G28` and 1 afterwards.

`home-flag` only sends `pushall` (request for a complete status report), never G-code, and moves nothing. It prints `home_flag` with the bits X, Y, Z, plus `gcode_state` and the last job name, asks for a short label of the point in time and appends an entry to `hardware_home_flag_reports.json`. Close SeizuCutter before every call.

```
uv run python tools\hardware_test.py home-flag
```

1. Switch the printer off and on again, SeizuCutter closed. `home-flag`, label `1 after switching on`. Expected: X 0, Y 0, Z 0.
2. Start SeizuCutter, homing without the cutter with the assistant, mount the cutter, close SeizuCutter. `home-flag`, label `2 after homing`. Expected: X 1, Y 1, Z 1.
3. Leave the printer standing for 15 minutes, move nothing. `home-flag`, label `3 after 15 minutes`. Then push the head gently by hand in X, without force: does the motor hold it, or can it be pushed easily? If it can be pushed, the printer has switched the motors off, and the reference is no longer valid, even if the bits are still set. Then do not push the head any further.
4. Switch the printer off and on again. `home-flag`, label `4 after off and on`. Expected: X 0, Y 0, Z 0.

Copy the outputs into the chat and enter them in the row "home-flag".

### Step 11: `home-flag-watch`, how long does the printer keep the reference?

Question: after how many minutes of standstill do the bits X, Y and Z in `home_flag` drop to 0 after homing? In the run `home-flag` on 2026-11-29 they were 0 again after about 15 minutes, and the head could be pushed by hand, so the motors were off.

`home-flag-watch` keeps a connection open and sends only `pushall` every 60 seconds (`--interval`), never G-code. Every measurement appears as a line with the time of day, minutes since the start, the bits X, Y, Z and `gcode_state`. The step ends by itself as soon as all three bits are 0 and then names the two measurements between which they dropped. At the latest after 60 minutes it ends with "The bits are still set after 60 min." If the bits are already 0 at the start, or if the printer does not answer five times in a row, it stops with exit code 2. Every measurement is appended to `hardware_home_flag_watch.json` at once, so cancelling with Ctrl+C loses nothing.

```
uv run python tools\hardware_test.py home-flag-watch
```

1. Start SeizuCutter, homing without the cutter with the assistant, mount the cutter. Afterwards move nothing more and close SeizuCutter.
2. Start `home-flag-watch` at once and leave the printer alone until the step ends.

It is possible that the regular request keeps the printer awake. If the bits stay set for 60 minutes, repeat with a larger interval, for example `--interval 300`.


### Step 12: `motor-hold`, can the switching off of the motors be prevented?

Question: is there a command that keeps the P1S from switching off the motors after about 20 minutes of standstill? Then SeizuCutter could offer this as a setting (off by default). The answer is open, the firmware of Bambu is not documented.

`motor-hold` first checks with `pushall` whether the bits X, Y, Z are set, and then sends the command. With `--hold m84` (default) this is `M84 S0` once, in Marlin this means "switch-off time off". With `--hold m17` it is `M17` (motors on) every 5 minutes. Neither command moves anything. Afterwards the step measures like `home-flag-watch` every minute, at most 30 minutes, and writes every measurement to `hardware_motor_hold.json`. If the bits stay set for 30 minutes, the command works. If they drop, it does not.

If the firmware ignores the `S0`, `M84` switches the motors off at once, and the bits drop at the next measurement. No damage is done, only the reference is missing. If `M84 S0` keeps the motors on, this applies until the printer is switched off.

With `--hold jog` the head moves relatively 1 mm to the right and back once after the first measurement from +15 minutes on (`G91`, `G1 X1 F600`, `G1 X-1 F600`, `G90`), the bed stays where it is. Without a new time until switch-off the bits drop as usual at about +20 minutes. If they stay set until +30 minutes, the movement restarts the time. The step does not check the position itself: it belongs right after homing, then the head is in the centre and the bed at Z200.

```
uv run python tools\hardware_test.py motor-hold
uv run python tools\hardware_test.py motor-hold --hold m17
uv run python tools\hardware_test.py motor-hold --hold jog
```

1. Start SeizuCutter, homing without the cutter with the assistant, close SeizuCutter.
2. Start `motor-hold` at once and leave the printer alone until the end.
3. If `M84 S0` does not keep the motors on, repeat step 1 and start `motor-hold --hold m17`.
4. If `M17` does not keep the motors on either, repeat step 1 and start `motor-hold --hold jog`.
5. If `M84 S0` worked, switch the printer off and on again afterwards.

## Log table

| Step | Goal | Command | Observation X1 | Observation P1 | Result |
|---|---|---|---|---|---|
| connect | MQTT connection, developer mode, `gcode_line` is executed. Sends `pushall`, shows status reports for 5 s, sends `M400`. | `uv run python tools\hardware_test.py connect` | | 2026-11-15: status reports arrive (FINISH 100 % from the previous job), `M400` without an error, TLS fingerprint equal to the saved one. Developer mode active. | |
| fans | Fan commands work. For P1, P2 and P3 one at a time: switch on, watch, switch off. | `uv run python tools\hardware_test.py fans` | | 2026-11-15: P1, P2 and P3 start and stop again, nothing unusual. | |
| mesh | Bed levelling cold without the cutter. Does the height map work in a later job, and can it be read? Range 30 to 226 mm. All reports go to `hardware_mesh_reports.json`. | `uv run python tools\hardware_test.py mesh` | | 2026-11-08: job accepted and run. Homing, then 6 x 6 probe points with a cold nozzle (target 0 °C, measured 30 to 42 °C), afterwards bed at Z200. Nothing unusual. No height map in the MQTT reports, evidence: `docs/hardware/p1s_mesh_reports_2026-11-08.json` (80 reports, no fields with height values, section "About the step mesh"). | |
| home-xy | Homing only in X and Y, run without the cutter (homing direction with the cutter unknown). Watch and note where the head moves. Hand on the emergency switch. | `uv run python tools\hardware_test.py home-xy` | | 2026-11-08, without attachment: head moves to the right and to the front into the front right corner. | |
| home-z | Homing in Z, only WITHOUT the cutter (knife tip up to 10 mm lower than the nozzle). Not needed if `mesh` ran in the same power cycle. Hand on the emergency switch. | `uv run python tools\hardware_test.py home-z` | | 2026-11-15 without the cutter, after `home-xy` (head at the front right): bed moves up until the nozzle probes, and stays just below the nozzle. The cutter cannot be mounted like this, therefore afterwards bed to Z200 and head to X128 Y128 with `cutter-x` (step 1). | |
| z-max | Move to maintenance height 200 mm, to the hard Z limit 250 mm and back to 200 mm. Hand on the emergency switch. | `uv run python tools\hardware_test.py z-max` | | 2026-11-08: Z200 reached. Move to Z250 declined by the user, not checked yet. 2026-11-15 with the cutter: Z200, Z250 reached freely and without noise, back to Z200. Hard Z limit P1 therefore 250 mm. | |
| cutter-x | X position from which the lever of the filament cutter is reached. The head moves from X=128 to the left. For every step you enter the step size in mm (0.1 to 20, decimal point), `y` repeats the last one, `n` ends. Cutter mounted without switching off. The tool names the last confirmed position. Hand on the emergency switch. | `uv run python tools\hardware_test.py cutter-x` | | 2026-11-08: attachment at Z200 clear down to X=28, lever not reached. Visible at Z50: knife tip at X=28 about 5 mm inside the left bed edge, so about 23 mm left of the nozzle (X offset). Not moved further to the left. | |
| cutter-y | Front soft limit. The head moves from Y=128 to the front (Y gets smaller). Step size freely selectable (0.1 to 20 mm, decimal point), `y` repeats the last one, `n` ends. Never below 0. Hand on the emergency switch. | `uv run python tools\hardware_test.py cutter-y` | | 2026-11-08, moved manually at Z50: at X=38 from Y=128 to the front clear down to Y=48. At the front left (small X) the tube could hit the spiral holder, therefore X=38 instead of 28. Set by the user: X=38, Y=48 (nozzle coordinates). | 2026-12-01 set anew by the user: X=48, Y=40 (more room at the front, more distance to the tube on the left). Not measured again with `cutter-y`. |
| cutter-right | Right limit with the cutter. The head moves at Y=128 from X=128 to the right (X gets larger), never above 256. Step size as in `cutter-x`. Hand on the emergency switch. | `uv run python tools\hardware_test.py cutter-right` | | 2026-11-15 with the cutter at Z200: moved to X=253, set by the user as the right limit. | |
| cutter-back | Back limit with the cutter. The head moves at X=128 from Y=128 to the back (Y gets larger), never above 256. Step size as in `cutter-x`. Hand on the emergency switch. | `uv run python tools\hardware_test.py cutter-back` | | 2026-11-15 with the cutter at Z200: moved to Y=253, set by the user as the back limit. | |
| park | Park position with the cutter, as SeizuCutter moves to it after every job and emergency stop: absolute Z200, then X240 Y240. Does the head stand clear? Hand on the emergency switch. | `uv run python tools\hardware_test.py park` | | 2026-11-15 with the cutter: Z200, then X240 Y240, head stands clear, position fits. | |
| Report gap | Largest gap between two status reports during RUNNING, measured with `mini-job` with the cutter at Z200 (output at the end of the observation). Limit in SeizuCutter: P1 8 s, X1 5 s. Hand on the emergency switch. | `uv run python tools\hardware_test.py mini-job --z 200` | | 2026-11-15 with the cutter at Z200: job until FINISH, only the square in the centre, bed stayed down, follow-up `M104 S0` sent, file deleted. Largest gap 4.0 s. Decision: limit for the P1 set to 8 s (twice that), no additional `pushall`. | |
| mini-job | Mini job as `.gcode.3mf` with all calibration options `false`. Is it accepted? Does the firmware run its own preparations? Does the firmware height map work in the job? Observation: Z movement during the square (100 x 100 mm), does the bed visibly follow a height correction? Run it once with `--z 50` as well, because the fading height of the firmware can hide the height map at Z200. Hand on the emergency switch. | `uv run python tools\hardware_test.py mini-job` | | 2026-11-08 with `--z 50`: job accepted and run until FINISH, no own preparations of the firmware visible, nozzle target 0 °C. No bed movement noticeable during the square (checked by eye, movements below about 0.2 mm would not be visible). The firmware height map therefore probably has no effect. | |
| stop-pause | Behaviour of `pause`, `resume` and `stop` during a job. You enter the commands yourself after the start. Do not run any more with the cutter. | `uv run python tools\hardware_test.py stop-pause` | | 2026-11-08, run 1 with the cutter and `--z 50`: DANGEROUS. `pause` moves the head on its own to the filament cutter (left) and sets the nozzle target to 90 °C. `stop` from the pause does not end the job, the printer stays in PAUSE. With `resume` the job continued until FINISH. No damage. Run 2 without attachment, direct `stop` from RUNNING: head stops, no park move, nozzle target 0 °C, afterwards state FINISH with 0 % (not FAILED). With the cutter therefore never `pause`, only a direct `stop`. | |
| hold-point | `M400 U1` in the middle of the job, afterwards `resume` by the tool (precondition for dead man's switch level 2). Do not run any more with the cutter. | `uv run python tools\hardware_test.py hold-point` | | 2026-11-08 without attachment: `M400 U1` triggers the same park routine as `pause` (head to the filament cutter, nozzle target 90 °C). After `resume` the firmware waits until the nozzle has cooled down to about 60 °C, then it continues, job until FINISH. Dead man's switch level 2 with hold points cannot be used with the cutter. | |
| Offset | Knife offset X and Y from "Measure offset" in SeizuCutter (after the P1 release). | SeizuCutter, tab Calibration | | 2026-11-15: cross cut (Y line weaker than X), nozzle moved with `jog` without the cutter above the cross centre. Offset X -26.5 mm, Y -36 mm, entered under "Offset by hand". The following cut sat exactly where the preview showed it. | |
| First cut | Vinyl, square 20 x 20 mm, material vinyl (after the P1 release). | SeizuCutter, tab Cut | | 2026-11-15: heat transfer vinyl P095, motif "230" (digits as paths, 86 x 40 mm). Z contact 37.4 mm with the nozzle at X 70.2 Y 46. Values: cut 1200, travel 6000, plunge 300 mm/min, preload 1 mm, Z correction 0, 1 pass, overcut 1 mm, knife offset 0.25 mm, corner angle 30°. Result: foil cut through, backing intact, weeded cleanly, dimensions correct, position as in the preview. Small fringe at the inner circle of the 0, where the cut started in the middle of the curve, barely noticeable at the 3 as well. Preload 5 mm was unnecessary for the cross, 1 mm is enough. Values taken over as the default profile for heat transfer vinyl (HTV). | |
| Emergency stop | Emergency stop in the middle of a job: head stops, afterwards maintenance height and park position (after the P1 release). | SeizuCutter, button Emergency stop | | 2026-11-15 in SeizuCutter in the middle of a real cut: head stopped at once, no move to the filament cutter, afterwards bed to Z200 and head to the park position. As expected. | |
| home-wait | Homing without the cutter with an appended `M400`: does the answer to the `gcode_line` come only after the end of all movements? Do stage fields show the homing? Enter as soon as the printer stands still. Hand on the emergency switch. | `uv run python tools\hardware_test.py home-wait` | | 2026-11-27 without the cutter: answer to the `gcode_line` after 0.1 s, i.e. on receipt, so `M400` is not usable as a done signal this way. `mc_print_sub_stage` jumps to 1 2 s after sending and back to 0 76 s later. `home_flag` bits 0 and 1 (X, Y) set after 8 s, bit 2 (Z) after 71 s. Afterwards the head moves to the centre and the bed to Z200 without a signal of their own, the printer stood still after about 93 s. `gcode_state` stayed FINISH. | |
| Homing release | New homing assistant: `G28` alone, waiting for the end of homing (`mc_print_sub_stage` 1 to 0, `home_flag` bits 0 to 2), then the remaining move with a countdown, only afterwards "Cutter mounted". Does the printer stand still before the countdown ends? Hand on the emergency switch. | SeizuCutter, tab Calibration, start on the phone | | 2026-11-27 without the cutter, start and confirmation on the phone: normal case without fallback, the countdown came and ran down. The bed stood still with about 10 s left, so the remaining move time of 36 s is enough with a reserve. On 2026-11-29 lowered to 28 s at the request of the user (without surcharge and reserve, about 2 s reserve), not checked on the P1S yet. Afterwards "Homing finished." on PC and phone, movement buttons free again. Not recorded: whether the number runs in sync on PC and phone, the moment the countdown begins. | |
| home-flag | Do the bits X, Y, Z in `home_flag` stay set after homing until the printer is switched off? Does the printer still hold the motors after 15 minutes of standstill? Read only, no G-code. | `uv run python tools\hardware_test.py home-flag` | | 2026-11-29: after switching on X 0, Y 0, Z 0 (`home_flag` 275857688). After homing in SeizuCutter and closing SeizuCutter X 1, Y 1, Z 1 (275857695), so the reference survives closing the program. After about 15 minutes of standstill X 0, Y 0, Z 0 again, `gcode_state` always IDLE. Afterwards the head could be pushed diagonally by hand: at standstill the printer switches the motors off and discards the reference. Step 4 skipped, step 1 already shows the state after switching on. | `home_flag` shows whether the printer still has the reference at the moment. SeizuCutter does not evaluate the bits yet. |
| home-flag-watch | After how many minutes of standstill do the bits X, Y, Z drop to 0 after homing? Read only, no G-code. | `uv run python tools\hardware_test.py home-flag-watch` | | 2026-11-29: two runs, each started right after homing in SeizuCutter, mounting the cutter and closing SeizuCutter. Run 1 from 14:05:39, run 2 from 14:30:04: bits X 1, Y 1, Z 1 until +19 min, at +20 min X 0, Y 0, Z 0, `gcode_state` always IDLE. While the bits were set the head could not be pushed, pushing it in run 2 did not change the bits. After the bits dropped the head could be pushed. The request every minute does not keep the printer awake. | The P1S discards the reference after about 20 minutes of standstill and switches the motors off, `home_flag` shows this reliably. SeizuCutter evaluates this, checked on the P1S on 2026-11-29: notice after about 20 minutes, reference taken over after a restart of SeizuCutter, "Free the knife and park" moved to X 240, Y 240, Z 200. |
| motor-hold | Does `M84 S0` (or `M17` every 5 minutes, or X +1 mm and back at +15 minutes) prevent the motors from switching off after about 20 minutes of standstill? | `uv run python tools\hardware_test.py motor-hold` | | 2026-11-29: two runs, each started right after homing in SeizuCutter and closing SeizuCutter. Run 1 with `M84 S0` from 17:10:33: motors not off at once, bits X 1, Y 1, Z 1 until +19 min, at +20 min X 0, Y 0, Z 0. Run 2 with `--hold m17` from 20:27:02, `M17` at +0, +5, +10 and +15 min: bits set until +18 min, at +19 min X 0, Y 0, Z 0. Run 3 with `--hold jog` from 21:06:45, at +15 min X +1 mm and back: bits X 1, Y 1, Z 1 until the end at +30 min. `gcode_state` always IDLE. | The firmware ignores `M84 S0`, and `M17` does not restart the time until switch-off. A small movement, however, restarts it: after X +1 mm and back at +15 min the bits stayed set beyond the usual 20 minutes. SeizuCutter can therefore keep the printer awake with a small movement, implemented as the setting "Keep the printer's motors on". |
| Calibration A to E | Complete calibration flow A homing, B limits left and front, C Z calibration, D measure offset (cross with the nozzle exactly above the point, without the old offset), on the phone. E first cut on the PC. Hand on the emergency switch. | SeizuCutter, tab Calibration, operated on the phone | | 2026-11-29: A to D ran through without a problem. Values: Z contact 38.7 mm, offset X -26.0 mm, Y -35.0 mm (before X -26.5, Y -36), soft limit left 48 mm, front 54 mm. Noticed: after "Take as front limit" the bed moved to Z200 and the head to the centre, for the next edge the bed had to go up again. Changed afterwards: taking over only saves, head and bed stay where they are. E first cut afterwards with the same values: confirmed as fitting by the user, details not recorded. | |

## Which open points which step decides

| Open point | Deciding steps |
|---|---|
| Permitted homing with the cutter mounted (Z never with the cutter, watch X/Y without the cutter) | home-xy, home-z |
| Hard limit for the filament cutter, default values of the soft limits left and front | cutter-x (left), cutter-y (front) |
| Right and back limit, park position with the cutter | cutter-right, cutter-back, park |
| Hard upper Z limit and reachability of the maintenance height | z-max |
| Gap between status reports during a job (connection monitoring) | Report gap |
| Firmware height map: does it work in the job, can it be read (decided on the P1S: no height map) | mesh, then mini-job |
| Working structure of the `.gcode.3mf` | mini-job |
| Behaviour of `stop`, availability of dead man's switch level 2 | stop-pause, hold-point |

## About the step mesh

The tool writes every MQTT report it receives during the step to the file `hardware_mesh_reports.json`, with the field `t_s` (seconds since the step began). It is in the current folder from which you start the tool (normally the project folder), or in the folder you gave with `--out-dir`. Open the file and look for fields that contain a height map (for example terms such as `mesh`, `bed`, `leveling`). Note under result whether and where the printer reports the height map. If it does not report it, the height map is dropped. The Z calibration then measures at one point directly on the material. Together with the observation in the step `mini-job` this decides the open point "Firmware height map: does it work in the job, can it be read". The printer must not be switched off between `mesh` and `mini-job`.

P1S, 2026-11-08: the recording is kept as evidence in `docs/hardware/p1s_mesh_reports_2026-11-08.json` (before the extension with `t_s`, therefore without times). It contains 80 reports: a complete answer to `pushall` before the start, the echo of `project_file` (containing only the parameter `bed_leveling` with `false`), then `IDLE` with the job name, `PREPARE`, `RUNNING` and until `FINISH` only delta reports (mainly `nozzle_temper` and `wifi_signal`). No report contains fields with a height map. This proves "no height map in the MQTT reports".

## Emergency switch

Before the first step, check that the power supply of the printer has an emergency switch or a switchable power strip that you can reach with one move from your position at the printer. Switch it off and on once as a trial.

| Check | X1 | P1 |
|---|---|---|
| Switch present | | 2026-11-09: yes, switchable power strip |
| Reachable at once from the operating position | | 2026-11-09: yes, with one move |
| Triggered as a trial, printer without power | | 2026-11-09: yes, printer without power at once |

## Camera

- X1: switch on "LAN Mode Liveview" on the printer. Open the address `rtsps://bblp:<code>@<ip>:322/streaming/live/1` with VLC media player (Media, Open Network Stream). `<code>` is the access code, `<ip>` the address of the printer. Enter the result: image arrives, delay, resolution. Afterwards check in SeizuCutter as for the P1 (needs ffmpeg in the PATH).
- P1: check in SeizuCutter, sequence in "Open runs P1S", step 6. Works without motion approval.

| Check | X1 | P1 |
|---|---|---|
| Image present | | 2026-11-09: yes, checked in advance with a diagnostic script (not yet with SeizuCutter) |
| Image in SeizuCutter, frame rate, delay | | 2026-11-15: image arrives, about 1 frame/s |
| Behaviour after a few minutes | | 2026-11-15: runs, confirmed as fitting by the user |
| Remark | | TLS 1.2 on port 6000, login bblp with the access code. Certificate identical to the MQTT certificate (same fingerprint). First image after about 0.9 s, JPEG 1280 x 720, about 0.9 frames/s at idle, 37 to 85 KB per image, no broken images in 10 s. Every image has a 16 byte header, the first 3 bytes (little endian) are the image size. |
