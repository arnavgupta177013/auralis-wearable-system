Auralis rev C enclosure  (generated from auralis_wearable_revC Gerbers, 10 Dec 2026)

PRINT FILES (STL, mm)
  auralis_case_22mm.stl                            for the 22 mm strap, 23 mm opening between the lugs
  auralis_lid.stl                                  print flat face down
  auralis_magnet_case_22mm.stl + auralis_magnet_lid.stl   easy-open bench version, use as a pair
  auralis_button.stl                               plunger for SW2, flange down
STEP files are the same parts for Fusion/SolidWorks; auralis_assembly_check.step has dummy PCB/XIAO/cell.
Source: enclosure_revC.py (CadQuery). Change parameters at the top and run it to regenerate.

SIZE  50.3 x 36.4 x 15.7 mm (without lugs); lugs add 6.5 mm at each strap end, 23 mm apart.

PRINT SETTINGS (FDM, 0.4 nozzle): PETG preferred (PLA ok for demo), 0.16-0.2 mm layers,
  4 walls, 30 % infill, case printed skin-face down, no supports needed.
  Clearances are 0.4 mm around the PCB and 0.15 mm on the lid lip. If the lid is too tight, sand the lip or the hooks.

ASSEMBLY
  1. Two M2 x 5 self-tapping screws through the PCB mounting holes into the floor posts.
  2. Electrodes: 5.8 mm 316L studs push into the 6.1 mm floor holes; wire each stud to the 2 mm pad above it.
  3. PPG window (4.4 x 6.6 mm) is under the MAX30102; fill with clear epoxy/UV resin flush with the back, or leave open.
  4. Cell (45.5 x 16.1 x 4.9 mm) sits on 0.5 mm foam tape above the XIAO, protection-board end over the empty bay
     away from the USB. Battery wires drop down that bay and run under the PCB to the BAT pads, so solder and
     route them before screwing the PCB down. They need roughly 45 mm of length.
  5. Coin motor: stick to the PCB top at the left (no XIAO there), under the battery overhang.
  6. LED: push a short piece of clear/natural 1.75 mm filament through the 1.9 mm lid hole as a light pipe.
  7. XIAO antenna (U.FL FPC): stick it to the inside of the lid beside the cell.
  8. Fit the spring bars. Check that both tips sit in the lug holes, then pull the strap hard before wearing it. Tilt the lid's hooks into the slots at the USB end, lower it, then fasten the other end
     with two M2 x 8 self-tapping screws. Stop when snug: they thread straight into the plastic.
     Magnet version: before fitting anything else, epoxy one 4.6 x 1.6 mm magnet into each post and each lid pocket,
     flush or just below. Check that each pair attracts before gluing, and let the glue cure with the lid off.

ASSUMPTIONS TO CHECK (measure on the real board before printing the final copy)
  - USB-C centre 2.8 mm above the carrier top (XIAO + USB-C height measured at 4.4 mm).
  - SW1 slide lever and SW2 button reach the board's y=32 edge; the button plunger needs the tact actuator
    to sit within ~0.4 mm of the board edge.
  - Finger-EDA lead hole (3.2 mm) is on the switch side near the J8 pads.
