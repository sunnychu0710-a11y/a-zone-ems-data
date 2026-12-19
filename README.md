# a-zone-ems-data
A區光儲儀表板數據

## 調度模型

| 檔案 | 說明 |
|---|---|
| `ems_dispatch.py` | LP 版（HiGHS）：S0～S4、S4 不共享、S*，以實測閉環結算 |
| `ems_milp.py` | MILP 版：同一套資料與結算，排程加二元變數（充放電互斥、最小出力、每日切換次數上限） |

```bash
pip install highspy pandas numpy
python ems_milp.py                         # 全部預測日 → MILP調度結果.csv
python ems_milp.py --date 2026-09-29 --detail 明細.csv   # 單日＋96 時段明細
python ems_milp.py --compare               # 同時跑 LP，輸出對照
```

MILP 參數在 `settings.csv`「排程模型」分類的 `MILP_*` 項目。
