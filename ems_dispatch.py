# -*- coding: utf-8 -*-
"""
A 區共享光儲 EMS 調度模型（與儀表板網站同一套邏輯的 Python 版）
=================================================================
讀取儀表板用的 4 個 CSV（load.csv、pv.csv、history.csv、settings.csv），
對每個預測日跑 S0～S4、S4L（不逆送）、S*（完美預測），以「實測值」閉環結算。

排程（S3 日前、S4 滾動、S*）＝ 線性規劃（HiGHS），目標式：
  min Σ 電價·P_PCC·Δt                       電能費（台電高壓三段式時間電價 114/10/1 起，settings.csv 可改）
    + c_deg·Σ P_dis·Δt                       電池老化成本
    + λb·Σ 資電館超基線量·Δt                   單棟（資電館，ESS 所在）超基線懲罰
    + λp·P_peak                              當月最高需量權重（P_peak ≥ 當月已發生最高需量）
    + 基本電費×(2·超約≤10% + 3·超約>10%)      超約附加費（月結，以 P_peak 計）
    + λs·Σ|E_t − E_t^DA|                     滾動修正偏離日前 SOC 的懲罰（式 9，只用在 S4）
    + λend·日末 SOC 不足量                     日末 SOC 軟限制
限制式：
  功率平衡  P_PCC − P_ch + P_dis − P_curt = 負載 − PV      （P_PCC ≥ 0，不逆送；P_curt = 棄光）
  SOC       E_t = E_{t−1} + η·P_ch·Δt − P_dis·Δt/η，SOC 上下限
  P90 預留  P_peak ≥ P_PCC,t + (負載P90 − 負載預測) + (PV預測 − PV P10)   （式 8，可關）
  不逆送    S4L：P_dis − P_ch ≤ max(0, 資電館負載 − PV1)
滾動修正（S4）：每 15 分鐘用「已發生」的實測修正剩餘時段預測（誤差持續性，衰減係數），
  重解 k～96 的 LP，只執行第 k 步。
S2 規則式：上一時段量測超約→放電；離峰充電到目標 SOC；尖峰均分放電；晚間回充。

用法：
  pip install highspy pandas numpy
  python ems_dispatch.py --dir 資料夾 [--date 2026-09-29] [--contract 2150] [--out 結果.csv]
  資料夾內要有 load.csv、pv.csv、history.csv、settings.csv（與 GitHub 資料庫相同格式）。
"""
import argparse, math, os, re, tempfile
from datetime import date, timedelta
import numpy as np, pandas as pd, highspy

N, DT = 96, 0.25
T = np.arange(N) / 4
UNIT = [('itee', '資電館'), ('renyan', '人言大樓'), ('zhongqin', '忠勤樓'), ('admin1', '行政一館'),
        ('admin2', '行政二館'), ('eng', '工學館'), ('memorial', '紀念館'), ('other', '其他負載')]


# ---------------------------------------------------------------- 讀資料
def read_csv(p):
    return pd.read_csv(p, encoding='utf-8-sig', dtype=str).fillna('')


def pick(cols, a, b):
    return next((c for c in cols if a in c and b in c), None)


def num(s):
    return pd.to_numeric(s, errors='coerce').fillna(0).to_numpy(float)


def load_settings(p):
    # 依欄位位置讀（分類,項目,數值,...）：「說明」欄可能含未加引號的逗號，用 pandas 會整表錯位
    import csv
    with open(p, encoding='utf-8-sig', newline='') as fh:
        rows = list(csv.reader(fh))[1:]
    return {r[1].strip(): r[2].strip() for r in rows if len(r) >= 3 and r[1].strip()}


def load_days(load_p, pv_p, hist_p, SET):
    L = read_csv(load_p); P = read_csv(pv_p); H = read_csv(hist_p)
    hol = [x for x in re.split(r'[;；\s]+', SET.get('國定假日', '')) if x]
    TD = int(float(SET.get('訓練天數') or 180))
    # history → 每日 96 點
    cA, cP = pick(H.columns, '總表', ''), pick(H.columns, 'PV', '')
    cU = {u: pick(H.columns, nm, '') for u, nm in UNIT if u != 'other'}
    H['t'] = H['time'].str.split(':').apply(lambda x: int(x[0]) * 4 + int(x[1]) // 15)
    HD = {}
    for d, g in H.groupby('date'):
        a = np.full(N, np.nan); pv = np.zeros(N); u = {k: np.full(N, np.nan) for k in cU}
        tt = g['t'].to_numpy()
        a[tt] = pd.to_numeric(g[cA], errors='coerce'); pv[tt] = num(g[cP]) if cP else 0
        for k, c in cU.items(): u[k][tt] = pd.to_numeric(g[c], errors='coerce')
        HD[d] = dict(a=a, pv=pv, u=u)
    hd = sorted(HD)
    off = lambda s: date.fromisoformat(s).weekday() >= 5 or s in hol
    days = {}
    for d, g in L.groupby('date'):
        g = g.sort_values('t', key=lambda s: s.astype(int))
        o = dict(date=d, hol=hol, Lfc=num(g[pick(L.columns, '總表', '預測')]),
                 Llo=num(g[pick(L.columns, '總表', 'P10')]), Lhi=num(g[pick(L.columns, '總表', 'P90')]), U={})
        for u, nm in UNIT:
            o['U'][u] = dict(fc=num(g[pick(L.columns, nm, '預測')]), act=num(g[pick(L.columns, nm, '實測')]))
        # 典型日＝最近一個同類型日（≤60 天、缺值 ≤4）
        typ, p = None, date.fromisoformat(d)
        for _ in range(60):
            p -= timedelta(days=1); ps = p.isoformat()
            if off(ps) == off(d) and ps in HD and np.isnan(HD[ps]['a']).sum() <= 4: typ = ps; break
        o['typDay'] = typ
        for u, _ in UNIT:
            if typ:
                h = HD[typ]
                a = h['a'] - sum(h['u'][x] for x in cU) if u == 'other' else h['u'][u]
                o['U'][u]['typ'] = np.nan_to_num(np.round(a, 1))
            else:
                o['U'][u]['typ'] = o['U'][u]['fc'].copy()
        # 當月 1 日至 D−1 已發生最高需量（A01 − PV）
        m0 = d[:8] + '01'; mp = 0.0
        for x in hd:
            if x >= d: break
            if x >= m0:
                v = HD[x]['a'] - HD[x]['pv']; v = v[np.isfinite(v)]
                if len(v): mp = max(mp, v.max())
        o['monthPeak'] = round(mp)
        # 各棟（各電表）當月 1 日至 D−1 已發生最高需量（不共享用；PV 依 kWp 比例分給資電館與其他負載）
        k1 = float(SET.get('PV1容量kWp') or 351.54); k2 = float(SET.get('PV2容量kWp') or 119); f1 = k1 / (k1 + k2)
        mpu = {u: 0.0 for u, _ in UNIT}
        for x in hd:
            if x >= d: break
            if x < m0: continue
            h = HD[x]
            for u, _ in UNIT:
                v = h['a'] - sum(h['u'][y] for y in cU) if u == 'other' else h['u'][u].copy()
                if u == 'itee': v = v - h['pv'] * f1
                if u == 'other': v = v - h['pv'] * (1 - f1)
                v = v[np.isfinite(v)]
                if len(v): mpu[u] = max(mpu[u], v.max())
        o['monthPeakU'] = {u: round(v) for u, v in mpu.items()}
        # PV
        gp = P[P['date'] == d].sort_values('t', key=lambda s: s.astype(int))
        z = np.zeros(N)
        for i in (1, 2):
            for k, key in (('fc', '預測'), ('lo', 'P10'), ('hi', 'P90'), ('act', '實測')):
                c = pick(P.columns, f'PV{i}', key)
                o[f'pv_{k}{i}'] = num(gp[c]) if (len(gp) and c) else z
        o['pvMissing'] = len(gp) == 0
        days[d] = o
    return days


# ---------------------------------------------------------------- 參數
def make_cfg(RD, SET, contract=None):
    def sp(k, d):
        try:
            v = float(SET.get(k, ''))
            return v if math.isfinite(v) and v >= 0 else d
        except ValueError:
            return d
    sv = lambda k: (lambda v: v if v and v > 0 else None)(sp(k, None))
    C = dict(contract=contract or sv('契約容量kW') or 2150, pmax=sp('儲能功率kW', 250), cap=sv('儲能容量kWh') or 680,
             eta=sp('儲能單程效率%', 95) / 100, emin=sp('SOC下限%', 10) / 100, emax=sp('SOC上限%', 90) / 100,
             eend=sp('日末目標SOC%', 50) / 100, e0=sp('日初SOC%', None), chNight=sp('離峰充電功率上限kW', 150),
             dprice=sp('經常契約基本電費元每kW', 223.6), ov1=sp('超約10%以內倍數', 2), ov2=sp('超約超過10%倍數', 3),
             ovBand=sp('超約分界比例%', 10) / 100, s2soc=sp('規則式S2離峰充電目標SOC%', 70) / 100,
             guard=sp('規則式S2超約防護裕度kW', 20), decay=sp('日內更新衰減係數', 0.85), bmul=sp('基線倍數', 1.08),
             hRe=sp('晚間回充開始時', 22), cdeg=sp('電池老化成本元每kWh放電', 2.3), lamP=sp('尖峰需量權重元每kW', 10),
             lamB=sp('資電館超基線懲罰元每kWh', 3), lamS=sp('滾動SOC偏離懲罰元每kWh', 0.1),
             lamEnd=sp('日末SOC不足懲罰元每kWh', 50), rtOn=sp('即時超約保護_1開0關', 1), rtPct=sp('即時保護門檻_契約百分比', 100), useP90=sp('P90尖峰預留_1開0關', 1), monthPeak=RD['monthPeak'])
    C['e0'] = C['eend'] if C['e0'] is None else C['e0'] / 100
    # 時間電價
    md = RD['date'][5:]
    ss, se = SET.get('夏月開始日', '05-16') or '05-16', SET.get('夏月結束日', '10-15') or '10-15'
    summer = ss <= md <= se; pre = '夏月_' if summer else '非夏月_'
    rng = lambda t: [tuple(map(float, x)) for x in (re.split(r'[-–~～]', y) for y in re.split(r'[;；,，\s]+', t) if y) if len(x) == 2]
    offr = rng(SET.get(pre + '離峰時段') or ('0-9' if summer else '0-6;11-14'))
    pkr = rng(SET.get(pre + '尖峰時段') if SET.get(pre + '尖峰時段') is not None else ('16-22' if summer else ''))
    wd = date.fromisoformat(RD['date']).weekday()  # 0=Mon … 6=Sun
    allOff = ((wd == 6 or RD['date'] in RD['hol']) and sp('週日與國定假日全日離峰', 1) > 0) or (wd == 5 and sp('週六全日離峰', 0) > 0)
    sat = wd == 5 and not allOff
    satR = rng(SET.get(pre + '週六半尖峰時段') or ('9-24' if summer else '6-11;14-24'))
    cat = []
    for h in T:
        if allOff: cat.append(0)
        elif sat: cat.append(1 if any(a <= h < b for a, b in satR) else 0)
        elif any(a <= h < b for a, b in pkr): cat.append(2)
        elif any(a <= h < b for a, b in offr): cat.append(0)
        else: cat.append(1)
    C['cat'] = np.array(cat)
    semi = sp(pre + '週六半尖峰電價元每度', 2.60 if summer else 2.41) if sat else sp(pre + '半尖峰電價元每度', 5.85 if summer else 5.47)
    C['price'] = np.array([sp(pre + '離峰電價元每度', 2.53 if summer else 2.32), semi, sp(pre + '尖峰電價元每度', 9.39)])[C['cat']]
    C['dprice'] = sp(pre + '經常契約基本電費元每kW', C['dprice'] if '經常契約基本電費元每kW' in SET else (223.6 if summer else 166.9))
    nz = np.nonzero(C['cat'] != 0)[0]; C['h1'] = 24 if len(nz) == 0 else nz[0] / 4
    C['season'] = '夏月' if summer else '非夏月'
    # 資電館基線
    typ = RD['U']['itee']['typ']
    C['base0'] = sv('資電館_基線kW') or round(max(typ) * C['bmul'] / 5) * 5
    # 不共享：各棟各自契約（settings.csv「<名稱>_契約kW」）
    dflt = dict(itee=290, renyan=490, zhongqin=385, admin1=80, admin2=110, eng=225, memorial=105, other=620)
    C['ccU'] = {u: sv(nm + '_契約kW') or dflt[u] for u, nm in UNIT}
    C['monthPeakU'] = RD['monthPeakU']
    NMAP = {nm: u for u, nm in UNIT}
    def tgt(key, d):
        xs = [x.strip() for x in re.split(r'[;；、,，\s]+', str(SET.get(key, ''))) if x.strip() in NMAP]
        out = []
        for x in xs:
            if NMAP[x] not in out: out.append(NMAP[x])
        return out or d
    C['nsPV1'] = tgt('不共享_PV1供電對象', ['itee']); C['nsPV2'] = tgt('不共享_PV2供電對象', ['other'])
    C['nsESS'] = tgt('不共享_儲能供電對象', ['itee']); C['nsSep'] = '各棟' in str(SET.get('不共享_計費方式', ''))
    C['ccE'] = sum(C['ccU'][u] for u in C['nsESS']); C['mpE'] = sum(C['monthPeakU'].get(u, 0) or 0 for u in C['nsESS'])
    import calendar
    dd = date.fromisoformat(RD['date']); C['ndays'] = calendar.monthrange(dd.year, dd.month)[1]
    return C


# ---------------------------------------------------------------- LP
def lp_plan(C, k0, E0, Lf, PVf, spread, Lx, pv1x, eEnd, floor, Eref=None, lamS=0.0, local=False, cc=None):
    cc = C['contract'] if cc is None else cc
    H = N - k0; Emin, Emax = C['emin'] * C['cap'], C['emax'] * C['cap']; P, eta = C['pmax'], C['eta']
    f = lambda x: f'{float(x):.6f}'
    obj, st, bd = [], [], []
    for j in range(H):
        k = j + k0
        obj += [f'{f(C["price"][k] * DT)} g{j}', f'{f(C["cdeg"] * DT)} d{j}', f'{f(C["lamB"] * DT)} b{j}']
        if Eref is not None: obj += [f'{f(lamS)} up{j}', f'{f(lamS)} um{j}']
        st.append(f'g{j} - c{j} + d{j} - u{j} = {f(Lf[k] - PVf[k])}')
        st.append(f'E{j} - {f(eta * DT)} c{j} + {f(DT / eta)} d{j}' + (f' - E{j - 1} = 0' if j else f' = {f(E0)}'))
        st.append(f'K - g{j} >= {f(spread[k] if spread is not None else 0)}')
        st.append(f'c{j} - d{j} - b{j} <= {f(C["base0"] - (Lx[k] - pv1x[k]))}')
        if Eref is not None: st.append(f'E{j} - up{j} + um{j} = {f(Eref[k])}')
        if local: st.append(f'd{j} - c{j} <= {f(max(0, Lx[k] - pv1x[k]))}')
        bd += [f'0 <= c{j} <= {f(P)}', f'0 <= d{j} <= {f(P)}', f'{f(Emin)} <= E{j} <= {f(Emax)}', f'0 <= u{j} <= {f(max(0, PVf[k]))}']
    obj += [f'{f(C["lamP"])} K', f'{f(C["dprice"] * C["ov1"])} o1', f'{f(C["dprice"] * C["ov2"])} o2', f'{f(C["lamEnd"])} es']
    st.append(f'o1 + o2 - K >= {f(-cc)}')
    st.append(f'E{H - 1} + es >= {f(min(Emax, eEnd))}')
    bd += [f'K >= {f(floor)}', f'0 <= o1 <= {f(cc * C["ovBand"])}']
    lp = 'Minimize\n obj: ' + ' + '.join(obj) + '\nSubject To\n' + '\n'.join(f' r{i}: {s}' for i, s in enumerate(st)) + \
         '\nBounds\n ' + '\n '.join(bd) + '\nEnd\n'
    fd, path = tempfile.mkstemp(suffix='.lp'); os.write(fd, lp.encode()); os.close(fd)
    h = highspy.Highs(); h.setOptionValue('output_flag', False); h.readModel(path); h.run(); os.remove(path)
    if h.getModelStatus() != highspy.HighsModelStatus.kOptimal: return None
    x = dict(zip(h.getLp().col_names_, h.getSolution().col_value)); v = lambda n: x.get(n, 0.0)
    p = np.zeros(N); E = np.full(N, np.nan)
    for j in range(H): p[j + k0] = v(f'd{j}') - v(f'c{j}'); E[j + k0] = v(f'E{j}')
    return dict(p=p, E=E, L=v('K'))


def soc_traj(C, E0, p, start=0):
    s, E = [], E0
    for k in range(N):
        if k >= start: q = p[k]; E -= q * DT / C['eta'] if q > 0 else q * DT * C['eta']
        s.append(E)
    return np.array(s)


def updated(C, k, fc, act, ratio):  # 日內誤差持續性修正
    out = fc.copy()
    if k < 1: return out
    e = act[k - 1] / max(fc[k - 1], 1) if ratio else act[k - 1] - fc[k - 1]
    w = C['decay'] ** (np.arange(k, N) - k + 1)
    out[k:] = fc[k:] * (1 + (e - 1) * w) if ratio else fc[k:] + e * w
    return out


# ---------------------------------------------------------------- 模擬一天
def run_day(RD, SET, contract=None):
    C = make_cfg(RD, SET, contract); cap = C['cap']
    U = RD['U']
    LOADact = sum(U[u]['act'] for u, _ in UNIT); LOADfc = RD['Lfc']
    PVfc = RD['pv_fc1'] + RD['pv_fc2']; PVact = RD['pv_act1'] + RD['pv_act2']; PVlo = RD['pv_lo1'] + RD['pv_lo2']
    spread = np.maximum(0, (RD['Lhi'] - LOADfc) + (PVfc - PVlo)) if C['useP90'] > 0 else np.zeros(N)
    zx = U['itee']; E0 = C['e0'] * cap; netA = LOADact - PVact

    def settle(name, pfun, noPV=False, local=False, rt=False):
        E, res = E0, dict(p=[], soc=[], pcc=[])
        for k in range(N):
            pvu = 0 if noPV else PVact[k]
            q = pfun(k, E, res)
            if rt and C['rtOn'] > 0:  # 即時超約保護：看當格實測，快超過門檻就停充／加大放電
                th = C['contract'] * C['rtPct'] / 100; pre = LOADact[k] - pvu - q
                if pre > th: q += pre - th
            capk = max(0, zx['act'][k] - RD['pv_act1'][k]) if local else 1e9
            q = max(min(q, capk, C['pmax']), -C['pmax'])
            q = min(q, (E - C['emin'] * cap) * C['eta'] / DT) if q > 0 else max(q, -(C['emax'] * cap - E) / C['eta'] / DT)
            pcc = LOADact[k] - pvu - q
            if pcc < 0: q += pcc; pcc = 0
            E -= q * DT / C['eta'] if q > 0 else q * DT * C['eta']
            res['p'].append(q); res['soc'].append(E / cap * 100); res['pcc'].append(pcc)
        pcc = np.array(res['pcc']); peak = pcc.max()
        ovf = lambda pk: (lambda x: min(x, C['contract'] * C['ovBand']) * C['dprice'] * C['ov1'] +
                          max(0, x - C['contract'] * C['ovBand']) * C['dprice'] * C['ov2'])(max(0, pk - C['contract']))
        mp0 = C['monthPeak'] or 0
        dis = np.maximum(0, res['p']).sum() * DT
        return dict(name=name, peak=peak, energy_cost=float((pcc * DT * C['price']).sum()),
                    basic=C['contract'] * C['dprice'] / C['ndays'],
                    surcharge=ovf(max(peak, mp0)) - ovf(mp0), over_slots=int((pcc > C['contract']).sum()),
                    degr_cost=dis * C['cdeg'], cycles=np.abs(res['p']).sum() * DT / 2 / cap, soc_end=res['soc'][-1],
                    p=np.array(res['p']), soc=np.array(res['soc']), pcc=pcc)

    def ovfU(u, pk):  # 單一電表的超約附加費（月結）
        cc = C['ccU'][u]; x = max(0, pk - cc)
        return min(x, cc * C['ovBand']) * C['dprice'] * C['ov1'] + max(0, x - cc * C['ovBand']) * C['dprice'] * C['ov2']

    def ns_alloc(L, p1, p2):  # PV 依清單順序分給各棟（最多抵到該棟負載）；回傳剩餘淨負載、各棟用掉的 PV、可給儲能充電的餘光
        rem = dict(L); pu = {u: 0.0 for u in rem}; a = p1
        for u in C['nsPV1']:
            x = min(a, rem[u]); rem[u] -= x; pu[u] += x; a -= x
        sp = a if any(u in C['nsESS'] for u in C['nsPV1']) else 0.0; a = p2
        for u in C['nsPV2']:
            x = min(a, rem[u]); rem[u] -= x; pu[u] += x; a -= x
        if any(u in C['nsESS'] for u in C['nsPV2']): sp += a
        return rem, pu, sp

    def ns_arr(w):
        o = dict(pvEff=np.zeros(N), LE=np.zeros(N), pvE=np.zeros(N), capE=np.zeros(N))
        for k in range(N):
            L = {u: U[u][w][k] for u, _ in UNIT}
            rem, pu, _ = ns_alloc(L, RD['pv_' + w + '1'][k], RD['pv_' + w + '2'][k])
            o['pvEff'][k] = sum(pu.values()); o['LE'][k] = sum(L[u] for u in C['nsESS'])
            o['pvE'][k] = sum(pu[u] for u in C['nsESS']); o['capE'][k] = sum(rem[u] for u in C['nsESS'])
        return o
    nsF, nsA = ns_arr('fc'), ns_arr('act')

    def ovfU(u, pk):  # 單一電表的超約附加費（月結）
        cc = C['ccU'][u]; x = max(0, pk - cc)
        return min(x, cc * C['ovBand']) * C['dprice'] * C['ov1'] + max(0, x - cc * C['ovBand']) * C['dprice'] * C['ov2']

    def settleN(name, pfun, rt=False):  # 不共享：PV／儲能只供 settings.csv 指定的建物，多的 PV 棄光；計費依「不共享_計費方式」
        E, res = E0, dict(p=[], soc=[], pcc=[], zx=[], zE=[])
        nets = {u: np.zeros(N) for u, _ in UNIT}
        for k in range(N):
            L = {u: U[u]['act'][k] for u, _ in UNIT}
            rem, pu, spill = ns_alloc(L, RD['pv_act1'][k], RD['pv_act2'][k])
            q = pfun(k, E, res)
            if rt and C['rtOn'] > 0:
                ch = max(0, -q - spill) if q < 0 else 0.0; dq = q if q > 0 else 0.0
                if C['nsSep']:
                    z = sum(rem[u] for u in C['nsESS']) + ch - dq; th = C['ccE'] * C['rtPct'] / 100
                    if z > th: q += z - th
                else:
                    pre = sum(rem.values()) + ch - dq; th = C['contract'] * C['rtPct'] / 100
                    if pre > th: q += pre - th
            q = max(min(q, C['pmax']), -C['pmax'])
            q = min(q, (E - C['emin'] * cap) * C['eta'] / DT) if q > 0 else max(q, -(C['emax'] * cap - E) / C['eta'] / DT)
            if q > 0:
                q = min(q, sum(rem[u] for u in C['nsESS'])); a = q
                for u in C['nsESS']:
                    x = min(a, rem[u]); rem[u] -= x; a -= x
            elif q < 0:
                c = -q; rem[C['nsESS'][0]] += c - min(c, spill)
            E -= q * DT / C['eta'] if q > 0 else q * DT * C['eta']
            for u, _ in UNIT: nets[u][k] = max(0, rem[u])
            res['p'].append(q); res['soc'].append(E / cap * 100); res['pcc'].append(sum(nets[u][k] for u, _ in UNIT))
            res['zx'].append(nets['itee'][k]); res['zE'].append(sum(nets[u][k] for u in C['nsESS']))
        pcc = np.array(res['pcc']); peak = pcc.max(); energy = float((pcc * DT * C['price']).sum())
        dis = np.maximum(0, res['p']).sum() * DT
        if C['nsSep']:
            basic = sum(C['ccU'].values()) * C['dprice'] / C['ndays']
            sur = sum(ovfU(u, max(nets[u].max(), C['monthPeakU'][u])) - ovfU(u, C['monthPeakU'][u]) for u, _ in UNIT)
            over = int(sum((nets[u] > C['ccU'][u]).sum() for u, _ in UNIT))
            ou = [nm for u, nm in UNIT if nets[u].max() > C['ccU'][u]]
        else:
            mp0 = C['monthPeak'] or 0
            ovf = lambda pk: (lambda x: min(x, C['contract'] * C['ovBand']) * C['dprice'] * C['ov1'] +
                              max(0, x - C['contract'] * C['ovBand']) * C['dprice'] * C['ov2'])(max(0, pk - C['contract']))
            basic = C['contract'] * C['dprice'] / C['ndays']; sur = ovf(max(peak, mp0)) - ovf(mp0)
            over = int((pcc > C['contract']).sum()); ou = []
        return dict(name=name, peak=peak, energy_cost=energy, basic=basic, surcharge=sur, over_slots=over, over_units=ou,
                    degr_cost=dis * C['cdeg'], cycles=np.abs(res['p']).sum() * DT / 2 / cap, soc_end=res['soc'][-1],
                    p=np.array(res['p']), soc=np.array(res['soc']), pcc=pcc, nets=nets)

    Z = np.zeros(N)
    if C['nsSep']:
        daN = lp_plan(C, 0, E0, nsF['LE'], nsF['pvE'], None, nsF['LE'], nsF['pvE'], C['eend'] * cap, C['mpE'], local=True, cc=C['ccE'])
    else:
        daN = lp_plan(C, 0, E0, LOADfc, nsF['pvEff'], spread, nsF['capE'], Z, C['eend'] * cap, C['monthPeak'], local=True)
    EdaN = soc_traj(C, E0, daN['p'])

    def rollingN(k, E, res):  # 不共享的滾動修正
        if C['nsSep']:
            lf = updated(C, k, nsF['LE'], nsA['LE'], False); pf = updated(C, k, nsF['pvE'], nsA['pvE'], True)
            pl = lp_plan(C, k, E, lf, pf, None, lf, pf, EdaN[-1], max([C['mpE']] + res['zE'] + [0]),
                         Eref=EdaN, lamS=C['lamS'], local=True, cc=C['ccE'])
        else:
            lf = updated(C, k, LOADfc, LOADact, False); pf = updated(C, k, nsF['pvEff'], nsA['pvEff'], True)
            cx = np.maximum(0, updated(C, k, nsF['capE'], nsA['capE'], False))
            pl = lp_plan(C, k, E, lf, pf, spread, cx, Z, EdaN[-1], max([C['monthPeak']] + res['pcc'] + [0]),
                         Eref=EdaN, lamS=C['lamS'], local=True)
        return pl['p'][k] if pl else 0.0

    da = lp_plan(C, 0, E0, LOADfc, PVfc, spread, zx['fc'], RD['pv_fc1'], C['eend'] * cap, C['monthPeak'])
    daL = lp_plan(C, 0, E0, LOADfc, PVfc, spread, zx['fc'], RD['pv_fc1'], C['eend'] * cap, C['monthPeak'], local=True)
    Eda, EdaL = soc_traj(C, E0, da['p']), soc_traj(C, E0, daL['p'])

    def rolling(local):
        def f(k, E, res):
            lf = updated(C, k, LOADfc, LOADact, False); pf = updated(C, k, PVfc, PVact, True)
            zf = updated(C, k, zx['fc'], zx['act'], False); p1 = updated(C, k, RD['pv_fc1'], RD['pv_act1'], True)
            Er = EdaL if local else Eda
            pl = lp_plan(C, k, E, lf, pf, spread, zf, p1, Er[-1], max([C['monthPeak']] + res['pcc']),
                         Eref=Er, lamS=C['lamS'], local=local)
            return pl['p'][k] if pl else 0.0
        return f

    def rule(k, E, res):  # S2 規則式
        h = T[k]; net = netA[k - 1] if k > 0 else netA[0]
        if net > C['contract']: return net - C['contract'] + C['guard']
        if h < C['h1']: return -min(C['chNight'], (C['s2soc'] * cap - E) / C['eta'] / DT)
        if C['cat'][k] == 2 and h < C['hRe']:
            left = sum(1 for j in range(k, N) if T[j] < C['hRe'] and C['cat'][j] == 2)
            return max(0, (E - C['emin'] * cap) * C['eta'] / DT / left)
        if h >= C['hRe']: return -min(C['chNight'], max(0, (C['eend'] * cap - E) / C['eta'] / (24 - h)))
        return 0.0

    sp_ = lp_plan(C, 0, E0, LOADact, PVact, None, zx['act'], RD['pv_act1'], C['eend'] * cap, C['monthPeak'])
    SC = dict(S0=settle('S0', lambda k, E, r: 0, noPV=True), S1=settle('S1', lambda k, E, r: 0),
              S2=settle('S2', rule), S3=settle('S3', lambda k, E, r: da['p'][k]),
              S4=settle('S4', rolling(False), rt=True), S4L=settleN('S4 不共享', rollingN, rt=True),
              Sst=settle('S*', lambda k, E, r: sp_['p'][k]))
    return C, SC, da


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', default='.'); ap.add_argument('--date'); ap.add_argument('--contract', type=float)
    ap.add_argument('--out', default='調度結果.csv'); ap.add_argument('--detail', help='輸出某一天 96 時段明細的 CSV 檔名')
    a = ap.parse_args()
    J = lambda n: os.path.join(a.dir, n)
    SET = load_settings(J('settings.csv'))
    days = load_days(J('load.csv'), J('pv.csv'), J('history.csv'), SET)
    rows = []
    for d in sorted(days):
        if a.date and d != a.date: continue
        C, SC, da = run_day(days[d], SET, a.contract)
        line = [d, f"CC {C['contract']:.0f}", f"月峰 {C['monthPeak']}"]
        for k, s in SC.items():
            tot = s['basic'] + s['energy_cost'] + s['surcharge']
            rows.append(dict(日期=d, 情境=s['name'], 契約kW=C['contract'],
                             當月已發生最高需量kW=C['monthPeak'],
                             PCC最高需量kW=round(s['peak'], 1), 超約時段數=s['over_slots'], 基本電費日均元=round(s['basic']),
                             電能費元=round(s['energy_cost']), 超約附加費元=round(s['surcharge']), 合計元=round(tot), 老化成本元=round(s['degr_cost']),
                             等效循環次數=round(s['cycles'], 3), 日末SOC百分比=round(s['soc_end'], 1)))
            line.append(f"{s['name']} {s['peak']:.0f}kW/{tot:,.0f}")
        print('  '.join(line))
        if a.detail and a.date:
            det = pd.DataFrame({'時段': [f'{int(t):02d}:{int(t % 1 * 60):02d}' for t in T], '電價': C['price'],
                                '日前ESS指令kW(正=放電)': da['p'].round(1)})
            for k in ('S3', 'S4', 'S4L', 'Sst'):
                det[f'{SC[k]["name"]}_ESSkW'] = SC[k]['p'].round(1); det[f'{SC[k]["name"]}_SOC%'] = SC[k]['soc'].round(1)
                det[f'{SC[k]["name"]}_PCCkW'] = SC[k]['pcc'].round(1)
            det.to_csv(a.detail, index=False, encoding='utf-8-sig')
    df = pd.DataFrame(rows); df.to_csv(a.out, index=False, encoding='utf-8-sig')
    print('\n各情境合計（元）'); print(df.groupby('情境', sort=False)[['基本電費日均元', '電能費元', '超約附加費元', '合計元', '老化成本元']].sum().to_string())
    print(f'\n輸出：{a.out}')


if __name__ == '__main__':
    main()
