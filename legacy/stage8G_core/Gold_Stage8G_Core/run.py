"""JSON input CLI; explicit replay clock, never submits real orders."""
import argparse,json
from pathlib import Path
from core import Engine
p=argparse.ArgumentParser(); p.add_argument('--db',default='storage/paper.db'); p.add_argument('command',choices=['init','version','account','calendar','snapshot','signal','execute','mark','status','backup']); p.add_argument('input',nargs='?',help='JSON file of keyword arguments (backup: path)'); a=p.parse_args(); Path(a.db).parent.mkdir(parents=True,exist_ok=True); e=Engine(a.db)
try:
 if a.command=='init': result={'database':a.db,'mode':'offline paper'}
 elif a.command=='status': result={k:[dict(r) for r in e.db.execute('SELECT * FROM '+k)] for k in ('accounts','positions','orders','events','fills','nav','alerts')}
 elif a.command=='backup': e.backup(a.input); result={'backup':a.input}
 else: result=getattr(e,a.command)(**json.loads(Path(a.input).read_text(encoding='utf-8-sig')))
 print(json.dumps(result,ensure_ascii=False,indent=2))
finally: e.close()
