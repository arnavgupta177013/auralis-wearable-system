import os, trimesh, numpy as np, matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
OUT=os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','out')
L=lambda n: trimesh.load(os.path.join(OUT,n+'.stl'))
parts=[('auralis_case_22mm','#5b6b82'),('auralis_lid','#8ea0bb'),('_dummy_pcb','#1f8a4c'),('_dummy_xiao','#9aa0aa'),('_dummy_battery','#e0b030'),('_dummy_max30102','#8040c0'),('_dummy_motor','#c0c0c0'),('_dummy_wires','#c03030')]
ms=[(L(n),c) for n,c in parts]
fig,axs=plt.subplots(2,2,figsize=(15,10))
def sec(ax,origin,normal,title,proj):
    for m,c in ms:
        s=m.section(plane_origin=origin,plane_normal=normal)
        if s is None: continue
        for e in s.discrete:
            P=e[:,proj]; ax.fill(P[:,0],P[:,1],color=c,alpha=0.85,lw=0.4,ec='k')
    ax.set_aspect('equal'); ax.set_title(title); ax.grid(alpha=.3)
sec(axs[0,0],[0,-16,0],[0,1,0],'Section along strap (y=16): electrodes, PPG, USB-C',[0,2])
sec(axs[0,1],[6.0,0,0],[1,0,0],'Section x=6: slide-switch slot / motor',[1,2])
sec(axs[1,0],[0,0,2.0],[0,0,1],'Plan z=2.0 (under PCB): posts, ledge, holes',[0,1])
sec(axs[1,1],[0,0,6.6],[0,0,1],'Plan z=6.6: USB, button, lead hole, XIAO',[0,1])
plt.tight_layout(); plt.savefig(os.path.join(OUT,'fit_sections.png'),dpi=80)
