from tempfile import TemporaryDirectory
from pathlib import Path
from core import Engine
from test_core import CFG,C1,C2,O,T,START
with TemporaryDirectory() as tmp:
 e=Engine(Path(tmp)/'demo.db'); e.version('CNY-demo',CFG); e.account('CNY_B','CNY-demo','518880',10000,START); e.calendar('518880',[C1,C2]); s=e.snapshot('518880',C1,O,5,'synthetic demo',O); o=e.signal('CNY_B',O,.7,[s],O); q=e.snapshot('518880',C2,T,5,'synthetic demo',T); print(e.execute(o,q,T)); print(e.mark('CNY_B',q,T)); e.close()
