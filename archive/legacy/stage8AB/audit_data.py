"""Check raw calendar, merged availability and independently normalized C NAV."""
from pathlib import Path
import sys, zipfile, pandas as pd
root=Path(sys.argv[1]) if len(sys.argv)>1 else Path('/mnt/data'); here=Path(__file__).parent
x=pd.read_csv(root/'gold-backtest-stage5/clean_factors_extended.csv',parse_dates=['Date']).set_index('Date')
rows=[]
def record(check,result): rows.append(dict(check=check,result=result))
with zipfile.ZipFile(root/'XAUUSD-Gold-Price-main.zip') as f:
 g=pd.read_csv(f.open(next(n for n in f.namelist() if n.endswith('XAU_1d_data.csv'))),sep=';');g.index=pd.DatetimeIndex(pd.to_datetime(g.Date)).normalize();g=g.sort_index().iloc[:-1].loc[x.index.min():x.index.max()];record('raw_rows_common_interval',len(g));record('clean_rows',len(x));record('missing_raw_sessions',len(g.index.difference(x.index)));record('duplicate_clean_dates',x.index.duplicated().sum());record('weekend_clean_dates',sum(x.index.dayofweek>=5))
for n in ['cb','etf','cot','mpt']:
 a=pd.to_datetime(x[n+'_available']);record(n+'_future_estimated_availability',sum(a>x.index));record(n+'_mapped_rows',a.notna().sum())
for n in ['DEXCHUS','FX_mark']:record(n+'_missing',x[n].isna().sum())
z=pd.read_csv(root/'gold-backtest-stage5D/nav.csv',parse_dates=['date'])
for c in ['USD','CNY']:
 s=z.query('currency==@c and model=="D1_CB"').set_index('date').overlay;l=pd.read_csv(here/f'ledger_{c}_C_legacy.csv',index_col=0,parse_dates=True);record(c+'_C_max_normalized_NAV_error',abs(l['return'].reindex(s.index).add(1).cumprod()-s).max())
pd.DataFrame(rows).to_csv(here/'data_checks.csv',index=False);print(pd.DataFrame(rows).to_string(index=False))
