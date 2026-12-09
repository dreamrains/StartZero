import shutil
from tempfile import mkdtemp
from pathlib import Path
from fixtures import PROJECT,BASE,RUN,dump
dest=RUN/"launcher"
(dest/".venv/Scripts").mkdir(parents=True,exist_ok=True)
shutil.copy2(PROJECT/"start.bat",dest)
shutil.copy2(PROJECT/".venv/Scripts/python.exe",dest/".venv/Scripts/python.exe")
shutil.copy2(PROJECT/".venv/pyvenv.cfg",dest/".venv")
(dest/"hooks").mkdir(exist_ok=True)
shutil.copy2(BASE/"web/static_host.py",dest/"hooks/sitecustomize.py")
profile=Path(mkdtemp(prefix="profile-",dir=dest))
shutil.copytree(RUN/"replay-v2/group/data",profile/"data_kratos/data")
dump(dest/"profile.json",{"profile":profile.name})
