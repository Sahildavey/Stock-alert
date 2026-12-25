import json,re,time,datetime as dt,collections,urllib.parse as up
import yfinance as yf,pandas as pd
from screener import data,engine,holdings as h
U=json.load(open("data/universe.json"))["companies"]
P='ATLANTAELE BLS BSE CHOICEIN DIXON EMMVEE GODFRYPHLP GRSE HBLENGINE IKS JAINREC KALYANKJIL KARAMTARA LALITHAA RRKABEL SKYGOLD WAAREEENER'.split()
rows=[]; d=dt.date(2026,10,26)
while d<=dt.date(2026,12,24):
    e=min(d+dt.timedelta(days=4),dt.date(2026,12,24))
    try:
        x=json.loads(h._get("https://www.nseindia.com/api/corporate-announcements?"+up.urlencode({"index":"equities","from_date":f"{d:%d-%m-%Y}","to_date":f"{e:%d-%m-%Y}"}))); x=x if isinstance(x,list) else x.get("data",[])
        print("ANN",d,e,len(x)); rows+=x
    except Exception as ex: print("ANN ERR",d,type(ex).__name__,str(ex)[:150])
    d=e+dt.timedelta(days=1)
if rows: print("KEYS",json.dumps(rows[0])[:900])
live=re.compile(r"commenc\w* (?:of )?(?:the )?(?:commercial )?(?:production|operation)|commission(?:ed|ing)|commercial production|commercial operation",re.I)
plan=re.compile(r"capex|capital expenditure|capacity (?:expansion|addition|enhancement)|expansion of (?:existing )?capacity|new (?:manufacturing )?(?:plant|facility|unit)|greenfield|brownfield",re.I)
order=re.compile(r"(?:receiv|bag|award|secur)\w* .{0,60}(?:order|contract)|letter of (?:award|intent)",re.I)
txt=lambda r:f"{r.get('desc','')} | {r.get('attchmntText','')}"
C=collections.Counter(); hit=[]
for r in rows:
    if r.get("symbol") not in U: continue
    C["all"]+=1; t=txt(r)
    for n,p in(("live",live),("plan",plan),("order",order)):
        if p.search(t): C[n]+=1; hit.append((n,r))
print("COUNT",dict(C)); print("DESC",collections.Counter(r.get("desc") for r in rows if r.get("symbol") in U).most_common(45))
for n in("live","plan"):
    for r in [r for k,r in hit if k==n][:32]: print("HIT",n,r["symbol"],r.get("an_dt"),txt(r)[:330].replace("\n"," "))
for r in rows:
    if r.get("symbol") in P and not re.search("Trading Window|Newspaper|Certificate|Analysts|ESOP",r.get("desc","")): print("P17",r["symbol"],r.get("an_dt"),txt(r)[:260].replace("\n"," "))
for s in P[:8]:
    t=yf.Ticker(U[s]["ticker"])
    for f in("yearly","quarterly"):
        b=t.get_balance_sheet(pretty=False,freq=f); time.sleep(.4)
        for k in("ConstructionInProgress","GrossPPE","NetPPE"):
            if k in b.index: print("CWIP",s,f,k,[(str(i.date()),None if pd.isna(v) else round(v/1e7)) for i,v in b.loc[k].items()][:4])
