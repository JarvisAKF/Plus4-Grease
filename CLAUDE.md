# Plus4 Grease: notes for Claude

Plus4 Grease is an add-on for QIDI's own software on the QIDI Plus 4: faster print start, Box drying with a timer and
humidity control (and optional PLA/TPU drying with a cool-down lock), a USB event log, diagnostics tools, and an
upstream Fluidd v1.38.1 with Plus 4 cards on port 81. It keeps QIDI's firmware, Klipper, Moonraker, touchscreen and Box
software as they are and only edits QIDI's config text, which `uninstall` puts back. Read `README.md` for what users
see and `docs/plus4-notes.md` for how QIDI's software behaves.

## Rules that always apply

- **No hardware identifiers in the repo.** MCU serial numbers, Box and Beacon USB serial numbers, `/dev/serial/by-id/`
  names and anything from `config/MCU_ID.cfg`, `box.cfg` or `saved_variables.cfg` that identifies a board are
  redacted before they go into a commit, a doc, a test fixture or an issue. Don't repeat them in replies either.
- **No private material.** QIDI's touchscreen project file (`.HMI`) and anything else QIDI sent privately stays out of
  the repo. No email addresses, testers' names, passwords or private service addresses in docs.
- **The printer runs Python 3.7.3** (Debian 10). Everything under `grease/` and `tools/` must run on it: no 3.8+
  syntax or library calls. Run `python3 tools/py37check.py grease/*.py tools/*.py` before committing.
- **Include paths use `?`, never `[x]`.** Python 3.7's configparser (QIDI's `box_detect.so` and Klipper's
  `configfile` both use it) ends a section name at the first `]`, so `[include foo[x].cfg]` breaks.
  `tests/test_py37_headers.py` checks every header Plus4 Grease writes.
- **`box.cfg` is rewritten by QIDI.** `box_detect.so` regenerates it from `/home/mks/cfg_with_1`..`cfg_with_4` at boot,
  dropping comments, writing `key : value` and tab-indenting multi-line values. Anything that must survive goes in
  those templates too, in a form that survives the rewrite (`tests/test_box_rewrite.py`).
- **Edits match QIDI's exact stock text.** `stock/` holds QIDI's files (1.6.0, 1.7.1, 2.1.1). Each `Edit` in
  `grease/edits.py` finds QIDI's lines and is skipped if they aren't there; earlier Plus4 Grease forms go in `older` so
  install updates them and uninstall reverts them. Firmware 1.6.0 has its own list in `grease/edits_v160.py`; the
  firmware recorded at install decides what `status` and `uninstall` use.
- **On the printer: read-only unless the owner asks.** Never restart Klipper, run `install`/`uninstall`, or send
  G-code that moves or heats during a print. Commands needing `sudo` need the owner's password; don't type or store
  passwords and don't set up password-free sudo. `fluidd install` only swaps web files and reloads nginx, so it's safe
  mid-print; `install` and `uninstall` restart Klipper.
- **Commits go to `main`** unless asked otherwise, one commit per change with a clear message. The GitHub release is
  made by the owner by hand, with the Fluidd zip attached.

## Layout

- `install.sh`: entry point on the printer (`install`, `uninstall`, `status`, `fluidd install|remove`, options like
  `--dry-run`, `--box-dry`, `--box-dry-pla`, `--box-control`, `--box-check`, `--board-fan`, `--balanced-chamber`).
- `grease/`: `core.py` (plan, apply, revert, state), `edits.py` / `edits_v160.py` (the changes), `fluidd.py` (the
  Fluidd install: `BUILD` and `BUNDLE_SHA256` must match the zip), `klipper.py`, `system.py` (udev USB log), and the
  `.cfg` files it installs.
- `tools/`: `klipper_report.py` (reads klippy.log and the USB log after a shutdown), `config_diff.py`,
  `collect_plus4.py`, `speed_test.py`, `build_fluidd.sh`, `py37check.py`.
- `fluidd/`: `plus4-grease.patch` (all Plus4 Grease changes to upstream Fluidd v1.38.1), `sounds/` (Overdrive voice
  clips), `README.md` (where each Fluidd change lives).
- `tests/`: unittest suite for everything above. `docs/testing.md`: the log of what was tested where.

## Commands

- Tests: `python3 -m unittest discover -s tests -v` (all must pass).
- 3.7 check: `python3 tools/py37check.py grease/*.py tools/*.py`.
- Fluidd: clone Fluidd v1.38.1, `git apply fluidd/plus4-grease.patch`, then work there. Before regenerating the patch,
  run its checks: `vitest run`, `vue-tsc --noEmit -p tsconfig.app.json`, `eslint` on the changed files. Regenerate with
  `git add -A -- . ':!pnpm-lock.yaml' ':!public/sounds'` and `git diff --cached HEAD -- . ':!pnpm-lock.yaml' ':!public/sounds' > fluidd/plus4-grease.patch`.
- Fluidd zip: `bash tools/build_fluidd.sh` (Node and pnpm). Bump its default build number, then put the printed sha256
  and the build number in `grease/fluidd.py`.
- On the printer: `bash ~/plus4-grease/install.sh install --dry-run` first, always; after a "Timer too close" or other
  shutdown, run `python3 ~/plus4-grease/tools/klipper_report.py` before restarting anything.

## A release

Bump `VERSION` in `grease/__init__.py`, add a `CHANGELOG.md` entry, update `README.md` for anything a user sees, add a
row to `docs/testing.md` saying exactly what was checked and where (a computer, or which printer and firmware), and
keep the tests passing. Docs are plain and short, and say what was verified on a printer and what wasn't.

## Open as of 2026-11-29

- **`--box-dry` and QIDI's touchscreen program:** on the owner's printer the Box stopped loading at print start
  ("Filament NOT present", then QDE_004_005 on resume) once QIDI's touchscreen program replaced qbdisplay, and loaded
  again with `--box-dry` off. A tester's touchscreen stopped registering newly loaded filament. The first suspect is the
  lock's wrappers around QIDI's `E_LOAD`, `E_BOX` and `EXTRUDER_LOAD` (`rename_existing`); the other is a stale
  tool-to-slot mapping (`value_tN`, not set by prints started from qbdisplay before 0.6.3 or this Fluidd before build 16). Test plan in
  `docs/testing.md`. The README says to hold off.
- **"Timer too close" on `mcu`: fixed by a new toolhead cable.** It was most of 9 shutdowns in 5 days, also with
  Plus4 Grease uninstalled, with `mcu` alone resending (4208 / 30 bad in one print; `docs/plus4-notes.md`). With the
  new cable, a 247 min print (2026-12-13) finished with 0 resent / 0 bad on every board.
- **"Timer too close" on `U_1` during a Beacon contact calibration (once, 2026-12-23 17:03 UTC): a Python garbage
  collection in Klipper.** The log's `Reactor garbage collection:` line has a full (third number) collection starting
  1 ms after the first Z step of a contact probe was sent; klippy's Python side then sent nothing for 177 ms, and the
  second step went out 27 ms after it was due. Homing and probing moves are only sent about 0.1 s ahead (`DRIP_TIME`),
  so they can't absorb that; prints buffer more. No resends, host load 0.3, no USB drop, and the Box's
  `i2c_read_response` errors come after the shutdown. Bad timing, not hardware: power-cycle and retry; look for a fix
  if it repeats. `klipper_report.py` said "Nothing in Klipper's statistics"; it could compare that line with the send
  queue and name this.
- **Klipper quit 3 s after a finished Beacon calibration, losing it unsaved (once, 2026-12-23 17:45 UTC): most likely
  QIDI's `box_detect`.** That run had started without the Box (no `mcu_box1` in its Stats; a restart at 17:33:55, and the
  Box's Klipper came up on USB at 17:33:58). After `G29`, `G31` and `M104 S0` all heaters went off, a dwell ran, and the
  process ended with exit code 255 and no error in the log; systemd started it again. `box_detect.so` names
  `gcode:request_restart`, `dwell`, `wait_moves` and `error_exit`, and no other module we have (1.7.1's) asks for that
  exit. Not known: why it waited 11 minutes, idle spells included. So check that Klipper has `mcu mcu_box1` before
  calibrating, and send `SAVE_CONFIG` straight after the last step. **Again the same day (18:20 UTC), with the whole log:** the
  calibration saved at 18:04, and `SAVE_CONFIG`'s firmware restart started Klipper 2 s before the Box's Klipper was back
  on USB, so that run had no `mcu_box1`. A print started at 18:08 ran its whole start (contact, mesh, nozzle at
  340 °C) with no Beacon drop, then stopped itself at 18:19:43 with "Filament NOT present": without the Box, nothing had
  loaded. About 7 s after that print ended all heaters went off and Klipper quit the same way, so `box_detect` seems to
  hold its restart while a print runs. The new run found the Box, but stopped at "Can not update MCU 'U_1' config as it
  is shutdown", because that kind of restart doesn't reset the boards. Not known: what shut `U_1` down in the 12 s
  between. After any
  `SAVE_CONFIG` or `FIRMWARE_RESTART`, power-cycle and check for `mcu mcu_box1` before printing.
  0.17.0's `--box-check` (`grease/plus4_grease_box_check.py`) refuses such a print before anything heats; not on a
  printer yet.
- **"Lost communication with MCU 'beacon'" at the end of prints** (owner's printer, from 2026-12-09), a few seconds
  after `PRINT_END` parks and switches fans, heaters and motors off. Dec 9: Linux saw the Beacon leave USB for 0.7 s.
  Dec 13 (after the 247 min print): `Finished SD card print`, then `b'Got EOF when reading from device'` and the
  loss, so the Beacon's USB serial port closed: it left USB that time too. 2026-12-14 tests: a Box load and a Box
  unload (after the wipe) each dropped it (gone 0.6 s); `PRINT_END`, the end G-code's park, the trash position, the
  Box motor alone, the extruder driver and motor, and the 5015 (unplugged) didn't; the PPS-CF mount doesn't conduct.
  After rerouting the Beacon's own USB cable it took 4 load/unload cycles to drop. 2026-12-22: new Beacon cable,
  then the Box moved to the USB 3.0 port the Beacon had used (port 4-1, the RK3328's xHCI) and the Box started
  failing there (twice in 30 min, 0.9 s each, with the Box's second internal hub; the Box board didn't reboot),
  both times while the owner was loading or unloading, as with the Beacon there. Guess: that port's 5 V sags under
  load, resetting what it powers (the bus-powered Beacon; the Box's hubs, not its separately powered board). The
  USB log shows the swap from the Dec 14 02:26 boot (Beacon on the 2.0 port 2-1.2): the Beacon dropped there once
  at 02:38 with its old cable, and not since outside `FIRMWARE_RESTART`s. So both the old cable and the 3.0 port
  look bad. 2026-12-22: Box and Beacon (new cable) on the two USB 2.0 ports, the 3.0 port empty: 5 load/unload
  pairs clean, but the next print's start (2 min in, 00:18 UTC Dec 23) dropped the Beacon on the 2.0 port with
  the new cable (gone 0.6 s; the Box on the same onboard hub stayed). So neither port nor cable is the root: the
  Beacon resets. Next: the Beacon on a powered USB hub (its own 5 V; print start heats bed, chamber and hotend at
  once, the heaviest load), and a ground wire from the hotend to the frame for static; then Beacon support.
  2026-12-23: 0.4 mm TPU washers on both sides of the Beacon's screws (the screw heads touched the board); prints
  have run since (one canceled for a print fault, not a drop). Suspect static through the screws (PPS-CF may be
  dissipative beyond a meter's range; dry winter air; drops only while filament moved). Not confirmed until a
  print's end unload and more load/unload pairs pass. 2026-12-23, later: the toolhead (new plates and the owner's
  printed rear cover, PLA, with a 30 mm fan) catches on QIDI's chute plunger at the back: at X82.5 Y324 the plunger
  doesn't push out as it should, and sliding over to X95 it snaps free; the Beacon dropped at that snap (watched).
  Every drop was during a load or unload, and each goes through `MOVE_TO_TRASH`, so the snag's jolt (or a static
  discharge from it) was the main suspect. Then the owner's photos showed the chute scraper's top edge (shiny at the
  edges, looks like metal) level with the Beacon board's underside, almost no gap: the owner thinks it touches the
  board and shorts it. **Best lead so far:** it fits the chute-only drops, the 0.6 s resets, and new cables and ports
  not helping; it doesn't explain the Box's two drops on the 3.0 port. The TPU washers above the board lower it by
  0.4 mm, so they'd make it worse. The Beacon plug's four solder joints stick out below the board, over the scraper.
  The owner's scraper is the older one with two raised tabs; he trimmed them down and the photo shows a clear gap.
  Second-hand, not checked: QIDI's newer scraper is flat, so only older scrapers with this Beacon mount would hit.
  The day's last drop (16:25 UTC) was before the trim. After the trim, a 2 h PPS-CF print with bed,
  nozzle and chamber at their highest finished with no errors (owner's report, 2026-12-23), so a 5 V sag under heater
  load is unlikely too. Still to do: 10 load/unload pairs. After a drop, power-cycle: a `FIRMWARE_RESTART` can't reset
  boards Klipper hasn't connected to that run ("Failed automated reset of MCU 'mcu'"). The USB log's boot lines
  carry the clock from before the time sync (a boot at 23:57 logged as 03:17), so its times around a boot can't be
  trusted.
- **`--balanced-chamber` can stop the heater with the air below target** (owner's printer, ASA, 2026-12-23): the
  mean of GD32 x3 and `chamber_probe` read 66.2 °C (target 60, heater power 0) with the air thermistor at 54.8 °C
  (56.0 max all print) and GD32 at 70.1 (74.0 max); the toolhead chip runs ~15 °C over the air with an ASA hotend.
  The owner had the exhaust fan (P3) at 100 % to bring "chamber" down, which cooled the air further. Same weighting
  as the released opt-in. Owner wants an automatic exhaust vent (`--chamber-vent`, P3 by overshoot); it must follow
  the air (`chamber_probe`), not the mean, and the chamber reading itself needs rethinking first.
- **A `FIRMWARE_RESTART` can leave Klipper without the Box:** after the 11-28 restart `box.cfg` was QIDI's no-Box
  template with the Box on USB. Power-cycle instead; `klipper_report.py` should say so (it calls these resets
  "a power flicker or a reset").
- **`bed_mesh: Unknown profile [kamp]` at startup** on the owner's printer: the Beacon conversion's `G29` stores
  `profile_name = kamp` without saving the `kamp` mesh. Not Plus4 Grease's; the owner's fix is in the conversation.
- **Filament width sensor:** QIDI commented out Klipper's flow compensation. On TPU the reading follows the toolhead's Y
  position (the Box tube pulling the filament in the sensor), so an opt-in `--flow-comp` is on hold; if built, it needs
  averaging, a two-point drill-bit calibration, tight limits and flexibles left off. The width card (Fluidd build 15)
  hasn't been tried on a printer yet.
- **`GREASE_BOX_DRY` after a print:** QIDI can report `slot16` or `slot-1` with a Box's filament still in the toolhead
  (CharlyBrownFR, 2026-11-26), so from 0.15.1 filament at the toolhead counts as the Box's unless QIDI names another
  Box. Not tried on a printer yet; the owner's slicer unloads at print end, so his toolhead is empty afterwards.
- **Fluidd's tool-mapping dialog:** build 16 opened on the owner's printer and listed all four project filaments
  (QIDI's Moonraker has no per-tool use); build 17 reads the file's `; filament used [mm]` line with a range
  request, which worked there (one row for a one-PLA file), and a print started from it loaded the chosen slot.
  Not yet tried with a multi-color file.
- **Planned: Box slot controls in the new Fluidd (owner's request, 2026-12-10):** per-slot Advance and Retract buttons
  (chosen distance and speed) and a Respool mode (feed/retract, respool to a length or until the slot's
  `runout_button` clears, stop with deceleration, auto-stop if Fluidd stops checking in, refused while printing, while
  the Box is busy, or for the slot loaded to the toolhead). Primitive: Klipper's `FORCE_MOVE STEPPER="box_stepper
  slotN" DISTANCE= VELOCITY= ACCEL=` (stepper names confirmed on the owner's V2.1.1 printer; `docs/plus4-notes.md`).
  **Supervised 5 mm test done (2026-12-10, slot 3):** positive = feed into the Box towards the hub, negative = back out,
  the spool turns with it (geared), no errors. **Open blocker:** with `auto_read_rfid`, `auto_init_detect` and
  `auto_reload_detect` all 0 the Box still runs its insertion routine (feed to hub, back off, twice) when filament is
  pushed in, and `enable_box` 0 doesn't stop it either; `DISABLE_ALL_SENSOR` only touches print sensors. Most likely
  `box_stepper.so`'s slot-sensor callback, unconditional; the respool mode may have to work around it (stop with the
  filament just clear of the slot sensor, as BubblePRINTS does) rather than switch it off. The slot sensor's
  `runout_button` reads 0 with filament, 1 empty, so the routine likely fires on the 1-to-0 change; BubblePRINTS' donor
  filament holds the sensor at 0 while the spool's filament is threaded, so that change never happens (inferred). V2.1.1 still has
  `RUN_STEPPER`, `SLOT_PROMPT_MOVE`, `SLOT_UNLOAD` and the `slot/extruder_(un)load_length_N` names.
  The patch already carries Valve Oil's unused jog strings (`jog_in`, `jog_out`).
  Also wanted: an adjustable fast-feed length and speed for loading (for different tube lengths). QIDI's 1.7.1
  `box_stepper.so` has `slot_load_length_1..4` with `_speed`/`_accel`, `slot_unload_length_1(_speed/_accel)` and
  `extruder_(un)load_length_N(_speed/_accel)`, set nowhere in QIDI's stock configs, so built-in defaults. If V2.1.1
  reads them as config options (test: add one to a `[box_stepper slotN]` section; Klipper rejects unknown options),
  Plus4 Grease can set them, and Valve Oil's unused "Load/unload motion" panel strings in the patch fit the UI.
  Reference: BubblePRINTS' "QIDI Box Control V3.8" for the Plus 5 (handed over 2026-12-10). **2026-12-10: the author
  agreed in writing that its Box control code can go into Plus4 Grease under GPL-3.0, credited to BubblePRINTS**
  (his name for his CAD, 3D printing and software work; not BubbleTOOLS), respecting any third-party licences in it.
  0.16.0 landed it as `install --box-control` (`grease/plus4_grease_box.py`, Fluidd build 18), credited in `NOTICE.md`;
  0.16.1 runs on the owner's printer (Advance, Retract, Stop, the 4 s lease, the hub stop; `docs/testing.md`);
  respool to the filament end not yet tried. When more of it lands: credit BubblePRINTS in `NOTICE.md`, and check the parts it took from others (e.g. Valve Oil,
  QIDI) keep their own licences and credits. Manual moves are 50 mm
  `FORCE_MOVE` chunks (stepper `slotN` on the Plus 5); a Klipper module streams continuous respooling with a 4 s
  keepalive lease and 100 ms end-of-filament detection; modes block printing and QIDI's automatic loading
  (`auto_init_detect` 0, `RELOAD_ALL` wrapped). Author's lessons: **QIDI's automatic feed must be off first**, or the
  Box sees filament at the slot sensor and pulls it back (only unplugging stopped it); threading for respooling
  means opening the slot sensor with a donor filament from the top, pushing the filament to the winder wheels, turning
  the gear by hand 10-15 mm to the sensor, then winding until it just shows. Plus 5 defaults: positive = feed,
  respool 250 mm/s, prepare -350 mm at 100 mm/s. On the Plus 4 the sign matches (positive = feed).
- qbdisplay flicker fix: pull request #2 to CharlyBrownFR/qbdisplay-plus4, fixed and waiting for his pre-release test (not in qbdisplay 0.6.3).
