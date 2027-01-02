# Test patterns of the bring-up

Nine small pattern files for the SD card of an arena. The bring-up uses them to test the
display, and a person can use them to look at the LEDs. They are made by
`make_patterns.js` in this folder and are kept here, in `10-10/`:

- `10-10/card/` is what goes onto the SD card: the nine files, and `INDEX.txt`, their list
  in the form the controller firmware's card tool reads.
- `10-10/set.json` lists the files with size, checksum and what each shows.

```
node rig/bringup/patterns/make_patterns.js            # write the set (delete 10-10/ first)
node rig/bringup/patterns/make_patterns.js --out DIR  # write a copy into the new folder DIR
node rig/bringup/patterns/make_patterns.js --check    # compare the set here with a fresh one
```

## The files

| File | Frames | What it shows |
|---|---|---|
| `bringup_01_bank0.pat` | 1 | LED bank 0 of every panel. All other LEDs are off. |
| `bringup_02_bank1.pat` | 1 | LED bank 1 of every panel. |
| `bringup_03_bank2.pat` | 1 | LED bank 2 of every panel. |
| `bringup_04_bank3.pat` | 1 | LED bank 3 of every panel. |
| `bringup_05_all_banks.pat` | 1 | Every LED of every panel. |
| `bringup_06_bank_cycle_4f.pat` | 4 | Frame n lights bank n. One file to step through the LED types. |
| `bringup_07_levels_16f.pat` | 16 | Frame n has every LED at level n (0 to 15). Frame 0 is dark. |
| `bringup_08_ramp_move_20f.pat` | 20 | Vertical stripes that move from panel 1 toward panel 2. Each stripe is a ramp of the 16 levels; the bright edge leads. |
| `bringup_09_panel_map.pat` | 1 | Every panel shows its position number, and a square in its bottom left corner. |

All files have 16 levels. Lit LEDs are at level 15 unless the table says otherwise.

## Size: 4 rows of 10 panels

The controller of the 10-10 drives up to 4 rows of 10 panels. It plays a file that has the
10 columns and as many rows as it drives, or more: the rows it does not drive are skipped
(feature bit 17). It refuses a file with fewer rows. So a file of 4 rows plays whatever the
controller's active rows are, and one set serves every 10-10 arena. The cost is small: the
whole set is 374 kB.

## Brightness: range 3

The last byte of every panel block is a brightness range: 0 is full, each step halves the
light, 6 is 1/64. The files store range 3, one eighth of full: the middle of the scale. A
trial can name another range for a file, so there is one set and no option for the range: a
file name always means the same bytes.

Files written before 2026-12-21 store a duty in that byte. The controller refuses them
unless the trial names a range.

## Which LEDs light: banks, not colors

A panel has four LED banks of 100 LEDs each, in a 2 x 2 mosaic. Seen from the front, with
row 0 at the bottom of the panel:

```
row 1:   bank 0   bank 1
row 0:   bank 2   bank 3
         col 0    col 1
```

Which LED is on a bank is a property of the panel, so the files are named by bank.

| Bank | Four-color v0.4 | Four-color v0.5 | Green v0.3 | Red and IR v0.4r2 |
|---|---|---|---|---|
| 0 | violet | violet | green | red |
| 1 | blue | blue | green | IR |
| 2 | green | yellow | green | IR |
| 3 | yellow-orange | red | green | red |

Violet and blue are the same parts on v0.4 and v0.5. Banks 2 and 3 are not. An arena with
panels of both versions shows two colors in `bringup_03_bank2` and in `bringup_04_bank3`.

Where this comes from:

- The positions: `PanelColor.bankAt` in `js/panel-color.js`, the function of the pattern
  tools. It was measured on a four-color panel on 2026-09-29.
- The LEDs per bank: the parts lists of the panel hardware repository
  (`LED-Display_G6_Hardware_Panel`, `production/v0p4r0/bom.csv` and
  `production/v0p5r2/bom.csv`), its note "Four-color and Red+IR panel decisions", and
  `g6_02-led-mapping.md` of the `Modular-LED-Display` repository. For v0.5 the colors are
  named in the commit that added the board (violet, blue, yellow, red); bench reports call
  its bank 3 orange-red.

## Checks

`tests/test-rig-bringup-patterns.py` (part of `pixi run test`, no hardware) reads every file
with `rig/bringup/patfile.py` and compares what each one shows, LED by LED, with the table
above. `patfile.py` does not use the encoder: it has its own checksums and its own rule for
where an LED sits.

Not checked yet: the files have not played on a controller. Only a look at an arena shows
that each bank file lights the bank it names and that the panel numbers stand upright.
