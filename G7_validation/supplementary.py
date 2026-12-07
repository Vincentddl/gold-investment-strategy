"""Run the supplied CDE scaffold unchanged and archive source audit evidence."""
from pathlib import Path
import argparse, hashlib, json, subprocess, sys
import pandas as pd

ROOT=Path(__file__).resolve().parent

def main():
    p=argparse.ArgumentParser();p.add_argument('--run-name',required=True);a=p.parse_args()
    if Path(a.run_name).name!=a.run_name:raise ValueError('single directory name required')
    out=ROOT/'outputs'/a.run_name
    dest=out/'cde_scaffold_inputs';dest.mkdir(exist_ok=False)
    for filename,source in [('XAUUSD','XAUUSD'),('USDCNY','USDCNY'),('Au9999','Au9999'),('518880_qfq','QFQ')]:
        df=pd.read_csv(out/'normalized'/(source+'.csv'));df.columns=['Date','Close'];df.to_csv(dest/(filename+'.csv'),index=False)
    cmd=[sys.executable,str(ROOT/'vendor/cde/compare.py'),'--input',str(dest),'--output',str(out/'cde_scaffold'),'--cutoff','2026-11-23']
    r=subprocess.run(cmd,capture_output=True,text=True)
    (out/'tests_cde_scaffold.log').write_text('COMMAND '+repr(cmd)+'\nEXIT '+str(r.returncode)+'\n'+r.stdout+'\n'+r.stderr,encoding='utf-8')
    if r.returncode:raise SystemExit(r.returncode)
    files=[]
    for folder in ('inputs/Gold_Stage8G_Hotfix','vendor/cde'):
        for f in sorted((ROOT/folder).glob('*')):
            if f.is_file():files.append(dict(file=str(f.relative_to(ROOT)),sha256=hashlib.sha256(f.read_bytes()).hexdigest()))
    (out/'source_hashes.json').write_text(json.dumps(files,ensure_ascii=False,indent=2),encoding='utf-8')
    frozen=json.loads((ROOT/'inputs/Gold_Stage8G_Hotfix/frozen_reference.json').read_text())
    previous=json.loads((ROOT/'vendor/cde/frozen_parameters.json').read_text())
    assert frozen==previous,'frozen parameter mismatch'
    metrics=pd.read_csv(out/'cde_scaffold/metrics.csv')
    (out/'cde_scaffold_status.json').write_text(json.dumps(dict(rows=len(metrics),
        status='SUPPLIED_SCAFFOLD_RERUN_NOT_MISSING_RESULTS_REPLICATION',frozen_parameters_identical=True,
        warning='Scaffold has its original date+7d FX lag. Main audit samples assumed FX availability at the bar close; this can differ by one day. No reference result files are available.'),indent=2),encoding='utf-8')
    print('CDE scaffold rerun:',len(metrics),'scenarios; frozen files identical')

if __name__=='__main__':main()
