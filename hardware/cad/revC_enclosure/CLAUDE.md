# Auralis rev C enclosure: context for Claude Code

Parametric 3D-printable wrist case for the Auralis rev C PCB. Written in CadQuery. The old
`../enclosure.py` is the WROOM-era stage-2 case; leave it alone.

## Run (Windows, from this folder)
Use the local `.venv` (gitignored). Don't install these packages into the main Python: they pull in
numpy 2.x, which breaks its TensorFlow 2.12 (needs numpy < 1.24).
```
# first time only, if .venv is missing
python -m venv .venv
.venv/Scripts/python -m pip install cadquery trimesh shapely matplotlib networkx

.venv/Scripts/python enclosure_revC.py      # writes out/*.stl, out/*.step, out/dims.json, out/_dummy_*.stl
PYTHONIOENCODING=utf-8 .venv/Scripts/python tools/check_fit.py     # interference check: every "∩" line must be 0.0, "pad conflicts: []"
.venv/Scripts/python tools/sections.py      # out/fit_sections.png (4 cross-sections) to eyeball the fit
```
After any change to the geometry, rerun all three and look at fit_sections.png.

## Inputs (source of truth)
- Board: `../../pcb/manufacturing-exports/revC_gerbers/` (KiCad 10, 10 Dec 2026). 35 x 32 x 1.0 mm,
  outline X100-135 / Y100-132 in KiCad. `tools/gerber_flashes.py` lists pad positions in board mm
  (x from the left edge, y down from the top edge, top view).
- Positions taken from the Gerbers (board mm):
  - Mounting holes: NPTH 2.2 at (21.6, 29.6), (32.5, 2.5)
  - Skin side: electrode pads (6.5, 16) and (24.5, 16), 18 mm apart; MAX30102 OESIP-14 at (15.5, 16)
  - Finger-EDA lead pads: (22.75, 25.5), (27.75, 29.0). BAT+/BAT- wire pads on the bottom near (25.8, 11.6)
  - Top: XIAO ESP32-C3 x 14-35, y 7.1-24.9, USB-C at the x=35 edge (centre y=16); LED1 (6.2, 1.9)
  - SW1 MSK12C02 slide switch at x=6, and SW2 right-angle tact switch at x=15.3, both on the y=32 edge
- Battery: Li-Po marked 551240, measured 45.5 x 16.1 x 4.9 mm including the protection board (that end is
  3.3 mm thick). The label size is wrong for this cell; use the measured one. Stacked above the XIAO on
  0.5 mm foam, protection-board end over the empty -X bay
- Strap: Arnav has a 22 mm watch rubber strap with spring bars and only that size is used now. The opening between
  the lugs is 23.0 mm (`LUG_GAP`), at Arnav's request because the strap did not go in
- Electrodes: 5.8 mm 316L studs in 6.1 mm floor holes, each wired to its pad

## Model frame
X = board x, Y = -(board y) (the helper `P(x, y)` converts), Z = 0 is the skin face. The strap runs along X.
In CadQuery the "XZ" workplane normal is -Y, so `workplane(offset=k)` sits at y = -k. Two bugs early on
came from this: wall cuts on the wrong side and lugs on the wrong side.

## Current result
- `printed_v1/` is the version printed in Dec 2026 (44.8 mm long, sized for a 40 mm cell; the real cell does
  not fit). In that print the PCB fits and the electrode/PPG holes line up. The current version is not printed yet.
- Outer size 50.3 x 36.4 x 15.7 mm, plus 6.5 mm lugs at each end. Wall 1.8, floor 1.2, PCB clearance 0.4,
  lid lip clearance 0.15. The cavity corner radius is 1.2 because the PCB corners are square
  (anything over 1.36 hits them).
- PCB bottom at z=3.0 (1.8 mm of space for bottom parts; the tallest is the MAX30102 at 1.55 mm).
- Battery wires drop down the -X bay and run under the PCB (`WIRE_Y` lane, notched ledge) to the BAT pads.
  There is no wall channel any more.
- PCB support: a 0.6 mm ledge plus two posts with 1.7 mm pilot holes for M2 self-tapping screws.
- Lid fixing: two hooks (`HOOK_Y`) go into slots in the USB-end wall, and two M2 x 8 self-tapping screws
  (`LID_SCREWS`) go into posts in the -X bay corners, heads flush in counterbores. To close: tilt the USB end
  in, lower, screw. The v1 snap bumps only caught 0.1 mm and the lid came off; don't go back to them.
- Magnet variant (`fix="magnet"`, `out/auralis_magnet_*`): same hooks, but a glued pair of 4.6 x 1.6 mm magnets
  (measured, grade unknown) replaces each screw, plus a fingernail notch. For the bench; the screw version is
  for wearing. Magnet pull not measured. Cases and lids of the two versions don't mix.
- `out/unused_20mm/` holds the old 20 mm cases. They are no longer generated.
- The lid lip only locates the lid now. Its ends are cut back to clear the battery.
  1.9 mm LED hole for a filament light pipe.
- Prints in FDM PETG with no supports: case skin-face down, lid flat face down, button flange down.

## Known issue / open items
- **The USB-C port sits under one strap end** (the strap runs along X). Charging means taking that strap
  end off. Turning the strap 90 degrees would cover SW1/SW2 instead. The real fix is a PCB change
  (move USB, or the switches), or accept a quick-release strap.
- Measured: XIAO + USB-C height 4.4 mm (`XIAO_H`).
- Estimated, not measured: USB-C centre 2.8 mm above the carrier top (assumes a 3.2 mm receptacle; in the
  first print the port sat off-centre towards the lid, so the opening is now 5.0 mm tall); battery-wire
  diameter; how far SW2's actuator reaches past the board edge (the button plunger needs it within
  about 0.4 mm); SW1 lever height. Measure these on the assembled board and update the parameters.
- No separate NTC window. RT1 sits next to the right-hand electrode pad, so the stud is the thermal path.
- XIAO FPC antenna: planned to stick on the inside of the lid beside the cell.
- 3D view (private artifact, a copy, not the source): https://claude.ai/artifact/VRt3ggFpLDqbPXGYqx6fc1.
  It holds both 22 mm versions' STEP files, so re-import them there after a geometry change.
- Not yet checked: a print of the longer case and of the hook/screw lid, the 23 mm lug opening with the real
  strap (spring-bar reach into the 1.1 mm holes included), the FEA of the new lugs
  (`../../fea/lug_fea.py` was for the old lug shape).

## Owner preferences
Arnav works tersely and wants direct answers. Don't invent measurements: mark estimates as estimates.
Use the board's real Gerber data over memory.
