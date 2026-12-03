# 字段字典 · F10 接口映射 × 健康尺度

> 本文件是 scripts/ 取数与 Claude 判读的公共契约。字段名以东财 F10 官方接口为准
> (2026-12-03 用 300432 实测逐字段核对,与同花顺 F10 导出 xls 完全一致)。
> 三个接口均为免费、无鉴权、无额度:
> `https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_F10_FINANCE_XXX&...`

## 接口与公共参数

```
RPT_F10_FINANCE_GBALANCE   资产负债表(319 字段,非空约 116)
RPT_F10_FINANCE_GINCOME    利润表
RPT_F10_FINANCE_GCASHFLOW  现金流量表(注意:销售收现字段名是 SALES_SERVICES)

公共参数:
  filter=(SECUCODE="300432.SH")        北交所后缀 .BJ,深市 .SZ
  sortColumns=REPORT_DATE&sortTypes=-1  按报告期倒序
  pageSize=8                            一次拉近 8 期(够差分 7 个单季+同比对照)
  source=HSF10&client=PC
```

返回 envelope:`{"result":{"data":[{...},{...}],"count":N}}`,`result.data[0]` 为最新报告期。
每张表都自带元字段:`REPORT_DATE`(期末)、`REPORT_TYPE`(三季报等)、`NOTICE_DATE`(披露日)、`UPDATE_DATE`——披露日可用于"新披露自动体检"。

## 字段映射表(标准名 → F10 字段)

### 利润表(GINCOME,累计口径,需差分)

| 标准名 | F10 字段 | 备注 |
|---|---|---|
| 营业收入 | `TOTAL_OPERATE_INCOME` | 单季差分 |
| 营业成本 | `OPERATE_COST` | 单季差分;单季毛利率=1-单季成本/单季收入 |
| 归母净利润 | `PARENT_NETPROFIT` | 单季差分 |
| 扣非归母 | `DEDUCT_PARENT_NETPROFIT` | 单季差分;扣非占比=扣非/归母 |
| 净利润 | `NETPROFIT` | 少数股东占比高时与归母对照 |
| 利息费用 | `INTEREST_EXPENSES` | 有息负债的代价,毛利率爬升是否盖过它 |

### 现金流量表(GCASHFLOW,累计口径,需差分)

| 标准名 | F10 字段 | 备注 |
|---|---|---|
| **销售商品收现** | `SALES_SERVICES` | ⚠️ 不是 SALE_GOODS_SERVICES(该字段恒空);收现比=它/营业收入 |
| 经营现金流净额 | `NETCASH_OPERATE` | 净现比=它/净利润 |
| 购建固定资产等支付 | `CONSTRUCT_LONG_ASSET` | 资本开支;与经营净额对比=扩张的自我造血率 |
| 投资活动净额 | `NETCASH_INVEST` | |
| 筹资活动净额 | `NETCASH_FINANCE` | 与经营+投资拼出资金三腿全景 |
| 取得借款/偿还债务/吸收投资 | `RECEIVE_LOAN_CASH` / `PAY_DEBT_CASH` / `ACCEPT_INVEST_CASH` | 借款滚动与定增探测 |
| 汇率影响 | `RATE_CHANGE_EFFECT` | 出口型企业非零时提示汇兑敞口 |

### 资产负债表(GBALANCE,时点口径,永不差分)

| 标准名 | F10 字段 | 备注 |
|---|---|---|
| 货币资金 | `MONETARYFUNDS` | |
| 短期借款 | `SHORT_LOAN` | 短债=SHORT_LOAN+NONCURRENT_LIAB_1YEAR |
| 一年内到期非流动负债 | `NONCURRENT_LIAB_1YEAR` | |
| 长期借款 | `LONG_LOAN` | 有息负债=短债+LONG_LOAN(本族口径,不含租赁负债,标注即可) |
| 应收账款 | `ACCOUNTS_RECE` | 增速 vs 营收增速 |
| 存货 | `INVENTORY` | 增速 vs 营收增速 |
| 合同负债 | `CONTRACT_LIAB` | 行业定制字段(订单能见度) |
| 应付票据及应付账款 | `NOTE_ACCOUNTS_PAYABLE` | 无息占款主力;应付票据占比高=刚性兑付压力 |
| 未分配利润 | `UNASSIGN_RPOFIT` | 差额法倒推单季净利(缺利润表时兜底) |
| 资本公积 / 股本 | `CAPITAL_RESERVE` / `SHARE_CAPITAL` | 定增探测:Δ资本公积/Δ股本≈发行价 |
| 资产总计 / 负债合计 / 归母权益 | `TOTAL_ASSETS` / `TOTAL_LIABILITIES` / `TOTAL_PARENT_EQUITY` | 有息负债率=有息/TOTAL_ASSETS |

每张表明细字段均自带 `*_YOY` 同比后缀字段,可直接引用做交叉验证。

## 同花顺 xls 通道行名映射(parse_xls.py 消费)

| 标准名 | xls 行名(去空格后) |
|---|---|
| 营业收入 / 营业成本 | `营业收入` / `营业成本` |
| 归母 / 扣非 | `归属于母公司普通股股东的净利润` / `归属于母公司普通股股东的扣除非经常性损益的净利润` |
| 销售收现 / 经营净额 | `销售商品、提供劳务收到的现金` / `经营活动产生的现金流量净额` |
| 资本开支 | `购建固定资产、无形资产及其他长期资产所支付的现金` |
| 货币资金 / 短借 / 一年内到期 / 长借 | `货币资金` / `短期借款` / `一年内到期的非流动负债` / `长期借款` |
| 应收 / 存货 / 合同负债 | `应收账款` / `存货` / `合同负债` |
| 未分配利润 / 资本公积 / 股本 | `未分配利润` / `资本公积` / `股本` |

## 健康尺度速查(判读时 Claude 引用)

| 比率 | 公式 | 及格 | 优秀 | 红灯 |
|---|---|---|---|---|
| 净现比 | NETCASH_OPERATE/NETPROFIT(同期) | ≈1 | >1.5 | <0.5 |
| 收现比 | SALES_SERVICES/TOTAL_OPERATE_INCOME(同期) | ≈1 | >1.1 | 持续<0.8 |
| 扣非占比 | DEDUCT/PARENT(同期) | >80% | >90% | <70% |
| 现金覆盖短债 | MONETARYFUNDS/短债 | >1 | >1.5 | <1(须月均经营净额可续) |
| 单季营收增速(族线) | 单季同比 | >40% 高增 | — | 增速环比停滞=见顶预警 |
| 应收/存货纪律 | 两者增速 vs 营收增速 | 持平或更低 | — | 持续高于营收增速 |

注:净现比/收现比在累计口径下计算即可(分子分母同为累计,比值与单季口径基本一致);毛利率必须单季差分后计算。
