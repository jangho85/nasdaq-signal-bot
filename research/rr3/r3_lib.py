import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'hold_longer'), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys
import run_lib as L
m=L.m; R=L.R; O=L.O; bot=m.bot
Y={"mode":None,"sl":None}
_sl=m.sl_pts_of
def sl_rec(atr):
    v=_sl(atr); Y["sl"]=v; return v
m.sl_pts_of=sl_rec
def gen_exit(bars,i0,side,entry,sl,pre,tp,trail):
    """trail=(act,dist,be) 창구 봉에서만 이동 또는 None. tp: 목표 pt 또는 None. 같은 봉 손절 먼저."""
    sg=1 if side=="LONG" else -1; st={"sl":sl,"peak":entry}
    tpx=entry+sg*tp if tp else None
    def hit(b):
        if sg==1 and b["low"]<=st["sl"]: return min(b["open"],st["sl"])-entry
        if sg==-1 and b["high"]>=st["sl"]: return entry-max(b["open"],st["sl"])
        if tpx is not None:
            if sg==1 and b["high"]>=tpx: return max(b["open"],tpx)-entry
            if sg==-1 and b["low"]<=tpx: return entry-min(b["open"],tpx)
        st["peak"]=max(st["peak"],b["high"]) if sg==1 else min(st["peak"],b["low"]); return None
    for b in pre or []:
        r=hit(b)
        if r is not None: return i0-1,r
    for i in range(i0,len(bars)):
        r=hit(bars[i])
        if r is not None: return i,r
        if trail and bars[i]["dt"].hour in (23,0):
            ns=bot.bitgak_protect_sl(side,entry,st["peak"],trail[0],trail[1],trail[2],5.0)
            if ns is not None: st["sl"]=max(st["sl"],ns) if sg==1 else min(st["sl"],ns)
    return len(bars)-1,(bars[-1]["close"]-entry)*sg
_re=L.run_exit  # G1 디스패치(추세형→빗각식, 그 외→원래)
_rb=m.run_exit_bitgak
def run_exit(bars,i0,side,entry,sl,fbp,pre=None,**kw):
    tp=3*Y["sl"]
    if Y["mode"]=="P1": return gen_exit(bars,i0,side,entry,sl,pre,tp,None)
    if Y["mode"]=="P2":
        if L.Q["pick"] in L.TREND: return gen_exit(bars,i0,side,entry,sl,pre,tp,(200.,100.,50.))
        kw["tp_pts"]=tp; return L._re(bars,i0,side,entry,sl,fbp,pre=pre,**kw)
    return _re(bars,i0,side,entry,sl,fbp,pre=pre,**kw)
def run_exit_bitgak(bars,i0,side,entry,sl,pre=None):
    tp=3*Y["sl"]
    if Y["mode"]=="P1": return gen_exit(bars,i0,side,entry,sl,pre,tp,None)
    if Y["mode"]=="P2": return gen_exit(bars,i0,side,entry,sl,pre,tp,(150.,70.,50.))
    return _rb(bars,i0,side,entry,sl,pre=pre)
m.run_exit=run_exit; m.run_exit_bitgak=run_exit_bitgak
def run(bars,lower,ctx,mode=None):
    Y["mode"]=mode
    return L.run(bars,lower,ctx,g1=(200.,100.,50.))
