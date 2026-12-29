import re,sys
def flashes(fn):
    ap={};cur=None;x=y=0;out=[]
    for line in open(fn):
        m=re.match(r'%ADD(\d+)(\w+),([\d.X]+)',line)
        if m: ap[int(m.group(1))]=(m.group(2),m.group(3));continue
        m=re.match(r'%ADD(\d+)(\w+)\*',line)
        if m: ap[int(m.group(1))]=(m.group(2),'');continue
        for tok in re.findall(r'(?:X-?\d+)?(?:Y-?\d+)?D0?\d+\*',line):
            mx=re.search(r'X(-?\d+)',tok);my=re.search(r'Y(-?\d+)',tok);md=int(re.search(r'D0?(\d+)\*',tok).group(1))
            if mx:x=int(mx.group(1))/1e6
            if my:y=-int(my.group(1))/1e6
            if md>=10: cur=md
            elif md==3: out.append((round(x-100,3),round(y-100,3),ap.get(cur)))
    return out
for fn in sys.argv[1:]:
    print('==',fn)
    for f in flashes(fn): print(f)
