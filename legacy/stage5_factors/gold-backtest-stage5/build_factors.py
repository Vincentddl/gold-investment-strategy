from pathlib import Path
import pandas as pd
import numpy as np
import zipfile,re
R=Path('/mnt/data/round4b'); O=Path(__file__).parent
base=pd.read_csv('/mnt/data/gold-backtest/clean_factors.csv',parse_dates=['Date']).sort_values('Date')
# Quarterly revised vintage: conservative 60 calendar day release proxy.
g=pd.read_excel(R/'GDT Tables_Q326_EN.xlsx',sheet_name='Gold Balance',header=None)
rows=[]
for j,v in g.iloc[4].items():
 m=re.fullmatch(r"Q([1-4])'(\d{2})",str(v))
 if m: rows.append((pd.Period(f'20{m[2]}Q{m[1]}',freq='Q').end_time.normalize(),g.iloc[24,j],g.iloc[5,j]))
cb=pd.DataFrame(rows,columns=['period','cb_tonnes','supply_tonnes']).sort_values('period')
assert not cb.period.duplicated().any()
cb['cb_4q']=cb.cb_tonnes.rolling(4).sum();cb['cb_change_yoy']=cb.cb_4q.diff(4);cb['cb_supply_ratio']=cb.cb_4q/cb.supply_tonnes.rolling(4).sum();cb['available']=cb.period+pd.Timedelta(days=60)
# ETF: independent aggregate stock and sum of fund-level demand; blank is not assumed zero unless at least one fund reports.
f=R/'ETF_Flows_2026-11-03.xlsx'
h=pd.read_excel(f,'Holdings by month',header=None);d=pd.read_excel(f,'Demand by month',header=None)
assert h.iloc[5,5:].equals(d.iloc[5,5:]);assert h.iloc[6:,0].equals(d.iloc[6:,0])
etf=pd.DataFrame({'period':pd.to_datetime(h.iloc[6:,0],errors='coerce'),'etf_holdings':pd.to_numeric(h.iloc[6:,3],errors='coerce'),'etf_fund_demand':d.iloc[6:,5:].apply(pd.to_numeric,errors='coerce').sum(axis=1,min_count=1),'etf_reporting_funds':d.iloc[6:,5:].apply(pd.to_numeric,errors='coerce').count(axis=1)}).dropna(subset=['period']).sort_values('period')
etf['etf_stock_change']=etf.etf_holdings.diff();etf['etf_reconciliation']=etf.etf_fund_demand-etf.etf_stock_change
for n in [1,3,6]:etf[f'etf_flow_{n}m']=etf.etf_fund_demand.rolling(n).sum()
etf['etf_flow_ratio_3m']=etf.etf_flow_3m/etf.etf_holdings.shift(3);etf['etf_accel']=etf.etf_flow_3m.diff(3);etf['available']=etf.period+pd.Timedelta(days=15)
# CFTC: discard backfilled pre-publication history for rolling percentile; conservative 10-day lag, exclude known long publication disruption windows.
c=pd.read_csv(R/'cftc_gold_disaggregated_futures_only.csv',dtype={'cftc_contract_market_code':str});c=c[c.cftc_contract_market_code=='088691'].copy()
cot=pd.DataFrame({'period':pd.to_datetime(c.report_date_as_yyyy_mm_dd),'cot_long':c.m_money_positions_long_all,'cot_short':c.m_money_positions_short_all,'cot_oi':c.open_interest_all}).sort_values('period');cot=cot[cot.period>='2009-09-04'].copy();assert not cot.period.duplicated().any();cot['cot_net_ratio']=(cot.cot_long-cot.cot_short)/cot.cot_oi
# Mask known extended disruptions (2018-19 shutdown; 2023 cyber incident; 2025 shutdown), rather than assuming normal release.
for a,b in [('2018-12-18','2019-02-26'),('2023-01-24','2023-03-14'),('2025-09-30','2025-12-30')]:cot.loc[cot.period.between(a,b),'cot_net_ratio']=np.nan
cot['cot_percentile']=cot.cot_net_ratio.rolling(156,min_periods=130).apply(lambda x: np.mean(x[np.isfinite(x)]<=x[-1]) if np.isfinite(x[-1]) else np.nan,raw=True);cot['available']=cot.period+pd.Timedelta(days=10)
# FOMC events: retrospective research series, not claim of real-time availability.
with zipfile.ZipFile(R/'monetary-policy-surprises.zip') as z: mps=pd.read_csv(z.open('mps.csv'),parse_dates=['Date']);minutes=pd.read_csv(z.open('mps_minutes.csv'))
events=pd.read_excel(R/'USMPD.xlsx','Monetary Events');events['Date']=pd.to_datetime(events.Date);ev=events.merge(mps,on='Date',how='left',validate='one_to_one');ev['hawkish_surprise_bp']=ev.ME*100;ev['dovish_surprise_bp']=-ev.hawkish_surprise_bp;ev['available']=ev.Date+pd.offsets.BDay(1)
# MPT rate fields are basis points. Match same reference_start on the 20th previous observation day.
m=pd.read_excel(R/'mpt_histdata.xlsx','DATA');m['date']=pd.to_datetime(m.date);m['reference_start']=pd.to_datetime(m.reference_start)
fields=['Rate: mean','Rate: 25th percentile','Rate: 75th percentile','Prob: cut','Prob: hike'];m=m[m.field.isin(fields)];assert not m.duplicated(['date','reference_start','field']).any()
p=m.pivot(index=['date','reference_start','target_range'],columns='field',values='value').reset_index();p.columns.name=None
p['horizon_days']=(p.reference_start-p.date).dt.days;p['target_mid_bp']=p.target_range.str.extract(r'(\d+)bps\s*-\s*(\d+)bps').astype(float).mean(axis=1);p['easing_bp']=p.target_mid_bp-p['Rate: mean'];p['uncertainty_bp']=p['Rate: 75th percentile']-p['Rate: 25th percentile']
dates=pd.Series(sorted(p.date.unique()));mapping=pd.DataFrame({'date':dates,'prior_date':dates.shift(20)});p=p.merge(mapping,on='date',how='left');prior=p[['date','reference_start','Rate: mean']].rename(columns={'date':'prior_date','Rate: mean':'prior_mean_bp'});p=p.merge(prior,on=['prior_date','reference_start'],how='left',validate='many_to_one');p['policy_easing_change_bp']=p.prior_mean_bp-p['Rate: mean']
# Use a common 9-month target reference start, nearest within 180-365 days; no substitution of unmatched contracts.
q=p[p.horizon_days.between(180,365)].copy();q['distance']=(q.horizon_days-270).abs();q=q.sort_values(['date','distance','reference_start']).drop_duplicates('date').sort_values('date');q['available']=q.date+pd.offsets.BDay(2)
for name,frame in [('central_bank',cb),('etf',etf),('cot',cot),('fomc_events',ev),('mpt_contracts',p),('mpt_daily',q),('fomc_minutes',minutes)]:frame.to_csv(O/f'{name}.csv',index=False)
# As-of join; keep availability date and observation date for auditing; do not forward fill beyond age caps.
for name,frame,age,cols in [('cb',cb,150,['cb_tonnes','cb_4q','cb_change_yoy','cb_supply_ratio']),('etf',etf,60,['etf_holdings','etf_fund_demand','etf_stock_change','etf_flow_3m','etf_flow_6m','etf_flow_ratio_3m','etf_accel']),('cot',cot,21,['cot_net_ratio','cot_percentile']),('mpt',q.rename(columns={'date':'period'}),7,['easing_bp','policy_easing_change_bp','uncertainty_bp','Prob: cut','Prob: hike','horizon_days'])]:
 sub=frame[['period','available']+cols].rename(columns={'period':name+'_period','available':name+'_available'}).sort_values(name+'_available');base=pd.merge_asof(base,sub,left_on='Date',right_on=name+'_available',direction='backward',tolerance=pd.Timedelta(days=age));assert (base[name+'_available'].dropna()<=base.loc[base[name+'_available'].notna(),'Date']).all()
base.to_csv(O/'clean_factors_extended.csv',index=False)
cols=['cb_4q','cb_change_yoy','cb_supply_ratio','etf_flow_3m','etf_flow_ratio_3m','cot_net_ratio','cot_percentile','easing_bp','policy_easing_change_bp','uncertainty_bp'];audit=[]
for k in cols:
 a=base.loc[base[k].notna(),'Date'];audit.append([k,len(a),a.min(),a.max(),len(a)/len(base)])
pd.DataFrame(audit,columns=['factor','valid_days','first','last','coverage']).to_csv(O/'coverage.csv',index=False)
print(pd.read_csv(O/'coverage.csv').to_string(index=False));print('ETF reconciliation',etf.etf_reconciliation.describe());print('counts',len(cb),len(etf),len(cot),len(ev),len(p),len(q),len(base));print('MPT target missing',q.target_mid_bp.isna().sum());print('event overlap',ev.Date.between(base.Date.min(),base.Date.max()).sum());print('common',base[cols].dropna().shape)
