import os; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
import pandas as pd, glob, sys
src=os.environ.get('NQ15_RAW', '/tmp/nq15y')  # 원본 parquet 폴더
parts=[]
for f in sorted(glob.glob(f'{src}/nq_1min_20*.parquet')):
    d=pd.read_parquet(f)
    ts=pd.to_datetime(d.Date+' '+d.Time)
    parts.append(pd.DataFrame({'ts':ts,'open':d.Open,'high':d.High,'low':d.Low,'close':d.Close,'volume':d.Volume}))
raw=pd.concat(parts)
# 2012-02 x100 fix
m=(raw.ts>=pd.Timestamp('2012-02-05 18:00'))&(raw.ts<=pd.Timestamp('2012-02-10 16:14'))&(raw.close>20000)
raw.loc[m,['open','high','low','close']]/=100
raw['ts']=raw.ts.dt.tz_localize('America/New_York',ambiguous='NaT',nonexistent='NaT')
raw=raw.dropna(subset=['ts'])
cut=raw.ts.max()
r2=[]
for f in ('dev','oot'):
    d=pd.read_parquet(f'{src}/{f}.parquet',columns=['ts','open','high','low','close','volume'])
    r2.append(d[d.ts>cut])
allm=pd.concat([raw]+r2).drop_duplicates('ts').sort_values('ts')
allm['ts']=allm.ts.dt.tz_convert('Asia/Seoul').dt.tz_localize(None)
allm=allm.set_index('ts')
print(len(allm), allm.index.min(), allm.index.max(), 'raw cut', cut)
# scale check
med=allm.close.rolling(20000,center=True,min_periods=100).median()
print('scale outliers', ((allm.close/med-1).abs()>0.5).sum())
agg={'open':'first','high':'max','low':'min','close':'last','volume':'sum'}
for rule,name in (('1h','nq15_1h'),('5min','nq15_5m')):
    o=allm.resample(rule,label='left',closed='left').agg(agg).dropna(subset=['open'])
    o.index.name='time'; o.to_csv(f'{W}/{name}.csv',float_format='%.2f'); print(name,len(o))
# 백테스트용: 22·23시 5분봉만 남긴 파일(23:30 진입가·23:30~24:00 추적용)
d=pd.read_csv(f'{W}/nq15_5m.csv',parse_dates=['time']); d=d[d.time.dt.hour.isin([22,23])]
d.to_csv(f'{W}/nq15_5m_win.csv',index=False,float_format='%.2f')
