# -*- coding: utf-8 -*-
"""
A 區共享光儲 EMS 調度模型 — MILP 版
====================================
與 ems_dispatch.py 用同一套資料、情境（S0～S4、S4 不共享、S*）與實測閉環結算，
只把排程求解器從 LP 換成混合整數線性規劃（MILP，HiGHS 分支定界）。

LP 版的問題：充電 c_t 與放電 d_t 可以同時 > 0。因為有效率損失，LP 會「邊充邊放」
把電能燒掉（例如為了湊日末 SOC、或在棄光／基線懲罰下），排出的 SOC 軌跡在實體上做不到。
MILP 版加入二元變數修正：

  決策變數（每時段 t）
    g_t ≥ 0   PCC 購電 kW（不逆送）         c_t, d_t ≥ 0  充／放電 kW
    u_t       棄光 kW（0 ≤ u_t ≤ PV_t）     b_t ≥ 0       資電館超基線量 kW
    E_t       SOC kWh                       y^c_t, y^d_t ∈ {0,1}  充電／放電模式
    （S4）e⁺_t, e⁻_t ≥ 0  偏離日前 SOC 軌跡    （可選）w_t ∈ {0,1}  開始充電或放電
  全日變數  K ≥ 當月已發生最高需量（尖峰需量）、o1, o2 超約量（≤10%／>10%）、s 日末 SOC 不足

  目標式（與 LP 版相同）
    min Σ 電價_t·g_t·Δt + c_deg·Σ d_t·Δt + λb·Σ b_t·Δt + λs·Σ(e⁺_t+e⁻_t)
        + λp·K + 基本電費·(2·o1 + 3·o2) + λend·s

  限制式
    (1) 功率平衡   g_t − c_t + d_t − u_t = 負載_t − PV_t
    (2) SOC 動態   E_t = E_{t−1} + η·c_t·Δt − d_t·Δt/η，   E_min ≤ E_t ≤ E_max
    (3) 尖峰需量   K ≥ g_t + P90 預留_t                   （式 8）
    (4) 超約       o1 + o2 ≥ K − 契約，0 ≤ o1 ≤ 10%·契約
    (5) 資電館基線 b_t ≥ (資電館負載_t − PV1_t) + c_t − d_t − 基線
    (6) 日末 SOC   E_T + s ≥ 目標
    (7) 充放互斥   c_t ≤ P·y^c_t，d_t ≤ P·y^d_t，y^c_t + y^d_t ≤ 1           ← MILP
    (8) 最小出力   c_t ≥ P_min·y^c_t，d_t ≥ P_min·y^d_t（PCS 低載效率差，可選） ← MILP
    (9) 切換次數   w_t ≥ y^c_t − y^c_{t−1}，w_t ≥ y^d_t − y^d_{t−1}，Σw_t ≤ N_sw（可選）← MILP
    （S4 不共享）d_t − c_t ≤ max(0, 資電館負載_t − PV1_t)   不逆送到其他建物
    （S4）E_t − e⁺_t + e⁻_t = E^DA_t                           滾動修正 SOC 偏離（式 9）

MILP 參數（settings.csv「排程模型」分類，留空用預設）：
  MILP_充放電互斥_1開0關        預設 1
  MILP_最小充放電功率kW          預設 0（0＝不限制）
  MILP_每日充放電切換次數上限    預設空白（不限制）
  MILP_求解時間上限秒            預設 10（每次求解）
  MILP_最佳性間隙%               預設 0.1

用法：
  pip install highspy pandas numpy
  python ems_milp.py --dir 資料夾 [--date 2026-09-29] [--contract 2250] [--out MILP調度結果.csv]
                     [--detail 明細.csv] [--compare]
  --compare：同時跑 LP 版，輸出 LP 與 MILP 的成本對照，並統計 LP 日前排程「邊充邊放」的時段數。
"""
import argparse, math, os, time
import numpy as np, pandas as pd, highspy

import ems_dispatch as ED

N, DT = ED.N, ED.DT

# 求解統計（每次求解累加）
STATS = dict(solves=0, time=0.0, nonopt=0, simul=0, simul_kwh=0.0)


def _setf(SET, k, d):
    try:
        v = float(SET.get(k, ''))
        return v if math.isfinite(v) and v >= 0 else d
    except ValueError:
        return d


class Model:
    """小型稀疏模型建構器，直接交給 HiGHS（比寫 .lp 檔快很多，滾動修正每天要解上百次）。"""

    def __init__(self):
        self.cost, self.lb, self.ub, self.integ = [], [], [], []
        self.rlb, self.rub, self.rstart, self.ridx, self.rval = [], [], [0], [], []

    def var(self, lb=0.0, ub=highspy.kHighsInf, cost=0.0, binary=False):
        self.cost.append(cost); self.lb.append(lb); self.ub.append(ub)
        self.integ.append(highspy.HighsVarType.kInteger if binary else highspy.HighsVarType.kContinuous)
        return len(self.cost) - 1

    def row(self, terms, lb=-highspy.kHighsInf, ub=highspy.kHighsInf):
        for i, v in terms:
            self.ridx.append(i); self.rval.append(float(v))
        self.rstart.append(len(self.ridx)); self.rlb.append(lb); self.rub.append(ub)

    def solve(self, time_limit, gap):
        lp = highspy.HighsLp()
        lp.num_col_, lp.num_row_ = len(self.cost), len(self.rlb)
        lp.col_cost_, lp.col_lower_, lp.col_upper_ = np.array(self.cost), np.array(self.lb), np.array(self.ub)
        lp.row_lower_, lp.row_upper_ = np.array(self.rlb), np.array(self.rub)
        lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
        lp.a_matrix_.start_, lp.a_matrix_.index_ = np.array(self.rstart, dtype=np.int32), np.array(self.ridx, dtype=np.int32)
        lp.a_matrix_.value_ = np.array(self.rval)
        lp.a_matrix_.num_col_, lp.a_matrix_.num_row_ = lp.num_col_, lp.num_row_
        lp.integrality_ = self.integ
        h = highspy.Highs()
        h.setOptionValue('output_flag', False)
        h.setOptionValue('time_limit', float(time_limit))
        h.setOptionValue('mip_rel_gap', float(gap))
        h.passModel(lp)
        h.run(); self.nonopt = False
        st = h.getModelStatus()
        ok = st == highspy.HighsModelStatus.kOptimal
        # 時間到但有可行解也接受
        if not ok and h.getInfo().primal_solution_status == 2:
            ok = True; self.nonopt = True
        return (np.array(h.getSolution().col_value) if ok else None)


def make_milp_plan(SET, relax=False, stats=STATS):
    """relax=True：拿掉所有二元變數（等同 LP 版），用來對照。"""
    excl = _setf(SET, 'MILP_充放電互斥_1開0關', 1) > 0 and not relax
    pmin = 0 if relax else _setf(SET, 'MILP_最小充放電功率kW', 0)
    nsw = None if relax else _setf(SET, 'MILP_每日充放電切換次數上限', None)
    tlim = _setf(SET, 'MILP_求解時間上限秒', 10)
    gap = _setf(SET, 'MILP_最佳性間隙%', 0.1) / 100

    def milp_plan(C, k0, E0, Lf, PVf, spread, Lx, pv1x, eEnd, floor, Eref=None, lamS=0.0, local=False, cc=None):
        """與 ems_dispatch.lp_plan 同介面，回傳 dict(p, E, L)。"""
        cc = C['contract'] if cc is None else cc
        H = N - k0
        Emin, Emax = C['emin'] * C['cap'], C['emax'] * C['cap']; P, eta = C['pmax'], C['eta']
        m = Model()
        K = m.var(lb=float(floor), cost=C['lamP'])
        o1 = m.var(ub=cc * C['ovBand'], cost=C['dprice'] * C['ov1'])
        o2 = m.var(cost=C['dprice'] * C['ov2'])
        es = m.var(cost=C['lamEnd'])
        m.row([(o1, 1), (o2, 1), (K, -1)], lb=-cc)
        cs, ds, Es = [], [], []
        yc_prev = yd_prev = None; W = []
        for j in range(H):
            k = j + k0
            g = m.var(cost=C['price'][k] * DT)
            c = m.var(ub=P); d = m.var(ub=P, cost=C['cdeg'] * DT)
            u = m.var(ub=max(0.0, float(PVf[k])))
            b = m.var(cost=C['lamB'] * DT)
            E = m.var(lb=Emin, ub=Emax)
            m.row([(g, 1), (c, -1), (d, 1), (u, -1)], lb=float(Lf[k] - PVf[k]), ub=float(Lf[k] - PVf[k]))   # (1)
            if j:
                m.row([(E, 1), (c, -eta * DT), (d, DT / eta), (Es[-1], -1)], lb=0, ub=0)                    # (2)
            else:
                m.row([(E, 1), (c, -eta * DT), (d, DT / eta)], lb=float(E0), ub=float(E0))
            m.row([(K, 1), (g, -1)], lb=float(spread[k] if spread is not None else 0))                       # (3)
            m.row([(c, 1), (d, -1), (b, -1)], ub=float(C['base0'] - (Lx[k] - pv1x[k])))                     # (5)
            if Eref is not None:
                ep = m.var(cost=lamS); em = m.var(cost=lamS)
                m.row([(E, 1), (ep, -1), (em, 1)], lb=float(Eref[k]), ub=float(Eref[k]))
            if local:
                m.row([(d, 1), (c, -1)], ub=float(max(0, Lx[k] - pv1x[k])))
            if excl or pmin > 0 or nsw is not None:                                                         # (7)(8)
                yc = m.var(ub=1, binary=True); yd = m.var(ub=1, binary=True)
                m.row([(c, 1), (yc, -P)], ub=0); m.row([(d, 1), (yd, -P)], ub=0)
                m.row([(yc, 1), (yd, 1)], ub=1)
                if pmin > 0:
                    m.row([(c, 1), (yc, -pmin)], lb=0); m.row([(d, 1), (yd, -pmin)], lb=0)
                if nsw is not None:                                                                         # (9)
                    w = m.var(ub=1, binary=True); W.append(w)
                    if yc_prev is not None:
                        m.row([(w, 1), (yc, -1), (yc_prev, 1)], lb=0); m.row([(w, 1), (yd, -1), (yd_prev, 1)], lb=0)
                    else:
                        m.row([(w, 1), (yc, -1)], lb=0); m.row([(w, 1), (yd, -1)], lb=0)
                yc_prev, yd_prev = yc, yd
            cs.append(c); ds.append(d); Es.append(E)
        if W:
            m.row([(w, 1) for w in W], ub=float(nsw))
        m.row([(Es[-1], 1), (es, 1)], lb=float(min(Emax, eEnd)))                                             # (6)
        t0 = time.time(); x = m.solve(tlim, gap)
        stats['solves'] += 1; stats['time'] += time.time() - t0; stats['nonopt'] += m.nonopt
        if x is None:
            return None
        p = np.zeros(N); Ev = np.full(N, np.nan)
        for j in range(H):
            p[j + k0] = x[ds[j]] - x[cs[j]]; Ev[j + k0] = x[Es[j]]
            if min(x[ds[j]], x[cs[j]]) > 1e-3:
                stats['simul'] += 1; stats['simul_kwh'] = stats.get('simul_kwh', 0) + min(x[ds[j]], x[cs[j]]) * DT
        return dict(p=p, E=Ev, L=x[K])

    return milp_plan


def count_simul_lp(SET, C, RD):
    """LP 日前排程（S3）有幾個時段同時充放電、燒掉多少 kWh。"""
    st = dict(solves=0, time=0.0, nonopt=0, simul=0, simul_kwh=0.0)
    U = RD['U']; LOADfc = RD['Lfc']; PVfc = RD['pv_fc1'] + RD['pv_fc2']; PVlo = RD['pv_lo1'] + RD['pv_lo2']
    spread = np.maximum(0, (RD['Lhi'] - LOADfc) + (PVfc - PVlo)) if C['useP90'] > 0 else np.zeros(N)
    make_milp_plan(SET, relax=True, stats=st)(C, 0, C['e0'] * C['cap'], LOADfc, PVfc, spread, U['itee']['fc'],
                                              RD['pv_fc1'], C['eend'] * C['cap'], C['monthPeak'])
    return st['simul'], st['simul_kwh']


def rows_of(d, C, SC, solver):
    out = []
    for s in SC.values():
        tot = s['basic'] + s['energy_cost'] + s['surcharge']
        out.append(dict(日期=d, 求解器=solver, 情境=s['name'], 契約kW=C['contract'], 當月已發生最高需量kW=C['monthPeak'],
                        PCC最高需量kW=round(s['peak'], 1), 超約時段數=s['over_slots'], 基本電費日均元=round(s['basic']),
                        電能費元=round(s['energy_cost']), 超約附加費元=round(s['surcharge']), 合計元=round(tot),
                        老化成本元=round(s['degr_cost']), 等效循環次數=round(s['cycles'], 3), 日末SOC百分比=round(s['soc_end'], 1)))
    return out


def main():
    ap = argparse.ArgumentParser(description='A 區共享光儲 EMS — MILP 調度')
    ap.add_argument('--dir', default='.'); ap.add_argument('--date'); ap.add_argument('--contract', type=float)
    ap.add_argument('--out', default='MILP調度結果.csv'); ap.add_argument('--detail', help='輸出某一天 96 時段明細的 CSV 檔名')
    ap.add_argument('--compare', action='store_true', help='同時跑 LP 版做對照')
    a = ap.parse_args()
    J = lambda n: os.path.join(a.dir, n)
    SET = ED.load_settings(J('settings.csv'))
    days = ED.load_days(J('load.csv'), J('pv.csv'), J('history.csv'), SET)
    lp_plan_orig, milp_plan = ED.lp_plan, make_milp_plan(SET)
    rows, simul = [], []
    for d in sorted(days):
        if a.date and d != a.date: continue
        if a.compare:
            ED.lp_plan = lp_plan_orig
            C0, SC0, _ = ED.run_day(days[d], SET, a.contract)
            rows += rows_of(d, C0, SC0, 'LP')
            n, kwh = count_simul_lp(SET, C0, days[d]); simul.append((d, n, kwh))
        ED.lp_plan = milp_plan
        C, SC, da = ED.run_day(days[d], SET, a.contract)
        rows += rows_of(d, C, SC, 'MILP')
        line = [d, f"CC {C['contract']:.0f}", f"月峰 {C['monthPeak']}"]
        line += [f"{s['name']} {s['peak']:.0f}kW/{s['basic'] + s['energy_cost'] + s['surcharge']:,.0f}" for s in SC.values()]
        print('  '.join(line), flush=True)
        if a.detail and a.date:
            det = pd.DataFrame({'時段': [f'{int(t):02d}:{int(t % 1 * 60):02d}' for t in ED.T], '電價': C['price'],
                                '日前ESS指令kW(正=放電)': da['p'].round(1)})
            for k in ('S3', 'S4', 'S4L', 'Sst'):
                det[f'{SC[k]["name"]}_ESSkW'] = SC[k]['p'].round(1); det[f'{SC[k]["name"]}_SOC%'] = SC[k]['soc'].round(1)
                det[f'{SC[k]["name"]}_PCCkW'] = SC[k]['pcc'].round(1)
            det.to_csv(a.detail, index=False, encoding='utf-8-sig')
    ED.lp_plan = lp_plan_orig
    df = pd.DataFrame(rows); df.to_csv(a.out, index=False, encoding='utf-8-sig')
    cols = ['基本電費日均元', '電能費元', '超約附加費元', '合計元', '老化成本元', '超約時段數']
    print('\n各情境合計（元）')
    print(df.groupby(['情境', '求解器'], sort=False)[cols].sum().to_string())
    print(f"\nMILP 求解 {STATS['solves']} 次，共 {STATS['time']:.1f} 秒（平均 {STATS['time'] / max(1, STATS['solves']) * 1000:.0f} ms），"
          f"未達最佳（時間上限）{STATS['nonopt']} 次，MILP 解中同時充放電時段 {STATS['simul']} 個")
    if simul:
        n = sum(x[1] for x in simul); kwh = sum(x[2] for x in simul)
        print(f"LP 日前排程（S3）同時充放電：{n} 個時段、{kwh:.1f} kWh（MILP 為 0）")
        for d, k, e in simul:
            if k: print(f'  {d}: {k} 時段, {e:.1f} kWh')
    print(f'\n輸出：{a.out}')


if __name__ == '__main__':
    main()
