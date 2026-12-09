import sys, json, requests
import numpy as np, pandas as pd
sys.path.insert(0, "screener")
from dante import find_code, load_prices
from probe import realtime, news, krx_close
name = sys.argv[1]
code = find_code(name); print("CODE", name, code)
realtime(code); news(code); krx_close(code)
df = load_prices(code)
for n in (5,10,20,60,112,120,224,240):
    df[f"M{n}"] = df.Close.rolling(n).mean()
d = df.Close.diff(); up = d.clip(lower=0); dn = -d.clip(upper=0)
rs = up.ewm(alpha=1/14, adjust=False).mean()/dn.ewm(alpha=1/14, adjust=False).mean()
df["RSI"] = 100-100/(1+rs)
tp = (df.High+df.Low+df.Close)/3; mf = tp*df.Volume
pos = mf.where(tp>tp.shift(), 0).rolling(14).sum(); neg = mf.where(tp<tp.shift(), 0).rolling(14).sum()
df["MFI"] = 100-100/(1+pos/neg)
df["Amt(억)"] = (df.Close*df.Volume/1e8).round(1)
pd.set_option("display.width", 250); pd.set_option("display.max_columns", 30)
cols = ["Open","High","Low","Close","Volume","Amt(억)","RSI","MFI","M5","M20","M60","M112","M224"]
print(df[cols].tail(40).round(1).to_string())
last = df.iloc[-1]
print("MAs last:", {c: round(last[c],1) for c in df.columns if c.startswith("M") and c[1:].isdigit()})
for w in (60,120,250):
    s = df.tail(w); print(f"{w}d high {s.High.max()} ({s.High.idxmax().date()}) low {s.Low.min()} ({s.Low.idxmin().date()})")
s = df.tail(120); bins = np.linspace(s.Low.min(), s.High.max(), 21)
vp = pd.Series(0.0, index=range(20))
for _, r in s.iterrows():
    i = min(np.searchsorted(bins, (r.High+r.Low+r.Close)/3)-1, 19); vp[max(i,0)] += r.Volume
for i in range(20): print(f"VP {bins[i]:.0f}-{bins[i+1]:.0f}: {vp[i]/vp.sum()*100:.1f}%")
