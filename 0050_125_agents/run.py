import argparse,json,urllib.request,pathlib,datetime,math,os
P=pathlib.Path(__file__).parent

def stamp(s):
    d=datetime.datetime.fromisoformat(s.replace('Z','+00:00'))
    if d.tzinfo is None: raise ValueError('timezone required')
    return d

def ask(a,payload):
    body={'model':a.model,'temperature':a.temperature,'messages':[{'role':'system','content':(P/'system_prompt.md').read_text()},{'role':'user','content':json.dumps(payload,ensure_ascii=False)}]}
    req=urllib.request.Request(a.url.rstrip('/')+'/chat/completions',json.dumps(body).encode(),{'Content-Type':'application/json','Authorization':'Bearer '+os.getenv('API_KEY','local')})
    with urllib.request.urlopen(req,timeout=180) as r: raw=json.load(r)['choices'][0]['message']['content']
    d=json.loads(raw)
    for k in ['target_weight','confidence']:
        if type(d[k]) not in (int,float) or not 0<=d[k]<=1: raise ValueError(k)
    if d['forecast'] not in ['up','down','flat','uncertain']: raise ValueError('forecast')
    for k in ['fear','fomo','regret']:
        if type(d['emotion'][k]) not in (int,float) or not 0<=d['emotion'][k]<=1: raise ValueError(k)
    for k in ['reason','lesson']:
        if not isinstance(d[k],str): raise ValueError(k)
    if not isinstance(d['evidence_ids'],list) or not set(d['evidence_ids'])<= {x['id'] for x in payload['evidence']}: raise ValueError('evidence ids')
    if not isinstance(d['memory_dates'],list) or not set(d['memory_dates'])<= {x['date'] for x in payload['recent_memory']+payload['long_memory']['major_events']}: raise ValueError('memory dates')
    return d

def trade(c,q,price,w,buy,sell):
    nav=c+q*price; stock=q*price
    if w*nav>=stock:
        x=min(c/(1+buy),(w*nav-stock)/(1+w*buy)); return c-x*(1+buy),q+x/price,x*buy,x
    x=min(stock,(stock-w*nav)/(1-w*sell)); return c+x*(1-sell),q-x/price,x*sell,-x

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--model',default='local-model'); ap.add_argument('--url',default='http://localhost:11434/v1'); ap.add_argument('--data',required=True); ap.add_argument('--out',required=True); ap.add_argument('--profile',choices=list('ABCDE')); ap.add_argument('--mock',action='store_true'); ap.add_argument('--temperature',type=float,default=.4)
    for k,v in [('initial-weight',0),('buy-fee',.001425),('sell-fee',.002425)]: ap.add_argument('--'+k,type=float,default=v)
    a=ap.parse_args(); assert 0<=a.initial_weight<=1 and 0<=a.buy_fee<1 and 0<=a.sell_fee<1
    days=[json.loads(x) for x in pathlib.Path(a.data).read_text().splitlines() if x.strip()]; assert days
    assert all(days[i]['date']<days[i+1]['date'] for i in range(len(days)-1)); assert len({d['asset'] for d in days})==1
    for d in days:
        assert all(math.isfinite(d[k]) and d[k]>0 for k in ['open_price','close_price']); assert stamp(d['decision_at']).date().isoformat()==d['date']
        assert len({e['id'] for e in d['evidence']})==len(d['evidence'])
        assert all(stamp(e['published_at'])<=stamp(d['decision_at']) for e in d['evidence'])
    out=pathlib.Path(a.out); out.mkdir(parents=True,exist_ok=True)
    summary=[]
    for persona in json.loads((P/'agents.json').read_text()):
        if a.profile and persona['id']!=a.profile: continue
        cash=persona['initial_cash']; cap=persona['cap']; c,q,fee,_=trade(cash,0,days[0]['open_price'],min(a.initial_weight,cap),a.buy_fee,a.sell_fee); peak=cash; prev=cash; mem=[]; events=[]; hits=preds=trades=0; fees=fee
        with (out/f"{persona['agent_id']}.jsonl").open('w') as f:
            for d in days:
                price=d['open_price']; nav=c+q*price
                payload={'profile':{k:v for k,v in persona.items() if k not in ['agent_id','original_id','background_id','variant','note']},'date':d['date'],'decision_at':d['decision_at'],'asset':d['asset'],'open_price':price,'evidence':d['evidence'],'account':{'cash':c,'units':q,'nav':nav,'weight':q*price/nav,'cap':cap,'buy_fee':a.buy_fee,'sell_fee':a.sell_fee,'cumulative_return':nav/cash-1,'drawdown':nav/max(peak,nav)-1},'recent_memory':[compact(r) for r in mem[-5:]],'long_memory':{'hits':hits,'predictions':preds,'trades':trades,'peak':peak,'fees':fees,'major_events':events,'cumulative_return':nav/cash-1}}
                dec=mock(payload) if a.mock else ask(a,payload); w=min(cap,dec['target_weight']); c,q,fee,amount=trade(c,q,price,w,a.buy_fee,a.sell_fee); fees+=fee; trades+=abs(amount)>1e-8
                close=d['close_price']; end=c+q*close; peak=max(peak,end); direction='up' if close>price else 'down' if close<price else 'flat'
                if dec['forecast']!='uncertain': preds+=1; hits+=dec['forecast']==direction
                rec={'agent_id':persona['agent_id'],'date':d['date'],'decision':dec,'executed_target':w,'action':'buy' if amount>1e-8 else 'sell' if amount< -1e-8 else 'hold','trade_notional':amount,'fee':fee,'open_price':price,'close_price':close,'market_direction':direction,'cash':c,'units':q,'nav':end,'daily_return':end/prev-1,'cumulative_return':end/cash-1,'drawdown':end/peak-1,'evidence':d['evidence']}; prev=end; mem.append(rec);
                if abs(rec['daily_return'])>=.03 or abs(close/price-1)>=.03:
                    events.append(compact(rec)); events=events[-5:]
                f.write(json.dumps(rec,ensure_ascii=False)+'\n'); f.flush()
        summary.append({'agent_id':persona['agent_id'],'original_id':persona['original_id'],'background_id':persona['background_id'],'variant':persona['variant'],'group':persona['name'],'initial_cash':cash,'final_nav':end,'profit':end-cash,'return':end/cash-1,'fees':fees,'trades':trades,'max_drawdown':min(r['drawdown'] for r in mem)})
    import csv,statistics
    with (out/'summary.csv').open('w',encoding='utf-8-sig',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=list(summary[0])); wr.writeheader(); wr.writerows(summary)
    groups=[]
    for g in sorted({r['group'] for r in summary}):
        rr=[r for r in summary if r['group']==g]; groups.append({'group':g,'n':len(rr),'mean_return':statistics.mean(r['return'] for r in rr),'sd_return':statistics.stdev(r['return'] for r in rr) if len(rr)>1 else None,'total_profit':sum(r['profit'] for r in rr)})
    for g in sorted({r['group'] for r in summary}):
        for v in ['baseline','personalized']:
            rr=[r for r in summary if r['group']==g and r['variant']==v]
            if rr: groups.append({'group':g,'variant':v,'n':len(rr),'mean_return':statistics.mean(r['return'] for r in rr),'sd_return':statistics.stdev(r['return'] for r in rr) if len(rr)>1 else None,'total_profit':sum(r['profit'] for r in rr)})
    (out/'groups.json').write_text(json.dumps(groups,ensure_ascii=False,indent=2))

def compact(r):
    d=r['decision']
    return {'date':r['date'],'action':r['action'],'target':r['executed_target'],'daily_return':round(r['daily_return'],6),'cumulative_return':round(r['cumulative_return'],6),'market_direction':r['market_direction'],'forecast':d['forecast'],'confidence':d['confidence'],'emotion':d['emotion'],'reason':d['reason'][:100],'lesson':d['lesson'][:100]}

def mock(payload):
    return {'target_weight':min(.5,payload['account']['cap']),'forecast':'uncertain','confidence':0,'emotion':{'fear':0,'fomo':0,'regret':0},'evidence_ids':[],'memory_dates':[],'reason':'TEST ONLY','lesson':'TEST ONLY'}

if __name__=='__main__': main()
