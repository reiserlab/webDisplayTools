# Web tools — release notes

Newest first. Each entry is one Production release (see `releases/` for the exact
candidate manifest: main commit + the PRs and their head SHAs).

## Arena Console v13 (2026-12-21) · Analog In calibration, Panels info, PWM on Digital IO 3/4, rig applied on change (LAB-390) · The Lyrical rehearsal jobs no longer gate a candidate or a release · G6_2x10_v2 draft for the arena 10-10 v2 board · Studio link: start-up gate, recovery, and block reads on macOS

<!-- #312 -->
- **Pattern and SD archive downloads use block reads on a Mac,** the same as in Studio.

## Arena Console v12 (2026-12-16) · Fetch firmware from reiserlab.org to avoid CORS-blocked redirect (#301) · Align comments, names and the telemetry request size with the firmware (LAB-360) · Digital IO 3/4 edge logging, controller load, active panel rows, analog-in wire layer (LAB-367) · Remote-control mode, run requests over ROS 2 or WebSocket

- Maintenance release (no user-visible notes).

## Pattern Icon Generator v1.5 (2026-10-13) · ISP time estimate ~5 s/panel, not ~20 s (#244) · Pattern Designer + Studio: partial-arena °/px and 3D/2D mapping, unmirrored icons, short SD-safe filenames, upload name checks (LAB-295) · First command after Connect no longer waits ~60 s behind the thumbnail download (LAB-298) · Console → Qwiic peripherals, rig peripherals:, live Console sliders, firmware-sized test display + color banks (LAB-214)

- Maintenance release (no user-visible notes).

## Arena Console v11 (2026-10-13) · ISP time estimate ~5 s/panel, not ~20 s (#244) · Pattern Designer + Studio: partial-arena °/px and 3D/2D mapping, unmirrored icons, short SD-safe filenames, upload name checks (LAB-295) · First command after Connect no longer waits ~60 s behind the thumbnail download (LAB-298) · Console → Qwiic peripherals, rig peripherals:, live Console sliders, firmware-sized test display + color banks (LAB-214)

<!-- #248 -->
- **Pattern downloads from the SD card arrive complete.** The same larger serial read buffer and 5 s stall limit as in Studio.

## G6 Panel Flash Programmer v0.4 (2026-09-30) · LAB-158 ports (Protocol ▾, ⚙ Settings, two-column Console) + visibility themes · Multi-color G6 panels V1 — Panel LEDs layout, ON color, per-bank preview (LAB-228) · Flasher + Studio picker: one production build from the published catalog; legacy images hashed, never default (panel-fw-v1.3.1)

<!-- #242 -->
- **The flasher now offers the panel firmware repo's published production build by default — one build, pre-selected.** Old development builds that used to sit at the top of the list (one of them installed a known frame-drop bug on new panels) are gone. A "Legacy" entry remains only for a replacement panel joining an arena that has not been reflashed yet, and is never pre-selected.
- **Each build shows its fingerprint**, the same number Arena Studio's panel inventory reports per panel, so you can tell at a glance whether an arena runs the build you are about to flash. If the catalog cannot be reached, the page asks you to choose explicitly instead of guessing.

## Arena Console v10 (2026-09-28) · Release tiers on the page; SD purge timeout

<!-- #228 -->
- **Same 2-minute wait for Purge;** the refresh-rate hint shows the current firmware defaults (GS16 400 Hz, GS2 1200 Hz).

