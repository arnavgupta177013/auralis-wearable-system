import sys, os, importlib.util, re
HERE=os.path.dirname(os.path.abspath(__file__))
GERB=os.path.join(HERE,'..','..','..','pcb','manufacturing-exports','revC_gerbers')
sys.argv=['x']
spec=importlib.util.spec_from_file_location("e",os.path.join(HERE,'..','enclosure_revC.py')); e=importlib.util.module_from_spec(spec); spec.loader.exec_module(e)
import cadquery as cq
case=e.case_body(); lid=e.lid(); d=e.dummies()
def vol(a,b):
    try: return round(a.intersect(b).val().Volume(),3)
    except Exception as ex: return str(ex)[:40]
print("case valid", case.val().isValid(), "solids", len(case.solids().vals()), "vol", round(case.val().Volume()))
print("lid valid", lid.val().isValid(), len(lid.solids().vals()))
print("case∩lid", vol(case,lid))
for k,s in d.items(): print(k,"∩case",vol(s,case),"∩lid",vol(s,lid))
mc=e.case_body("magnet"); ml=e.lid("magnet"); d["magnets"]=e.magnets()
print("magnet version: valid", mc.val().isValid(), ml.val().isValid(), "solids", len(mc.solids().vals()), len(ml.solids().vals()), "case∩lid", vol(mc,ml))
for k,s in d.items(): print("  magnet version",k,"∩case",vol(s,mc),"∩lid",vol(s,ml))
print("  magnets ∩battery",vol(d["magnets"],d["battery"]),"∩wires",vol(d["magnets"],d["wires"]))
d.pop("magnets")
# bottom pads vs posts/ledge: pads under PCB must be > clearance from supports

exec(open(os.path.join(HERE,'gerber_flashes.py')).read().split("for fn in sys.argv")[0])
pads=flashes(os.path.join(GERB,'auralis_wearable_revC-B_Cu.gbl'))
bad=[]
for x,y,a in pads:
    if a and a[1]=='0.600000': continue
    for (mx,my) in e.MOUNT_HOLES:
        if ((x-mx)**2+(y-my)**2)**.5 < 2.1+0.4: bad.append(('post',x,y))
    if min(x,y,35-x,32-y) < 0.6+0.3: bad.append(('ledge',x,y))
print("pad conflicts:",bad)
for s in case.solids().vals():
    bb=s.BoundingBox(); print(round(s.Volume(),1), [round(v,1) for v in (bb.xmin,bb.xmax,bb.ymin,bb.ymax,bb.zmin,bb.zmax)])
i=d['pcb'].intersect(case)
for s in i.solids().vals():
    bb=s.BoundingBox(); print('pcb hit',round(s.Volume(),2), [round(v,1) for v in (bb.xmin,bb.xmax,bb.ymin,bb.ymax,bb.zmin,bb.zmax)])
