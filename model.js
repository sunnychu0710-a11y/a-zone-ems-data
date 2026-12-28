// ---- 真實資料模型：2026-09-29 A 區總表＋7 計量單元（負載組日前預測）＋PV（香齡）；排程仍為簡化啟發式 ----
const N=96,DT=0.25,T=[...Array(N)].map((_,k)=>k/4);
const RD=window.__RD;
const SET=RD.set||{};const sv=k=>{const v=parseFloat(SET[k]);return isFinite(v)&&v>0?v:null};const sp=(k,d)=>{const v=parseFloat(SET[k]);return isFinite(v)&&v>=0?v:d};
const CFG={contract:sv('契約容量kW')||RD.contract||2560,pmax:sp('儲能功率kW',250),cap:sv('儲能容量kWh')||680,eta:sp('儲能單程效率%',95)/100,emin:sp('SOC下限%',10)/100,emax:sp('SOC上限%',90)/100,eend:sp('日末目標SOC%',50)/100,
 pv1:sp('PV1容量kWp',351.54),pv2:sp('PV2容量kWp',119),monthPeak:RD.monthPeak,monthPeak0:RD.monthPeak0??Math.max(RD.monthPeak||0,...(RD.hist||[]).filter(h=>h[0].slice(0,7)===RD.date.slice(0,7)).map(h=>h[3])),chNight:sp('離峰充電功率上限kW',150),dprice:sp('經常契約基本電費元每kW',236.2),
 ov1:sp('超約10%以內倍數',2),ov2:sp('超約超過10%倍數',3),s2soc:sp('規則式S2離峰充電目標SOC%',70)/100,guard:sp('規則式S2超約防護裕度kW',20),decay:sp('日內更新衰減係數',0.85),
 bmul:sp('基線倍數',1.08),alarm:sp('超約告警門檻%',95)/100,ovBand:sp('超約分界比例%',10)/100,hRe:sp('晚間回充開始時',22),e0:sp('日初SOC%',NaN)/100,date:RD.date,
 riskH:sp('超約風險預測視窗小時',2),riskMid:sp('風險等級中門檻%',10)/100,riskHigh:sp('風險等級高門檻%',30)/100,piCov:sp('預測區間涵蓋率%',80)/100,nearKW:sp('決策說明_接近契約裕度kW',80),histPrice:sp('歷史頁平均電價元每度',3.55),retain:sp('資料保存預設月數',6),
 cdeg:sp('電池老化成本元每kWh放電',2.3),lamP:sp('尖峰需量權重元每kW',10),lamB:sp('資電館超基線懲罰元每kWh',3),lamS:sp('滾動SOC偏離懲罰元每kWh',1),lamEnd:sp('日末SOC不足懲罰元每kWh',50),rtOn:sp('即時超約保護_1開0關',1),rtPct:sp('即時保護門檻_契約百分比',100),useP90:sp('P90尖峰預留_1開0關',1)};
// ---- 時間電價：依預測日判斷季節、平日／假日，建立 96 時段類別（0 離峰・1 半尖峰・2 尖峰）----
{const md=RD.date.slice(5),ss=(SET['夏月開始日']||'05-16').trim(),se=(SET['夏月結束日']||'10-15').trim();const sum=md>=ss&&md<=se;CFG.season=sum?'夏月':'非夏月';
 const g=(k,d)=>(SET[k]===undefined?d:SET[k]).trim();const pre=sum?'夏月_':'非夏月_';
 const rng=t=>t.split(/[;；,，\s]+/).filter(Boolean).map(x=>x.split(/[-–~～]/).map(Number)).filter(x=>x.length===2&&isFinite(x[0])&&isFinite(x[1]));
 const off=rng(g(pre+'離峰時段',sum?'0-9':'0-6;11-14')),pk=rng(g(pre+'尖峰時段',sum?'16-22':''));
 const wd=new Date(RD.date+'T00:00:00Z').getUTCDay(),hol=(RD.hol||[]).includes(RD.date);
 const allOff=((wd===0||hol)&&sp('週日與國定假日全日離峰',1)>0)||(wd===6&&sp('週六全日離峰',0)>0);
 const sat=wd===6&&!allOff,satR=rng(g(pre+'週六半尖峰時段',sum?'9-24':'6-11;14-24'));
 CFG.cat=[...Array(96)].map((_,k)=>{const h=k/4;if(allOff)return 0;if(sat)return satR.some(([a,b])=>h>=a&&h<b)?1:0;if(pk.some(([a,b])=>h>=a&&h<b))return 2;if(off.some(([a,b])=>h>=a&&h<b))return 0;return 1});
 CFG.price=[sp(pre+'離峰電價元每度',sum?2.53:2.32),sat?sp(pre+'週六半尖峰電價元每度',sum?2.60:2.41):sp(pre+'半尖峰電價元每度',sum?5.85:5.47),sp(pre+'尖峰電價元每度',9.39)];
 CFG.dprice=sp(pre+'經常契約基本電費元每kW',SET['經常契約基本電費元每kW']!==undefined?CFG.dprice:(sum?223.6:166.9));if(sat)CFG.dayType='週六';
 CFG.pOff=CFG.price[0];CFG.pMid=CFG.price[1];CFG.pPeak=CFG.cat.includes(2)?CFG.price[2]:CFG.price[1];
 const f=CFG.cat.findIndex(c=>c!==0);CFG.h1=f<0?24:f/4;CFG.dayType=allOff?'假日全日離峰':(CFG.dayType||'');
 CFG.rangeTxt=[0,1,2].map(c=>{const r=[];let a=-1;for(let k=0;k<=96;k++){const on=k<96&&CFG.cat[k]===c;if(on&&a<0)a=k;if(!on&&a>=0){r.push(`${a/4}–${k/4}`);a=-1}}return r.join('、')||'無'})}
if(!isFinite(CFG.e0))CFG.e0=CFG.eend;
const PRICE=h=>CFG.price[CFG.cat[Math.min(95,Math.floor(h*4+1e-6))]]; // 元/kWh（settings.csv 可改）
const TOU=h=>['離峰','半尖峰','尖峰'][CFG.cat[Math.min(95,Math.floor(h*4+1e-6))]];
const g=(x,m,s)=>Math.exp(-(((x-m)/s)**2));
function rnd(seed){let s=seed;return()=>((s=s*16807%2147483647)-1)/2147483646}
const ss=(x,a,b)=>{const t=Math.min(1,Math.max(0,(x-a)/(b-a)));return t*t*(3-2*t)};
const sum=a=>a.reduce((s,x)=>s+x,0);
const add=(...a)=>a[0].map((_,k)=>sum(a.map(x=>x[k])));
const U=RD.U;
// 7 個顯示單元（A01 總表下）：UNITS[0] 固定為資電館（PV1、ESS 所在）
const UNITS=[
 {id:'zx',name:'資電館',vcb:'VCB6',meter:'A39',src:U.itee},
 {id:'ry',name:'人言大樓',vcb:'VCB1',meter:'A23',src:U.renyan},
 {id:'zq',name:'忠勤樓',vcb:'VCB2',meter:'A07',src:U.zhongqin},
 {id:'ot',name:'其他負載',vcb:'VCB2',meter:'A01−7表',src:U.other},
 {id:'x1',name:'行政一館',vcb:'VCB3',meter:'A03',src:U.admin1},
 {id:'xg',name:'行政二館・工學',vcb:'VCB3',meter:'A02+A36',src:{fc:add(U.admin2.fc,U.eng.fc),act:add(U.admin2.act,U.eng.act),typ:add(U.admin2.typ,U.eng.typ)}},
 {id:'jn',name:'紀念館',vcb:'VCB5',meter:'A40',src:U.memorial}];
for(const u of UNITS){u.fc=u.src.fc;u.act=u.src.act;u.typ=u.src.typ;u.baseline=sv(u.name+'_基線kW')||Math.round(Math.max(...u.typ)*CFG.bmul/5)*5;u.peak=Math.max(...u.typ)}
CFG.base0=UNITS[0].baseline;
// 不共享：各棟（各電表）各自契約；settings.csv「<名稱>_契約kW」
const MET=[['itee','資電館',290],['renyan','人言大樓',490],['zhongqin','忠勤樓',385],['admin1','行政一館',80],['admin2','行政二館',110],['eng','工學館',225],['memorial','紀念館',105],['other','其他負載',620]];
CFG.ccU=Object.fromEntries(MET.map(([u,nm,d])=>[u,sv(nm+'_契約kW')||d]));CFG.ccSum=sum(Object.values(CFG.ccU));CFG.mpU=RD.monthPeakU||{};
{const [y,m]=RD.date.split('-').map(Number);CFG.ndays=new Date(Date.UTC(y,m,0)).getUTCDate()}
const LOAD={fc:RD.Lfc,act:T.map((_,k)=>sum(UNITS.map(u=>u.act[k]))),typ:T.map((_,k)=>sum(UNITS.map(u=>u.typ[k]))),lo:RD.Llo,hi:RD.Lhi};
const PV={fc1:RD.pv.fc1,fc2:RD.pv.fc2,act1:RD.pv.act1,act2:RD.pv.act2};
PV.fc=add(PV.fc1,PV.fc2);PV.act=add(PV.act1,PV.act2);PV.lo=add(RD.pv.lo1,RD.pv.lo2);PV.hi=add(RD.pv.hi1,RD.pv.hi2);
// 日內更新預測（式 3：誤差持續性修正）
function updated(k,fc,act,ratio){const out=fc.slice();if(k<1)return out;const e=ratio?act[k-1]/Math.max(fc[k-1],1):act[k-1]-fc[k-1];
  for(let j=k;j<N;j++){const w=CFG.decay**(j-k+1);out[j]=ratio?fc[j]*(1+(e-1)*w):fc[j]+e*w}return out}
// 啟發式排程（代替 MILP 之示意求解器）：削峰到 L、尖峰時段均分放電、離峰充電、末端 50%
function plan(k0,E0,net,cap,floor,chLim){ // net: 長度 N 陣列（k0 之前忽略）; cap: 每時段放電上限（不共享時）
  const C=CFG.cap,Emin=CFG.emin*C,Emax=CFG.emax*C,P=CFG.pmax,eta=CFG.eta;
  const pc=k=>Math.min(P,cap?cap[k]:P);const room=(k,L)=>Math.max(0,(chLim??L)-net[k]);
  function run(L,arb){let E=E0;const p=Array(N).fill(0);let ok=true;
    for(let k=k0;k<N;k++){const h=T[k];let q=0;
      if(net[k]>L&&h<CFG.hRe){q=Math.min(pc(k),net[k]-L);if(E-q*DT/eta<Emin-1e-6){q=Math.max(0,(E-Emin)*eta/DT);ok=false}}
      else if(h<CFG.h1-1){q=-Math.min(CFG.chNight,(Emax-E)/eta/DT,room(k,L))}
      else if(CFG.cat[k]===2&&h<CFG.hRe&&arb>0){q=Math.min(arb,pc(k),net[k],(E-Emin)*eta/DT)}
      else if(h>=CFG.hRe){const need=CFG.eend*C-E;const left=(N-k)*DT;q=-Math.min(CFG.chNight,Math.max(0,need/eta/left),room(k,L))}
      if(q>0)E-=q*DT/eta;else E-=q*DT*eta;p[k]=q}
    return{p,ok,E}}
  let lo=floor??CFG.monthPeak,hi=Math.max(...net.slice(k0),lo);
  if(run(lo,0).ok)hi=lo;else{for(let i=0;i<30;i++){const m=(lo+hi)/2;if(run(m,0).ok)hi=m;else lo=m}}
  const L=hi;
  // 尖峰時段額外能量（套利）：二分搜尋均分放電功率，使 22 時前 SOC 不低於可回充量
  let a0=0,a1=P;for(let i=0;i<20;i++){const m=(a0+a1)/2;const R=run(L,m);if(R.ok&&R.E>=CFG.eend*C-1)a0=m;else a1=m}
  const R=run(L,a0);return{p:R.p,L}
}
// ---- 線性規劃排程（HiGHS，於瀏覽器內求解）：日前式(7)(8)、滾動式(9) ----
function lpPlan(o){ // o: {k0,E0,Lf,PVf,spread,Lx,pv1x,Eref,lamS,eEnd,floor,local}
  const H=N-o.k0,C=CFG.cap,Emin=CFG.emin*C,Emax=CFG.emax*C,P=CFG.pmax,eta=CFG.eta,f=x=>(+x).toFixed(6);
  const obj=[],st=[],bd=[];let r=0;const J=j=>j+o.k0;
  for(let j=0;j<H;j++){const k=J(j);
    obj.push(`${f(PRICE(T[k])*DT)} g${j}`,`${f(CFG.cdeg*DT)} d${j}`,`${f(CFG.lamB*DT)} b${j}`);
    if(o.Eref)obj.push(`${f(o.lamS)} up${j}`,`${f(o.lamS)} um${j}`);
    const net=o.Lf[k]-o.PVf[k];
    st.push(`r${r++}: g${j} - c${j} + d${j} - u${j} = ${f(net)}`);
    st.push(`r${r++}: E${j} - ${f(eta*DT)} c${j} + ${f(DT/eta)} d${j}${j?` - E${j-1}`:''} = ${f(j?0:o.E0)}`);
    st.push(`r${r++}: K - g${j} >= ${f(o.spread?o.spread[k]:0)}`);
    st.push(`r${r++}: c${j} - d${j} - b${j} <= ${f(CFG.base0-(o.Lx[k]-o.pv1x[k]))}`);
    if(o.Eref)st.push(`r${r++}: E${j} - up${j} + um${j} = ${f(o.Eref[k])}`);
    if(o.local)st.push(`r${r++}: d${j} - c${j} <= ${f(Math.max(0,o.Lx[k]-o.pv1x[k]))}`);
    bd.push(`0 <= c${j} <= ${f(P)}`,`0 <= d${j} <= ${f(P)}`,`${f(Emin)} <= E${j} <= ${f(Emax)}`,`0 <= u${j} <= ${f(Math.max(0,o.PVf[k]))}`)}
  obj.push(`${f(CFG.lamP)} K`,`${f(CFG.dprice*CFG.ov1)} o1`,`${f(CFG.dprice*CFG.ov2)} o2`,`${f(CFG.lamEnd)} es`);
  st.push(`r${r++}: o1 + o2 - K >= ${f(-(o.cc??CFG.contract))}`);
  st.push(`r${r++}: E${H-1} + es >= ${f(Math.min(Emax,o.eEnd))}`);
  bd.push(`K >= ${f(o.floor)}`,`0 <= o1 <= ${f((o.cc??CFG.contract)*CFG.ovBand)}`);
  const lp=`Minimize\n obj: ${obj.join(' + ')}\nSubject To\n ${st.join('\n ')}\nBounds\n ${bd.join('\n ')}\nEnd`;
  const s=window.__HS.solve(lp);if(!/Optimal/.test(s.Status))return null;
  const v=nm=>s.Columns[nm]?s.Columns[nm].Primal:0;const p=Array(N).fill(0),E=Array(N).fill(NaN);
  for(let j=0;j<H;j++){p[J(j)]=v('d'+j)-v('c'+j);E[J(j)]=v('E'+j)}
  return{p,E,L:v('K'),obj:s.ObjectiveValue}}
function socTraj(E0,p,from=0){const s=[];let E=E0;for(let k=0;k<N;k++){if(k>=from){const q=p[k];E-= q>0?q*DT/CFG.eta:q*DT*CFG.eta}s.push(E/CFG.cap*100)}return s}
function settle(name,pfun,opt={}){ // 閉環結算（以實際值）
  const C=CFG.cap;let E=CFG.e0*C;const res={name,p:[],soc:[],pcc:[],pv:[],plans:[],fcL:[],fcP:[]};
  for(let k=0;k<N;k++){
    const pvUse=opt.noPV?0:PV.act[k];
    let q=pfun(k,E,res);
    if(opt.rt&&CFG.rtOn>0){const th=CFG.contract*CFG.rtPct/100,pre=LOAD.act[k]-pvUse-q;if(pre>th)q+=pre-th} // 即時超約保護：看當格實測，快超過門檻就停充／加大放電
    const capk=opt.local?Math.max(0,UNITS[0].act[k]-PV.act1[k]):1e9;
    q=Math.min(q,capk,CFG.pmax);q=Math.max(q,-CFG.pmax);
    if(q>0)q=Math.min(q,(E-CFG.emin*C)*CFG.eta/DT);else q=Math.max(q,-(CFG.emax*C-E)/CFG.eta/DT);
    let pcc=LOAD.act[k]-pvUse-q;if(pcc<0){q+=pcc;pcc=0}
    E-= q>0?q*DT/CFG.eta:q*DT*CFG.eta;
    res.p.push(q);res.soc.push(E/C*100);res.pcc.push(pcc);res.pv.push(pvUse)}
  const r=res;r.peak=Math.max(...r.pcc);r.energy=sum(r.pcc)*DT;
  r.ecost=sum(r.pcc.map((v,k)=>v*DT*PRICE(T[k])));r.basic=CFG.contract*CFG.dprice/CFG.ndays;r.cost=r.ecost+r.basic;
  r.over=r.pcc.filter(v=>v>CFG.contract).length;r.overKW=Math.max(0,r.peak-CFG.contract);
  const ovf=pk=>{const x=Math.max(0,pk-CFG.contract);return Math.min(x,CFG.contract*CFG.ovBand)*CFG.dprice*CFG.ov1+Math.max(0,x-CFG.contract*CFG.ovBand)*CFG.dprice*CFG.ov2};const mp0=(opt.noPV?CFG.monthPeak0:CFG.monthPeak)||0; /* S0 沒有光電：當月最高需量用總表原值，不扣光電 */ r.surcharge=ovf(Math.max(r.peak,mp0))-ovf(mp0);r.degr=sum(r.p.map(v=>Math.max(0,v)*DT))*CFG.cdeg; /* 超約附加費＝本日使「當月」最高需量增加而多出的部分（月結）*/ r.cycles=sum(r.p.map(v=>Math.abs(v)*DT))/2/C;r.pvSelf=opt.noPV?null:100;
  return r}
const DA={};DA.netF=LOAD.fc.map((v,k)=>v-PV.fc[k]);
const LPOK=!!(window.__HS&&window.__HS.solve);CFG.solver=LPOK?'LP（HiGHS）':'啟發式';
DA.spread=T.map((_,k)=>CFG.useP90>0?Math.max(0,(LOAD.hi[k]-LOAD.fc[k])+(PV.fc[k]-PV.lo[k])):0);
const daLP=(local)=>LPOK?lpPlan({k0:0,E0:CFG.e0*CFG.cap,Lf:LOAD.fc,PVf:PV.fc,spread:DA.spread,Lx:UNITS[0].fc,pv1x:PV.fc1,eEnd:CFG.eend*CFG.cap,floor:CFG.monthPeak,local}):null;
DA.plan=daLP(false)||plan(0,CFG.e0*CFG.cap,DA.netF);DA.soc=socTraj(CFG.e0*CFG.cap,DA.plan.p);DA.E=DA.soc.map(x=>x/100*CFG.cap);
DA.planL=daLP(true);DA.EL=DA.planL?socTraj(CFG.e0*CFG.cap,DA.planL.p).map(x=>x/100*CFG.cap):DA.E;
const netA=LOAD.act.map((v,k)=>v-PV.act[k]);
function rolling(local){return (k,E,res)=>{
  const lf=updated(k,LOAD.fc,LOAD.act,false),pf=updated(k,PV.fc,PV.act,true);
  let net=lf.map((v,j)=>v-pf[j]),cap=null,floor;
  if(local){const zf=updated(k,UNITS[0].fc,UNITS[0].act,false),p1=updated(k,PV.fc1,PV.act1,true);
    net=zf.map((v,j)=>Math.max(0,v-p1[j]));cap=net;floor=0}
  let pl=null;if(LPOK){const zf=updated(k,UNITS[0].fc,UNITS[0].act,false),p1=updated(k,PV.fc1,PV.act1,true);
    pl=lpPlan({k0:k,E0:E,Lf:lf,PVf:pf,spread:DA.spread,Lx:zf,pv1x:p1,Eref:local?DA.EL:DA.E,lamS:CFG.lamS,eEnd:(local?DA.EL:DA.E)[N-1],floor:Math.max(CFG.monthPeak,...res.pcc,0),local})}
  if(!pl)pl=plan(k,E,net,cap,floor,local?1e9:undefined);res.plans.push({k,p:pl.p,soc:socTraj(E,pl.p,k),L:pl.L});res.fcL.push(lf);res.fcP.push(pf);
  return pl.p[k]}}
function rule(k,E,res){const h=T[k],C=CFG.cap;const net=netA[k-1]??netA[0];
  if(net>CFG.contract)return net-CFG.contract+CFG.guard;              // 超約防護（依上一時段量測）
  if(h<CFG.h1)return -Math.min(CFG.chNight,(CFG.s2soc*C-E)/CFG.eta/DT);   // 離峰充電至 70%
  if(CFG.cat[k]===2&&h<CFG.hRe){let left=0;for(let j=k;j<N&&T[j]<CFG.hRe;j++)if(CFG.cat[j]===2)left++;return Math.max(0,(E-CFG.emin*C)*CFG.eta/DT/left)} // 尖峰均分放電
  if(h>=CFG.hRe)return -Math.min(CFG.chNight,Math.max(0,(CFG.eend*C-E)/CFG.eta/((24-h))));
  return 0}
// ---- 不共享（settings.csv 可改）：PV1／PV2／儲能各自供電對象、計費方式 ----
const NMAP=Object.fromEntries(MET.map(([u,nm])=>[nm,u]));const UNM=Object.fromEntries(MET.map(([u,nm])=>[u,nm]));
const tgt=(key,d)=>{const s=String(SET[key]||'').split(/[;；、,，\s]+/).map(x=>x.trim()).filter(x=>NMAP[x]);return s.length?[...new Set(s.map(x=>NMAP[x]))]:d};
CFG.nsPV1=tgt('不共享_PV1供電對象',['itee']);CFG.nsPV2=tgt('不共享_PV2供電對象',['other']);CFG.nsESS=tgt('不共享_儲能供電對象',['itee']);
CFG.nsSep=String(SET['不共享_計費方式']||'').includes('各棟');CFG.nsESSn=CFG.nsESS.map(u=>UNM[u]).join('、');
CFG.nsDesc=`PV1 只供${CFG.nsPV1.map(u=>UNM[u]).join('、')}、PV2 只供${CFG.nsPV2.map(u=>UNM[u]).join('、')}、儲能只供${CFG.nsESS.map(u=>UNM[u]).join('、')}；${CFG.nsSep?`各棟分開契約（加總 ${Math.round(CFG.ccSum)} kW）`:'同一個總表與契約'}`;
const ovfU=(u,pk)=>{const cc=CFG.ccU[u],x=Math.max(0,pk-cc);return Math.min(x,cc*CFG.ovBand)*CFG.dprice*CFG.ov1+Math.max(0,x-cc*CFG.ovBand)*CFG.dprice*CFG.ov2};
function nsAlloc(L,p1,p2){ // PV 依清單順序分給各棟（最多抵到該棟負載），回傳剩餘淨負載與可給儲能充電的餘光
  const rem={...L},pu={};for(const u in rem)pu[u]=0;let a=p1;
  for(const u of CFG.nsPV1){const x=Math.min(a,rem[u]);rem[u]-=x;pu[u]+=x;a-=x}let sp=CFG.nsPV1.some(u=>CFG.nsESS.includes(u))?a:0;a=p2;
  for(const u of CFG.nsPV2){const x=Math.min(a,rem[u]);rem[u]-=x;pu[u]+=x;a-=x}if(CFG.nsPV2.some(u=>CFG.nsESS.includes(u)))sp+=a;
  return {rem,pu,spill:sp}}
const nsArr=w=>{const o={pvEff:[],LE:[],pvE:[],capE:[]};for(let k=0;k<N;k++){const L=Object.fromEntries(MET.map(([u])=>[u,U[u][w][k]]));
  const r=nsAlloc(L,w==='fc'?PV.fc1[k]:PV.act1[k],w==='fc'?PV.fc2[k]:PV.act2[k]);
  o.pvEff.push(sum(Object.values(r.pu)));o.LE.push(sum(CFG.nsESS.map(u=>L[u])));o.pvE.push(sum(CFG.nsESS.map(u=>r.pu[u])));o.capE.push(sum(CFG.nsESS.map(u=>r.rem[u])))}return o};
DA.nsF=nsArr('fc');DA.nsA=nsArr('act');
CFG.ccE=sum(CFG.nsESS.map(u=>CFG.ccU[u]));CFG.mpE=sum(CFG.nsESS.map(u=>CFG.mpU[u]||0));
function settleN(name,pfun,opt={}){ // 不共享：PV／儲能只供設定的建物，多的 PV 棄光；計費依設定（單一總表或各棟）
  const C=CFG.cap;let E=CFG.e0*C;const res={name,p:[],soc:[],pcc:[],pv:[],plans:[],fcL:[],fcP:[],zx:[],zE:[]};const nets=Object.fromEntries(MET.map(([u])=>[u,Array(N).fill(0)]));
  for(let k=0;k<N;k++){const L=Object.fromEntries(MET.map(([u])=>[u,U[u].act[k]]));const A=nsAlloc(L,PV.act1[k],PV.act2[k]);const rem=A.rem;
    let q=pfun(k,E,res);
    if(opt.rt&&CFG.rtOn>0){const ch=q<0?Math.max(0,-q-A.spill):0,pre=sum(Object.values(rem))+ch-(q>0?q:0);
      if(CFG.nsSep){const z=sum(CFG.nsESS.map(u=>rem[u]))+ch-(q>0?q:0),th=CFG.ccE*CFG.rtPct/100;if(z>th)q+=z-th}
      else{const th=CFG.contract*CFG.rtPct/100;if(pre>th)q+=pre-th}}
    q=Math.max(Math.min(q,CFG.pmax),-CFG.pmax);
    if(q>0)q=Math.min(q,(E-CFG.emin*C)*CFG.eta/DT);else q=Math.max(q,-(CFG.emax*C-E)/CFG.eta/DT);
    let pvUse=sum(Object.values(A.pu));
    if(q>0){q=Math.min(q,sum(CFG.nsESS.map(u=>rem[u])));let a=q;for(const u of CFG.nsESS){const x=Math.min(a,rem[u]);rem[u]-=x;a-=x}}
    else if(q<0){const c=-q,fromPV=Math.min(c,A.spill);pvUse+=fromPV;rem[CFG.nsESS[0]]+=c-fromPV}
    E-= q>0?q*DT/CFG.eta:q*DT*CFG.eta;
    for(const [u] of MET)nets[u][k]=Math.max(0,rem[u]);
    res.p.push(q);res.soc.push(E/C*100);res.pcc.push(sum(MET.map(([u])=>nets[u][k])));res.pv.push(pvUse);res.zx.push(nets.itee[k]);res.zE.push(sum(CFG.nsESS.map(u=>nets[u][k])))}
  const r=res;r.nets=nets;r.peak=Math.max(...r.pcc);r.energy=sum(r.pcc)*DT;
  r.ecost=sum(r.pcc.map((v,k)=>v*DT*PRICE(T[k])));
  if(CFG.nsSep){r.basic=CFG.ccSum*CFG.dprice/CFG.ndays;r.overUnits=MET.filter(([u])=>Math.max(...nets[u])>CFG.ccU[u]).map(([,nm])=>nm);
    r.over=sum(MET.map(([u])=>nets[u].filter(v=>v>CFG.ccU[u]).length));r.overKW=Math.max(0,...MET.map(([u])=>Math.max(...nets[u])-CFG.ccU[u]));
    r.surcharge=sum(MET.map(([u])=>{const m0=CFG.mpU[u]||0;return ovfU(u,Math.max(Math.max(...nets[u]),m0))-ovfU(u,m0)}))}
  else{r.basic=CFG.contract*CFG.dprice/CFG.ndays;r.overUnits=[];r.over=r.pcc.filter(v=>v>CFG.contract).length;r.overKW=Math.max(0,r.peak-CFG.contract);
    const ovf=pk=>{const x=Math.max(0,pk-CFG.contract);return Math.min(x,CFG.contract*CFG.ovBand)*CFG.dprice*CFG.ov1+Math.max(0,x-CFG.contract*CFG.ovBand)*CFG.dprice*CFG.ov2};const mp0=CFG.monthPeak||0;r.surcharge=ovf(Math.max(r.peak,mp0))-ovf(mp0)}
  r.cost=r.ecost+r.basic;
  r.degr=sum(r.p.map(v=>Math.max(0,v)*DT))*CFG.cdeg;r.cycles=sum(r.p.map(v=>Math.abs(v)*DT))/2/C;r.pvSelf=100;r.nonShared=true;return r}
const Z=Array(N).fill(0);
DA.planN=LPOK?(CFG.nsSep?lpPlan({k0:0,E0:CFG.e0*CFG.cap,Lf:DA.nsF.LE,PVf:DA.nsF.pvE,spread:null,Lx:DA.nsF.LE,pv1x:DA.nsF.pvE,eEnd:CFG.eend*CFG.cap,floor:CFG.mpE,cc:CFG.ccE,local:true})
  :lpPlan({k0:0,E0:CFG.e0*CFG.cap,Lf:LOAD.fc,PVf:DA.nsF.pvEff,spread:DA.spread,Lx:DA.nsF.capE,pv1x:Z,eEnd:CFG.eend*CFG.cap,floor:CFG.monthPeak,local:true})):null;
DA.EN=DA.planN?socTraj(CFG.e0*CFG.cap,DA.planN.p).map(x=>x/100*CFG.cap):DA.EL;
function rollingN(k,E,res){let pl=null,lf;
  if(CFG.nsSep){lf=updated(k,DA.nsF.LE,DA.nsA.LE,false);const pf=updated(k,DA.nsF.pvE,DA.nsA.pvE,true);
    if(LPOK)pl=lpPlan({k0:k,E0:E,Lf:lf,PVf:pf,spread:null,Lx:lf,pv1x:pf,Eref:DA.EN,lamS:CFG.lamS,eEnd:DA.EN[N-1],floor:Math.max(CFG.mpE,...res.zE,0),cc:CFG.ccE,local:true})}
  else{lf=updated(k,LOAD.fc,LOAD.act,false);const pf=updated(k,DA.nsF.pvEff,DA.nsA.pvEff,true),cx=updated(k,DA.nsF.capE,DA.nsA.capE,false).map(v=>Math.max(0,v));
    if(LPOK)pl=lpPlan({k0:k,E0:E,Lf:lf,PVf:pf,spread:DA.spread,Lx:cx,pv1x:Z,Eref:DA.EN,lamS:CFG.lamS,eEnd:DA.EN[N-1],floor:Math.max(CFG.monthPeak,...res.pcc,0),local:true})}
  if(!pl){const cx=updated(k,DA.nsF.capE,DA.nsA.capE,false).map(v=>Math.max(0,v));pl=plan(k,E,cx,cx,0,1e9)}
  res.plans.push({k,p:pl.p,soc:socTraj(E,pl.p,k),L:pl.L});res.fcL.push(updated(k,LOAD.fc,LOAD.act,false));res.fcP.push(updated(k,PV.fc,PV.act,true));return pl.p[k]}
const SC={
 S0:settle('S0',()=>0,{noPV:true}),
 S1:settle('S1',()=>0),
 S2:settle('S2',rule),
 S3:settle('S3',k=>DA.plan.p[k]),
 S4:settle('S4',rolling(false),{rt:true}),
 S4L:settleN('S4L',rollingN,{rt:true}),
};
const SP=(LPOK&&lpPlan({k0:0,E0:CFG.e0*CFG.cap,Lf:LOAD.act,PVf:PV.act,spread:null,Lx:UNITS[0].act,pv1x:PV.act1,eEnd:CFG.eend*CFG.cap,floor:CFG.monthPeak}))||plan(0,CFG.e0*CFG.cap,netA);SC.Sst=settle('S*',k=>SP.p[k]);
for(const s of Object.values(SC)){s.pvSelf=s.name==='S0'?null:100}
if(typeof module!=='undefined'){for(const [k,s] of Object.entries(SC))console.log(k,'peak',s.peak.toFixed(0),'over',s.over,'cost',s.cost.toFixed(0),'soc_end',s.soc[95].toFixed(0),'cyc',s.cycles.toFixed(2));
 console.log('loadpeak fc',Math.max(...LOAD.fc).toFixed(0),'act',Math.max(...LOAD.act).toFixed(0),'DA L',DA.plan.L.toFixed(0),'baselines',UNITS.map(u=>u.baseline+'/'+Math.max(...u.act).toFixed(0)).join(' '),'pvmax',Math.max(...PV.fc).toFixed(0));}
