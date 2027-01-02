"""Builds a fake /sys with realistic sensors; values can be varied over time."""
from pathlib import Path
import shutil
CH=[("hwmon0","nvme","nvme0",{"temp1":("Composite",41.8,82,85),"temp2":("Sensor 1",48.8,65261,None)},{}, "Samsung SSD 980 PRO 1TB"),
("hwmon1","k10temp","0000:00:18.3",{"temp1":("Tctl",58.2,None,None),"temp3":("Tccd1",54.0,None,None)},{},None),
("hwmon2","amdgpu","0000:0a:00.0",{"temp1":("edge",52,None,100),"temp2":("junction",61,None,110),"temp3":("mem",64,None,100)},{"fan1":(None,0)},None),
("hwmon3","nct6797","nct6775.656",{"temp1":("SYSTIN",36,None,None),"temp2":("CPUTIN",127.5,None,None),"temp3":("AUXTIN0",-60,None,None)},{"fan1":(None,0),"fan2":("CPU Fan",1180),"fan3":(None,742)},None),
("hwmon10","iwlwifi_1","phy0",{"temp1":(None,44,None,None)},{},None)]
def build(root):
    root=Path(root); shutil.rmtree(root,ignore_errors=True)
    for h,name,dev,temps,fans,model in CH:
        d=root/"devices"/dev; d.mkdir(parents=True); p=root/"class/hwmon"/h; p.mkdir(parents=True)
        (p/"device").symlink_to(d); (p/"name").write_text(name+"\n")
        if model:(d/"model").write_text(model+"  \n")
        for t,(l,v,m,c) in temps.items():
            (p/f"{t}_input").write_text(str(int(v*1000)))
            if l:(p/f"{t}_label").write_text(l+"\n")
            if m:(p/f"{t}_max").write_text(str(m*1000))
            if c:(p/f"{t}_crit").write_text(str(c*1000))
        for f,(l,r) in fans.items():
            (p/f"{f}_input").write_text(str(r))
            if l:(p/f"{f}_label").write_text(l)
    for n in ("eth0","virbr0"):
        (root/"class/net"/n/"statistics").mkdir(parents=True)
        for k in("rx","tx"):(root/"class/net"/n/"statistics"/f"{k}_bytes").write_text("1000")
    (root/"class/net/eth0/device").mkdir()
    b=root/"block/nvme0n1";(b/"device").mkdir(parents=True);(b/"stat").write_text("0 0 100 0 0 0 200 0 0 0 0")
    c=root/"class/drm/card0/device";c.mkdir(parents=True);(c/"gpu_busy_percent").write_text("23")
