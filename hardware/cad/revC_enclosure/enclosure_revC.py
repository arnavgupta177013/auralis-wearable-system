"""
Auralis rev C wrist enclosure (parametric, CadQuery).

Board  : auralis_wearable_revC, 35 x 32 mm, 1.0 mm (from Edge.Cuts Gerber, outline X100-135 / Y100-132)
Battery: Li-Po marked 551240, measured 45.5 x 16.1 x 4.9 mm incl. protection board, stacked above the XIAO
Strap  : 22 mm watch rubber strap with spring bars; the opening between the lugs is 23 mm (LUG_GAP)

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
XIAO_H = 4.4         # XIAO incl. USB-C receptacle above carrier PCB (measured)
USB_H = 3.2          # USB-C receptacle height (nominal)
FOAM = 0.5
BAT = (45.5, 16.1, 4.9)   # measured, incl. protection board (that end is only 3.3 thick; it goes at -X)
BAT_SWELL = 0.5      # free height above the cell
BAT_CLEAR = 0.6
LID_T = 1.4
LIP_D, LIP_T = 2.0, 1.0   # lid lip depth / thickness
LIP_FIT = 0.15
LUG_GAP = 23.0            # opening between the strap lugs, for the 22 mm rubber strap
WIRE_Y = (8.9, 12.7)      # battery-wire lane under the PCB, from the -X bay to the BAT pads (clear in B_Cu)

Z_PCB_BOT = FLOOR + BOT_CLEAR                 # 3.0
Z_PCB_TOP = Z_PCB_BOT + PCB_T                 # 4.0
Z_USB = Z_PCB_TOP + XIAO_H - USB_H / 2        # receptacle centre
Z_BAT_BOT = Z_PCB_TOP + XIAO_H + FOAM         # 8.9
Z_BAT_TOP = Z_BAT_BOT + BAT[2]                # 13.8
H_BODY = Z_BAT_TOP + BAT_SWELL                    # case wall top (lid sits on it)

# cavity: PCB at x 0..35 pushed against the USB wall; extra room on -X for the cell
CAV_X0 = -(BAT[0] + 2 * BAT_CLEAR - (PCB_W + GAP))   # ~ -11.3
CAV_X1 = PCB_W + GAP
CAV_Y0, CAV_Y1 = -GAP, PCB_H + GAP
OX0, OX1 = CAV_X0 - WALL, CAV_X1 + WALL
OY0, OY1 = CAV_Y0 - WALL, CAV_Y1 + WALL
CX, CY = (OX0 + OX1) / 2, (OY0 + OY1) / 2
L_OUT, W_OUT = OX1 - OX0, OY1 - OY0

# lid fixing: two hooks into the USB-end wall, two M2 x 8 self-tapping screws into posts in the -X bay corners
POST_X1 = CAV_X0 + 4.8                                # post footprint: cavity corner -> here
POST_W = 4.8
LID_SCREWS = [(CAV_X0 + 2.2, CAV_Y0 + 2.2), (CAV_X0 + 2.2, CAV_Y1 - 2.2)]
PAD_T = 1.2                                           # lid is locally thicker over the posts
HEAD_D, HEAD_H = 4.4, 1.5                             # counterbore for an M2 pan head
# magnet variant (easy to open, for the bench): same hooks, a glued magnet pair in place of each screw
MAG_D, MAG_H = 4.6, 1.6                               # measured (sold as 5 x 2)
MAG_POCKET_D, MAG_POCKET_H = 4.9, 1.7                 # room for glue and FDM hole shrink
MAG_POST_W = 6.6
MAG_POS = [(CAV_X0 + MAG_POST_W / 2, CAV_Y0 + MAG_POST_W / 2), (CAV_X0 + MAG_POST_W / 2, CAV_Y1 - MAG_POST_W / 2)]
NOTCH = (9.0, 23.0, 1.0, 1.2)                         # fingernail notch: y0, y1, depth, height
HOOK_Y = [(3.0, 7.4), (24.6, 29.0)]                   # either side of the cell
HOOK_L = 1.0                                          # reach into the wall
HOOK_FIT = 0.15

def hook_prof(grow):
    """XZ profile of a hook; the top face slopes 45 deg so hook and slot both print without supports"""
    zt, zb, tip = H_BODY - 1.6 + grow, H_BODY - 3.6 - 2 * grow, CAV_X1 + HOOK_L + (0.1 if grow else -0.1)
    x0 = CAV_X1 - 0.4
    return [(x0, zt), (CAV_X1, zt), (tip, zt - (tip - CAV_X1)), (tip, zb), (x0, zb)]

def hook_solid(y0, y1, grow=0.0):
    side = 0.3 if grow else 0.0
    return (cq.Workplane("XZ").workplane(offset=y0 - side).polyline(hook_prof(grow)).close()
            .extrude(y1 - y0 + 2 * side))

def P(x, y):
    """board coords (top view, y down) -> model XY"""
    return (x, -y)

def rbox(x0, x1, y0, y1, z0, h, r):
    """rounded rectangle prism in board coords"""
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w = cq.Workplane("XY").workplane(offset=z0).center(*P(cx, cy)).rect(x1 - x0, y1 - y0).extrude(h)
    return w.edges("|Z").fillet(r) if r > 0 else w

# ---------------- magnet variant ----------------
def mag_pad_y(y, edge0, edge1):
    return (edge0, CAV_Y0 + MAG_POST_W) if y < PCB_H / 2 else (CAV_Y1 - MAG_POST_W, edge1)

def magnet_posts(body):
    top = H_BODY - PAD_T - 0.1
    for (x, y) in MAG_POS:
        y0, y1 = mag_pad_y(y, CAV_Y0 - 0.5, CAV_Y1 + 0.5)
        body = body.union(rbox(CAV_X0 - 0.5, CAV_X0 + MAG_POST_W, y0, y1, FLOOR, top - FLOOR, 1.5))
        body = body.cut(cq.Workplane("XY").workplane(offset=top - MAG_POCKET_H).center(*P(x, y))
                        .circle(MAG_POCKET_D / 2).extrude(H_BODY))
    y0, y1, dep, h = NOTCH
    return body.cut(rbox(OX0 - 1, OX0 + dep, y0, y1, H_BODY - h, h + 1, 0))

def magnet_pads(lid_, lx0, ly0, ly1):
    for (x, y) in MAG_POS:
        y0, y1 = mag_pad_y(y, ly0, ly1)
        lid_ = lid_.cut(rbox(lx0 - 1, CAV_X0 + MAG_POST_W + 0.3, y0 - (1 if y < PCB_H / 2 else 0.3),
                             y1 + (0.3 if y < PCB_H / 2 else 1), H_BODY - LIP_D - 1, LIP_D + 1, 0))
        lid_ = lid_.union(rbox(lx0, CAV_X0 + MAG_POST_W, y0, y1, H_BODY - PAD_T, PAD_T, 1.1))
        lid_ = lid_.cut(cq.Workplane("XY").workplane(offset=H_BODY - PAD_T).center(*P(x, y))
                        .circle(MAG_POCKET_D / 2).extrude(MAG_POCKET_H))
    return lid_

def magnets():
    """stand-ins, each seated against the bottom of its pocket"""
    top = H_BODY - PAD_T - 0.1
    m = None
    for (x, y) in MAG_POS:
        for z in (top - MAG_POCKET_H, H_BODY - PAD_T + MAG_POCKET_H - MAG_H):
            c = cq.Workplane("XY").workplane(offset=z).center(*P(x, y)).circle(MAG_D / 2).extrude(MAG_H)
            m = c if m is None else m.union(c)
    return m

# ---------------- case body ----------------
def case_body(fix="screw", gap=LUG_GAP):
    body = rbox(OX0, OX1, OY0, OY1, 0, H_BODY, R_OUT)
    body = body.edges("<Z").fillet(1.2)
    # strap lugs on both X ends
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
    ledge = ledge.cut(rbox(-0.1, 0.7, *WIRE_Y, FLOOR, BOT_CLEAR, 0))   # battery wires pass under the PCB edge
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
           .rect(10.0, 5.0).extrude(WALL + 1).edges("|X").fillet(1.6))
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

    # lid screw posts in the two -X corners (1.7 mm pilots); the PCB still has room to slide in past them
    if fix == "magnet":
        body = magnet_posts(body)
    for (x, y) in LID_SCREWS if fix == "screw" else []:
        y0, y1 = (CAV_Y0 - 0.5, CAV_Y0 + POST_W) if y < PCB_H / 2 else (CAV_Y1 - POST_W, CAV_Y1 + 0.5)
        body = body.union(rbox(CAV_X0 - 0.5, POST_X1, y0, y1, FLOOR, H_BODY - PAD_T - 0.1 - FLOOR, 1.5))
        body = body.cut(cq.Workplane("XY").workplane(offset=5.0).center(*P(x, y)).circle(0.85).extrude(H_BODY))
    # slots for the lid hooks in the USB-end wall
    for (y0, y1) in HOOK_Y:
        body = body.cut(hook_solid(y0, y1, HOOK_FIT))

    return body

# ---------------- lid ----------------
def lid(fix="screw"):
    plate = rbox(OX0, OX1, OY0, OY1, H_BODY, LID_T, R_OUT).faces(">Z").edges().fillet(0.8)
    lx0, lx1 = CAV_X0 + LIP_FIT, CAV_X1 - LIP_FIT
    ly0, ly1 = CAV_Y0 + LIP_FIT, CAV_Y1 - LIP_FIT
    lip = rbox(lx0, lx1, ly0, ly1, H_BODY - LIP_D, LIP_D, CAV_R).cut(
        rbox(lx0 + LIP_T, lx1 - LIP_T, ly0 + LIP_T, ly1 - LIP_T, H_BODY - LIP_D, LIP_D, 0.3))
    lip = lip.cut(rbox(lx0 - 1, lx0 + 3.0, ly0 + 2.5, ly1 - 2.5, H_BODY - LIP_D, LIP_D, 0))   # clear battery ends
    lip = lip.cut(rbox(lx1 - 3.0, lx1 + 1, ly0 + 2.5, ly1 - 2.5, H_BODY - LIP_D, LIP_D, 0))
    lid_ = plate.union(lip)
    for (y0, y1) in HOOK_Y:  # hooks on stubs beside the cell
        stub = rbox(lx1 - 2.0, lx1, y0, y1, H_BODY - 3.6, 3.6, 0)
        lid_ = lid_.union(stub).union(hook_solid(y0, y1).intersect(rbox(lx1 - 0.5, OX1, y0, y1, 0, 30, 0)))
    if fix == "magnet":
        lid_ = magnet_pads(lid_, lx0, ly0, ly1)
    for (x, y) in LID_SCREWS if fix == "screw" else []:
        top = y < PCB_H / 2
        y0, y1 = (ly0, CAV_Y0 + POST_W) if top else (CAV_Y1 - POST_W, ly1)
        lid_ = lid_.cut(rbox(lx0 - 1, POST_X1 + 0.3, y0 - (1 if top else 0.3), y1 + (0.3 if top else 1),
                             H_BODY - LIP_D - 1, LIP_D + 1, 0))          # no lip where the post is
        lid_ = lid_.union(rbox(lx0, POST_X1, y0, y1, H_BODY - PAD_T, PAD_T, 1.1))
        ax = cq.Workplane("XY").workplane(offset=0).center(*P(x, y))
        lid_ = lid_.cut(ax.circle(1.2).extrude(30))
        lid_ = lid_.cut(cq.Workplane("XY").workplane(offset=H_BODY + LID_T - HEAD_H).center(*P(x, y)).circle(HEAD_D / 2).extrude(5))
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
    xiao = rbox(14.0, 35.0, 7.1, 24.9, Z_PCB_TOP, XIAO_H - USB_H, 0).union(
        cq.Workplane("XY").workplane(offset=Z_PCB_TOP + XIAO_H - USB_H).center(*P(31.5, XIAO_Y)).rect(7.3, 8.9).extrude(USB_H))
    bat = rbox(CAV_X0 + BAT_CLEAR, CAV_X0 + BAT_CLEAR + BAT[0], XIAO_Y - BAT[1] / 2, XIAO_Y + BAT[1] / 2,
               Z_BAT_BOT, BAT[2], 0.5)
    ppg = cq.Workplane("XY").workplane(offset=Z_PCB_BOT - 1.55).center(*P(*PPG)).rect(3.3, 5.6).extrude(1.55)
    motor = cq.Workplane("XY").workplane(offset=Z_PCB_TOP + 0.2).center(*P(6.5, 18.0)).circle(5.0).extrude(2.7)
    # battery-wire envelope: down the -X bay, then under the PCB to the BAT pads
    wires = rbox(-5.0, BAT_PAD_X + 1.5, WIRE_Y[0] + 0.3, WIRE_Y[1] - 0.3, FLOOR + 0.1, BOT_CLEAR - 0.2, 0).union(
        rbox(-5.0, -2.0, WIRE_Y[0] + 0.3, WIRE_Y[1] - 0.3, FLOOR + 0.1, Z_BAT_BOT - FLOOR - 0.2, 0))
    return {"wires": wires, "pcb": pcb, "xiao": xiao, "battery": bat, "max30102": ppg, "motor": motor}

if __name__ == "__main__":
    parts = {"auralis_case_22mm": case_body(),
             "auralis_lid": lid(), "auralis_button": button_cap(),
             "auralis_magnet_case_22mm": case_body("magnet"),
             "auralis_magnet_lid": lid("magnet")}
    for n, s in parts.items():
        cq.exporters.export(s, os.path.join(OUT, n + ".stl"), tolerance=0.02, angularTolerance=0.1)
        cq.exporters.export(s, os.path.join(OUT, n + ".step"))
    d = dummies()
    asm = cq.Assembly()
    asm.add(parts["auralis_case_22mm"], name="case", color=cq.Color(0.32, 0.38, 0.48))
    asm.add(parts["auralis_lid"], name="lid", color=cq.Color(0.48, 0.54, 0.64, 0.6))
    for k, col in (("pcb", (0.1, 0.5, 0.25)), ("xiao", (0.6, 0.6, 0.65)), ("battery", (0.9, 0.7, 0.2)),
                   ("max30102", (0.5, 0.2, 0.8)), ("motor", (0.7, 0.7, 0.7)), ("wires", (0.8, 0.1, 0.1))):
        asm.add(d[k], name=k, color=cq.Color(*col))
    asm.save(os.path.join(OUT, "auralis_assembly_check.step"))
    for k, s in d.items():
        cq.exporters.export(s, os.path.join(OUT, "_dummy_" + k + ".stl"))
    info = dict(outer_mm=[round(L_OUT, 2), round(W_OUT, 2), round(H_BODY + LID_T, 2)],
                cavity_x=[round(CAV_X0, 2), CAV_X1], z_pcb_bottom=Z_PCB_BOT, z_usb_centre=Z_USB,
                z_battery=[Z_BAT_BOT, Z_BAT_TOP], strap_lug_gap=LUG_GAP)
    json.dump(info, open(os.path.join(OUT, "dims.json"), "w"), indent=1)
    print(info)
