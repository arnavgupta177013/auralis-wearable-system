"""
Auralis rev C wrist enclosure (parametric, CadQuery).

Board  : auralis_wearable_revC, 35 x 32 mm, 1.0 mm (from Edge.Cuts Gerber, outline X100-135 / Y100-132)
Battery: 551240 Li-Po (5.5 x 12 x 40 mm) stacked above the XIAO
Strap  : standard watch rubber strap with spring bars, 20 mm or 22 mm (two case variants)

Frame  : X = board x (mm from left board edge), Y = -(board y) so the model matches the KiCad top view,
         Z = 0 is the skin-contact face of the case. The strap runs along X.
Run    : python enclosure_revC.py  -> out/*.stl, out/*.step
"""
import os, json
import cadquery as cq

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
os.makedirs(OUT, exist_ok=True)

# ---------------- board data (from Gerbers) ----------------
PCB_W, PCB_H, PCB_T = 35.0, 32.0, 1.0
MOUNT_HOLES = [(21.6, 29.6), (32.5, 2.5)]          # NPTH 2.2 mm
ELECTRODES = [(6.5, 16.0), (24.5, 16.0)]            # 2 mm skin-side pads, 18 mm apart
PPG = (15.5, 16.0)                                  # MAX30102 OESIP-14 centre (bottom side)
LED = (6.2, 1.9)                                    # LED1 (top side)
SW1_X = 6.0                                         # MSK12C02 slide switch, lever at y=32 edge
SW2_X = 15.3                                        # right-angle tact switch, actuator at y=32 edge
LEAD_X = 27.5                                       # finger-EDA lead pads (22.75,25.5) / (27.75,29.0)
BAT_PAD_X = 25.8                                    # BAT+/BAT- wire pads on bottom, y=11.6
XIAO_Y = 16.0                                       # XIAO centre line (USB-C at x=35 edge)

# ---------------- key parameters ----------------
GAP = 0.4            # PCB-to-wall clearance (FDM)
WALL = 1.8
FLOOR = 1.2
R_OUT = 4.5          # outer corner radius
CAV_R = 1.2          # cavity corner radius (PCB has square corners)
BOT_CLEAR = 1.8      # floor top -> PCB bottom (tallest bottom part MAX30102 = 1.55)
XIAO_H = 4.2         # XIAO incl. USB-C receptacle above carrier PCB
FOAM = 0.5
BAT = (40.0, 12.0, 5.5)
BAT_CLEAR = 0.6
LID_T = 1.4
LIP_D, LIP_T = 2.0, 1.0   # lid lip depth / thickness
LIP_FIT = 0.15

Z_PCB_BOT = FLOOR + BOT_CLEAR                 # 3.0
Z_PCB_TOP = Z_PCB_BOT + PCB_T                 # 4.0
Z_USB = Z_PCB_TOP + 1.0 + 1.6                 # XIAO pcb 1.0 + half of 3.2 mm receptacle
Z_BAT_BOT = Z_PCB_TOP + XIAO_H + FOAM         # 8.7
Z_BAT_TOP = Z_BAT_BOT + BAT[2]                # 14.2
H_BODY = Z_BAT_TOP + 0.3                      # case wall top (lid sits on it)

# cavity: PCB at x 0..35 pushed against the USB wall; extra room on -X for the 40 mm cell
CAV_X0 = -(BAT[0] + 2 * BAT_CLEAR - (PCB_W + GAP))   # ~ -5.8
CAV_X1 = PCB_W + GAP
CAV_Y0, CAV_Y1 = -GAP, PCB_H + GAP
OX0, OX1 = CAV_X0 - WALL, CAV_X1 + WALL
OY0, OY1 = CAV_Y0 - WALL, CAV_Y1 + WALL
CX, CY = (OX0 + OX1) / 2, (OY0 + OY1) / 2
L_OUT, W_OUT = OX1 - OX0, OY1 - OY0

def P(x, y):
    """board coords (top view, y down) -> model XY"""
    return (x, -y)

def rbox(x0, x1, y0, y1, z0, h, r):
    """rounded rectangle prism in board coords"""
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w = cq.Workplane("XY").workplane(offset=z0).center(*P(cx, cy)).rect(x1 - x0, y1 - y0).extrude(h)
    return w.edges("|Z").fillet(r) if r > 0 else w

# ---------------- case body ----------------
def case_body(strap_w):
    body = rbox(OX0, OX1, OY0, OY1, 0, H_BODY, R_OUT)
    body = body.edges("<Z").fillet(1.2)
    # strap lugs on both X ends
    gap = strap_w + 0.4
    LUG_T, LUG_L, LUG_H = 3.0, 6.5, 7.0
    BAR_OFF, BAR_Z, BAR_D = 3.8, 3.6, 1.1
    for sx in (-1, 1):
        wall_x = OX1 if sx > 0 else OX0
        for sy in (-1, 1):
            yc = -CY + sy * (gap / 2 + LUG_T / 2)
            prof = (cq.Workplane("XZ").workplane(offset=-(yc + LUG_T / 2))
                    .moveTo(wall_x - sx * 3.0, 0.0)
                    .lineTo(wall_x + sx * (LUG_L - LUG_H / 2), 0.0)
                    .threePointArc((wall_x + sx * LUG_L, BAR_Z),
                                   (wall_x + sx * (LUG_L - 2.5), BAR_Z + 3.6))
                    .lineTo(wall_x - sx * 3.0, BAR_Z + 4.6).close().extrude(LUG_T))
            body = body.union(prof)
        bar = (cq.Workplane("XZ").workplane(offset=-(-CY + gap / 2 + LUG_T + 0.1))
               .center(wall_x + sx * BAR_OFF, BAR_Z).circle(BAR_D / 2).extrude(gap + 2 * LUG_T + 0.2))
        body = body.cut(bar)
    body = body.cut(rbox(CAV_X0, CAV_X1, CAV_Y0, CAV_Y1, FLOOR, H_BODY, CAV_R))

    # PCB support ledge around the cavity (0.6 mm under the board edge)
    ledge = rbox(CAV_X0, CAV_X1, CAV_Y0, CAV_Y1, FLOOR, BOT_CLEAR, CAV_R).cut(
        rbox(0.6, PCB_W - 0.6, 0.6, PCB_H - 0.6, FLOOR, BOT_CLEAR, 0.5))
    ledge = ledge.cut(rbox(CAV_X0, 0.0, CAV_Y0 + 2, CAV_Y1 - 2, FLOOR, BOT_CLEAR, 0))  # open under battery bay
    body = body.union(ledge)

    # M2 screw posts at the two mounting holes (1.7 mm pilot for M2 self-tapping screws)
    for (x, y) in MOUNT_HOLES:
        post = cq.Workplane("XY").workplane(offset=FLOOR).center(*P(x, y)).circle(2.1).extrude(BOT_CLEAR)
        body = body.union(post)
        body = body.cut(cq.Workplane("XY").workplane(offset=0.6).center(*P(x, y)).circle(0.85).extrude(H_BODY))

    # skin side: two electrode holes (5.8 mm 316L studs), PPG window
    for (x, y) in ELECTRODES:
        body = body.cut(cq.Workplane("XY").center(*P(x, y)).circle(3.05).extrude(FLOOR))
    body = body.cut(cq.Workplane("XY").center(*P(*PPG)).rect(4.4, 6.6).extrude(FLOOR).edges("|Z").fillet(0.8))

    # USB-C on the +X wall: plug opening + outside recess for the cable overmold
    usb = (cq.Workplane("YZ").workplane(offset=CAV_X1 - 0.5).center(-XIAO_Y, Z_USB)
           .rect(10.0, 4.4).extrude(WALL + 1).edges("|X").fillet(1.6))
    rec = (cq.Workplane("YZ").workplane(offset=OX1 - 0.8).center(-XIAO_Y, Z_USB)
           .rect(13.0, 7.0).extrude(2).edges("|X").fillet(2.5))
    body = body.cut(usb).cut(rec)

    # -Y wall (board y=32 edge): slide switch slot, button hole, finger-EDA lead hole
    def ywall_cut(x, z, w, h, fil):
        c = (cq.Workplane("XZ").workplane(offset=CAV_Y1 - 0.5).center(x, z)
             .rect(w, h).extrude(WALL + 1))
        return c.edges("|Y").fillet(fil) if fil else c
    body = body.cut(ywall_cut(SW1_X, Z_PCB_TOP + 0.9, 5.6, 2.4, 0.6))
    btn = (cq.Workplane("XZ").workplane(offset=CAV_Y1 - 0.5).center(SW2_X, Z_PCB_TOP + 1.75)
           .circle(1.4).extrude(WALL + 1))
    btn_cb = (cq.Workplane("XZ").workplane(offset=CAV_Y1 - 0.01).center(SW2_X, Z_PCB_TOP + 1.75)
              .circle(2.1).extrude(0.8))
    body = body.cut(btn).cut(btn_cb)
    lead = (cq.Workplane("XZ").workplane(offset=CAV_Y1 - 0.5).center(LEAD_X, Z_PCB_TOP + 1.8)
            .circle(1.6).extrude(WALL + 1))
    body = body.cut(lead)

    # battery-wire channel in the +Y wall (board y=0 side) next to the BAT pads
    body = body.cut(rbox(BAT_PAD_X - 1.6, BAT_PAD_X + 1.6, CAV_Y0 - 1.0, CAV_Y0 + 0.1, FLOOR, H_BODY, 0))

    # lid lip groove snap: shallow recess on inside of the long walls near the top
    for yy in (CAV_Y0, CAV_Y1):
        g = rbox(CX - 8, CX + 8, yy - 0.3, yy + 0.3, H_BODY - LIP_D + 0.6, 0.7, 0)
        body = body.cut(g)

    return body

# ---------------- lid ----------------
def lid():
    plate = rbox(OX0, OX1, OY0, OY1, H_BODY, LID_T, R_OUT).faces(">Z").edges().fillet(0.8)
    lx0, lx1 = CAV_X0 + LIP_FIT, CAV_X1 - LIP_FIT
    ly0, ly1 = CAV_Y0 + LIP_FIT, CAV_Y1 - LIP_FIT
    lip = rbox(lx0, lx1, ly0, ly1, H_BODY - LIP_D, LIP_D, CAV_R).cut(
        rbox(lx0 + LIP_T, lx1 - LIP_T, ly0 + LIP_T, ly1 - LIP_T, H_BODY - LIP_D, LIP_D, 0.3))
    lip = lip.cut(rbox(lx0 - 1, lx0 + 3.0, ly0 + 2.5, ly1 - 2.5, H_BODY - LIP_D, LIP_D, 0))   # clear battery ends
    lip = lip.cut(rbox(lx1 - 3.0, lx1 + 1, ly0 + 2.5, ly1 - 2.5, H_BODY - LIP_D, LIP_D, 0))
    lip = lip.cut(rbox(BAT_PAD_X - 1.8, BAT_PAD_X + 1.8, ly0 - 0.1, ly0 + LIP_T + 0.1, H_BODY - LIP_D, LIP_D, 0))  # wire channel
    lid_ = plate.union(lip)
    for yy in (ly0, ly1):    # snap bumps
        s = 1 if yy == ly0 else -1
        bump = rbox(CX - 7.5, CX + 7.5, yy - 0.25 if s > 0 else yy - 0.0, yy + 0.0 if s > 0 else yy + 0.25,
                    H_BODY - LIP_D + 0.7, 0.5, 0)
        lid_ = lid_.union(bump)
    # LED window (push a 1.75 mm clear/natural filament offcut through as a light pipe)
    lid_ = lid_.cut(cq.Workplane("XY").workplane(offset=H_BODY - LIP_D).center(*P(*LED)).circle(0.95).extrude(LID_T + LIP_D + 1))
    return lid_

# ---------------- button plunger ----------------
def button_cap():
    flange = cq.Workplane("XY").circle(1.9).extrude(0.7)
    stem = cq.Workplane("XY").workplane(offset=0.7).circle(1.15).extrude(WALL - 0.8 + 1.0)
    return flange.union(stem).faces(">Z").edges().fillet(0.4)

# ---------------- dummies for checking ----------------
def dummies():
    pcb = rbox(0, PCB_W, 0, PCB_H, Z_PCB_BOT, PCB_T, 0)
    for (x, y) in MOUNT_HOLES:
        pcb = pcb.cut(cq.Workplane("XY").workplane(offset=Z_PCB_BOT).center(*P(x, y)).circle(1.1).extrude(PCB_T))
    xiao = rbox(14.0, 35.0, 7.1, 24.9, Z_PCB_TOP, 1.0, 0).union(
        cq.Workplane("XY").workplane(offset=Z_PCB_TOP + 1.0).center(*P(31.5, XIAO_Y)).rect(7.3, 8.9).extrude(3.2))
    bat = rbox(CAV_X0 + BAT_CLEAR, CAV_X0 + BAT_CLEAR + BAT[0], XIAO_Y - BAT[1] / 2, XIAO_Y + BAT[1] / 2,
               Z_BAT_BOT, BAT[2], 0.5)
    ppg = cq.Workplane("XY").workplane(offset=Z_PCB_BOT - 1.55).center(*P(*PPG)).rect(3.3, 5.6).extrude(1.55)
    motor = cq.Workplane("XY").workplane(offset=Z_PCB_TOP + 0.2).center(*P(6.5, 18.0)).circle(5.0).extrude(2.7)
    return {"pcb": pcb, "xiao": xiao, "battery": bat, "max30102": ppg, "motor": motor}

if __name__ == "__main__":
    parts = {"auralis_case_20mm": case_body(20.0), "auralis_case_22mm": case_body(22.0),
             "auralis_lid": lid(), "auralis_button": button_cap()}
    for n, s in parts.items():
        cq.exporters.export(s, os.path.join(OUT, n + ".stl"), tolerance=0.02, angularTolerance=0.1)
        cq.exporters.export(s, os.path.join(OUT, n + ".step"))
    d = dummies()
    asm = cq.Assembly()
    asm.add(parts["auralis_case_22mm"], name="case", color=cq.Color(0.32, 0.38, 0.48))
    asm.add(parts["auralis_lid"], name="lid", color=cq.Color(0.48, 0.54, 0.64, 0.6))
    for k, col in (("pcb", (0.1, 0.5, 0.25)), ("xiao", (0.6, 0.6, 0.65)), ("battery", (0.9, 0.7, 0.2)),
                   ("max30102", (0.5, 0.2, 0.8)), ("motor", (0.7, 0.7, 0.7))):
        asm.add(d[k], name=k, color=cq.Color(*col))
    asm.save(os.path.join(OUT, "auralis_assembly_check.step"))
    for k, s in d.items():
        cq.exporters.export(s, os.path.join(OUT, "_dummy_" + k + ".stl"))
    info = dict(outer_mm=[round(L_OUT, 2), round(W_OUT, 2), round(H_BODY + LID_T, 2)],
                cavity_x=[round(CAV_X0, 2), CAV_X1], z_pcb_bottom=Z_PCB_BOT, z_usb_centre=Z_USB,
                z_battery=[Z_BAT_BOT, Z_BAT_TOP])
    json.dump(info, open(os.path.join(OUT, "dims.json"), "w"), indent=1)
    print(info)
