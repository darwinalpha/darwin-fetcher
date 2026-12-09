# tufile 数据类型说明

> 本文说明 `src/darwin_fetcher/config/adapters/tufile.json` 中 185 个数据类型的含义、分片键与字段。字段清单取自本地归档中每个 API 第一个 parquet 文件的 schema（采集器写入的 `_tushare_api`、`_downloaded_at`、`_shard_label` 三个元数据列在所有数据集均存在，下文不再逐一列出）。

## 1. 分片与路径约定

| 分片方式 | 含义 | path_dir | filename | 触发参数 |
|---|---|---|---|---|
| date | 单交易日截面；member 由 `trade_date` 定位 | `{source}/{type}/{date_c}`（默认） | `{date_c}` | `--date` |
| keyed | 单标的/单键值；member 由标的或键定位 | `{source}/{type}/20260101` | `{symbol}` | `--symbol`（loop `loop_tufile_keys`） |
| range | 日期区间；member 由起止日期同时定位 | `{source}/{type}/{start_date_c}_{end_date_c}` | `{start_date_c}` | `--start-date` + `--end-date` |
| static | 归档内只有单个静态分片（`__all` / `__none` / 固定后缀）；沿用默认 `date` 路径，member 不含占位符 | `{source}/{type}/{date_c}`（默认） | `{date_c}` | `--date`（仅用于路径日期） |

说明：

- keyed 类型显式使用固定 `path_dir={source}/{type}/20260101`（日期形状的常量目录名，仅用于统一路径规范，不代表数据日期）；range 类型显式使用 `{start_date_c}_{end_date_c}`；其余类型沿用全局默认，配置中未重复写。
- `daily_basic` 归档（1.6 GB）不是有效 gzip，无法读取 schema；其配置按 `trade_date` 预置，字段参考 Tushare `daily_basic` 接口。
- 所有 parquet 均为 Tushare 原始字段，字段单位为 Tushare 接口约定（如 A 股 `vol` 为手、`amount` 为千元）。

## 2. 类型明细

### fund

#### fund_adj

- **数据**：基金复权因子（Tushare `fund_adj`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `fund_adj/data/fund_adj__ts_code={symbol}.parquet`。
- **字段**：3 列：`ts_code`、`trade_date`、`adj_factor`。样本 member `fund_adj__ts_code=150001.SZ.parquet`，首片 1919 行。

#### fund_basic

- **数据**：基金基本信息（按市场）（Tushare `fund_basic`）。
- **分片**：keyed；分片键 `market`；归档 member 模板 `fund_basic/data/fund_basic__market={symbol}.parquet`。
- **字段**：25 列：`ts_code`、`name`、`management`、`custodian`、`fund_type`、`found_date`、`due_date`、`list_date`、`issue_date`、`delist_date`、`issue_amount`、`m_fee`、`c_fee`、`duration_year`、`p_value`、`min_amount`、`exp_return`、`benchmark`、`status`、`invest_type`、`type`、`trustee`、`purc_startdate`、`redm_startdate`、`market`。样本 member `fund_basic__market=E.parquet`，首片 2624 行。

#### fund_company

- **数据**：基金管理公司信息（Tushare `fund_company`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `fund_company/data/fund_company__all.parquet`。
- **字段**：17 列：`name`、`shortname`、`province`、`city`、`address`、`phone`、`office`、`website`、`chairman`、`manager`、`reg_capital`、`setup_date`、`end_date`、`employees`、`main_business`、`org_code`、`credit_code`。样本 member `fund_company__all.parquet`，首片 15279 行。

#### fund_daily

- **数据**：基金日线行情（Tushare `fund_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `fund_daily/data/fund_daily__trade_date={date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`pre_close`、`open`、`high`、`low`、`close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `fund_daily__trade_date=20000104.parquet`，首片 24 行。

#### fund_div

- **数据**：基金分红（按公告日期）（Tushare `fund_div`）。
- **分片**：keyed；分片键 `ann_date`；归档 member 模板 `fund_div/data/fund_div__ann_date={symbol}.parquet`。
- **字段**：16 列：`ts_code`、`ann_date`、`imp_anndate`、`base_date`、`div_proc`、`record_date`、`ex_date`、`pay_date`、`earpay_date`、`net_ex_date`、`div_cash`、`base_unit`、`ear_distr`、`ear_amount`、`account_date`、`base_year`。样本 member `fund_div__ann_date=20000313.parquet`，首片 2 行。

#### fund_factor_pro

- **数据**：基金专业因子（Tushare `fund_factor_pro`）。
- **分片**：static；分片键 `静态（trade_date）`；归档 member 模板 `fund_factor_pro/data/fund_factor_pro__trade_date.parquet`。
- **字段**：90 列：`ts_code`、`trade_date`、`trade_date_doris`、`open`、`high`、`low`、`close`、`pre_close`、`change`、`pct_change`、`vol`、`amount`、`asi_bfq`、`asit_bfq`、`atr_bfq`、`bbi_bfq`、`bias1_bfq`、`bias2_bfq`、`bias3_bfq`、`boll_lower_bfq`、`boll_mid_bfq`、`boll_upper_bfq`、`brar_ar_bfq`、`brar_br_bfq`、`cci_bfq`、`cr_bfq`、`dfma_dif_bfq`、`dfma_difma_bfq`、`dmi_adx_bfq`、`dmi_adxr_bfq`、`dmi_mdi_bfq`、`dmi_pdi_bfq`、`downdays`、`updays`、`dpo_bfq`、`madpo_bfq`、`ema_bfq_10`、`ema_bfq_20`、`ema_bfq_250`、`ema_bfq_30`、`ema_bfq_5`、`ema_bfq_60`、`ema_bfq_90`、`emv_bfq`、`maemv_bfq`、`expma_12_bfq`、`expma_50_bfq`、`kdj_bfq`、`kdj_d_bfq`、`kdj_k_bfq`、`ktn_down_bfq`、`ktn_mid_bfq`、`ktn_upper_bfq`、`lowdays`、`topdays`、`ma_bfq_10`、`ma_bfq_20`、`ma_bfq_250`、`ma_bfq_30`、`ma_bfq_5`、`ma_bfq_60`、`ma_bfq_90`、`macd_bfq`、`macd_dea_bfq`、`macd_dif_bfq`、`mass_bfq`、`ma_mass_bfq`、`mfi_bfq`、`mtm_bfq`、`mtmma_bfq`、`obv_bfq`、`psy_bfq`、`psyma_bfq`、`roc_bfq`、`maroc_bfq`、`rsi_bfq_12`、`rsi_bfq_24`、`rsi_bfq_6`、`taq_down_bfq`、`taq_mid_bfq`、`taq_up_bfq`、`trix_bfq`、`trma_bfq`、`vr_bfq`、`wr_bfq`、`wr1_bfq`、`xsii_td1_bfq`、`xsii_td2_bfq`、`xsii_td3_bfq`、`xsii_td4_bfq`。样本 member `fund_factor_pro__trade_date.parquet`，首片 2020 行。

#### fund_manager

- **数据**：基金经理信息（Tushare `fund_manager`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `fund_manager/data/fund_manager__all.parquet`。
- **字段**：10 列：`ts_code`、`ann_date`、`name`、`gender`、`birth_year`、`edu`、`nationality`、`begin_date`、`end_date`、`resume`。样本 member `fund_manager__all.parquet`，首片 5000 行。

#### fund_nav

- **数据**：基金单位净值/累计净值（Tushare `fund_nav`）。
- **分片**：keyed；分片键 `nav_date`；归档 member 模板 `fund_nav/data/fund_nav__nav_date={symbol}.parquet`。
- **字段**：10 列：`ts_code`、`ann_date`、`nav_date`、`unit_nav`、`accum_nav`、`accum_div`、`net_asset`、`total_netasset`、`adj_nav`、`update_flag`。样本 member `fund_nav__nav_date=20000107.parquet`，首片 22 行。

#### fund_portfolio

- **数据**：基金持仓组合（Tushare `fund_portfolio`）。
- **分片**：keyed；分片键 `period`；归档 member 模板 `fund_portfolio/data/fund_portfolio__period={symbol}.parquet`。
- **字段**：8 列：`ts_code`、`ann_date`、`end_date`、`symbol`、`mkv`、`amount`、`stk_mkv_ratio`、`stk_float_ratio`。样本 member `fund_portfolio__period=20000331.parquet`，首片 410 行。

#### fund_share

- **数据**：基金份额变动（Tushare `fund_share`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `fund_share/data/fund_share__trade_date={date_c}.parquet`。
- **字段**：5 列：`ts_code`、`trade_date`、`fd_share`、`fund_type`、`market`。样本 member `fund_share__trade_date=20000110.parquet`，首片 4 行。

### futures

#### futures_basic

- **数据**：期货合约基础信息（按交易所）（Tushare `fut_basic`）。
- **分片**：keyed；分片键 `exchange`；归档 member 模板 `fut_basic/data/fut_basic__exchange={symbol}.parquet`。
- **字段**：15 列：`ts_code`、`symbol`、`exchange`、`name`、`fut_code`、`multiplier`、`trade_unit`、`per_unit`、`quote_unit`、`quote_unit_desc`、`d_mode_desc`、`list_date`、`delist_date`、`d_month`、`last_ddate`。样本 member `fut_basic__exchange=CFFEX.parquet`，首片 708 行。

#### futures_daily

- **数据**：期货日线行情（Tushare `fut_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `fut_daily/data/fut_daily__trade_date={date_c}.parquet`。
- **字段**：15 列：`ts_code`、`trade_date`、`pre_close`、`pre_settle`、`open`、`high`、`low`、`close`、`settle`、`change1`、`change2`、`vol`、`amount`、`oi`、`oi_chg`。样本 member `fut_daily__trade_date=20000104.parquet`，首片 39 行。

#### futures_holding

- **数据**：期货持仓排名（Tushare `fut_holding`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `fut_holding/data/fut_holding__trade_date={date_c}.parquet`。
- **字段**：9 列：`trade_date`、`symbol`、`broker`、`vol`、`vol_chg`、`long_hld`、`long_chg`、`short_hld`、`short_chg`。样本 member `fut_holding__trade_date=20020107.parquet`，首片 208 行。

#### futures_mapping

- **数据**：期货主力连续合约映射（Tushare `fut_mapping`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `fut_mapping/data/fut_mapping__none.parquet`。
- **字段**：3 列：`ts_code`、`trade_date`、`mapping_ts_code`。样本 member `fut_mapping__none.parquet`，首片 5000 行。

#### futures_settle

- **数据**：期货结算参数（Tushare `fut_settle`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `fut_settle/data/fut_settle__trade_date={date_c}.parquet`。
- **字段**：10 列：`ts_code`、`trade_date`、`settle`、`trading_fee_rate`、`trading_fee`、`delivery_fee`、`b_hedging_margin_rate`、`s_hedging_margin_rate`、`long_margin_rate`、`short_margin_rate`。样本 member `fut_settle__trade_date=20120104.parquet`，首片 64 行。

#### futures_weekly_detail

- **数据**：期货周/月详情（Tushare `fut_weekly_detail`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `fut_weekly_detail/data/fut_weekly_detail__all.parquet`。
- **字段**：17 列：`exchange`、`prd`、`name`、`vol`、`vol_yoy`、`amount`、`amout_yoy`、`cumvol`、`cumvol_yoy`、`cumamt`、`cumamt_yoy`、`open_interest`、`interest_wow`、`mc_close`、`close_wow`、`week`、`week_date`。样本 member `fut_weekly_detail__all.parquet`，首片 4000 行。

#### futures_weekly_monthly

- **数据**：期货周月行情（Tushare `fut_weekly_monthly`）。
- **分片**：static；分片键 `静态（freq_weekly）`；归档 member 模板 `fut_weekly_monthly/data/fut_weekly_monthly__freq_weekly.parquet`。
- **字段**：18 列：`ts_code`、`trade_date`、`end_date`、`freq`、`open`、`high`、`low`、`close`、`pre_close`、`settle`、`pre_settle`、`vol`、`amount`、`oi`、`oi_chg`、`exchange`、`change1`、`change2`。样本 member `fut_weekly_monthly__freq_weekly.parquet`，首片 6000 行。

#### futures_wsr

- **数据**：期货仓单日报（Tushare `fut_wsr`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `fut_wsr/data/fut_wsr__trade_date={date_c}.parquet`。
- **字段**：8 列：`trade_date`、`symbol`、`fut_name`、`warehouse`、`pre_vol`、`vol`、`vol_chg`、`unit`。样本 member `fut_wsr__trade_date=20060106.parquet`，首片 23 行。

### gold

#### gold_basic

- **数据**：上金所品种基础信息（Tushare `sge_basic`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `sge_basic/data/sge_basic__none.parquet`。
- **字段**：14 列：`ts_code`、`ts_name`、`trade_type`、`t_unit`、`p_unit`、`min_change`、`price_limit`、`min_vol`、`max_vol`、`trade_mode`、`margin_rate`、`liq_rate`、`trade_time`、`list_date`。样本 member `sge_basic__none.parquet`，首片 13 行。

#### gold_daily

- **数据**：上金所日线行情（按日期区间）（Tushare `sge_daily`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `sge_daily/data/sge_daily__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：14 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`price_avg`、`change`、`pct_change`、`vol`、`amount`、`oi`、`settle_vol`、`settle_dire`。样本 member `sge_daily__none.parquet`，首片 2000 行。

### macro

#### macro_cn_cpi

- **数据**：中国 CPI 居民消费价格指数（Tushare `cn_cpi`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cn_cpi/data/cn_cpi__all.parquet`。
- **字段**：13 列：`month`、`nt_val`、`nt_yoy`、`nt_mom`、`nt_accu`、`town_val`、`town_yoy`、`town_mom`、`town_accu`、`cnt_val`、`cnt_yoy`、`cnt_mom`、`cnt_accu`。样本 member `cn_cpi__all.parquet`，首片 509 行。

#### macro_cn_gdp

- **数据**：中国 GDP 国内生产总值（Tushare `cn_gdp`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cn_gdp/data/cn_gdp__all.parquet`。
- **字段**：9 列：`quarter`、`gdp`、`gdp_yoy`、`pi`、`pi_yoy`、`si`、`si_yoy`、`ti`、`ti_yoy`。样本 member `cn_gdp__all.parquet`，首片 176 行。

#### macro_cn_m

- **数据**：中国货币供应量（Tushare `cn_m`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cn_m/data/cn_m__all.parquet`。
- **字段**：10 列：`month`、`m0`、`m0_yoy`、`m0_mom`、`m1`、`m1_yoy`、`m1_mom`、`m2`、`m2_yoy`、`m2_mom`。样本 member `cn_m__all.parquet`，首片 580 行。

#### macro_cn_pmi

- **数据**：中国 PMI 采购经理指数（Tushare `cn_pmi`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cn_pmi/data/cn_pmi__all.parquet`。
- **字段**：65 列：`PMI010300`、`PMI010502`、`PMI020501`、`PMI010100`、`PMI010800`、`PMI011500`、`PMI020100`、`PMI020102`、`PMI010803`、`PMI020601`、`PMI010403`、`PMI020600`、`PMI021000`、`PMI030000`、`PMI010400`、`PMI011200`、`PMI012000`、`PMI020101`、`PMI020602`、`PMI020900`、`PMI010200`、`PMI010500`、`PMI010503`、`PMI011900`、`PMI020201`、`ID`、`PMI010501`、`PMI010703`、`PMI011100`、`PMI020400`、`PMI020800`、`MONTH`、`PMI010402`、`PMI011300`、`PMI011600`、`PMI020301`、`PMI010600`、`PMI010702`、`CREATE_TIME`、`PMI010602`、`PMI010603`、`PMI010801`、`PMI010900`、`PMI011000`、`PMI011400`、`PMI011700`、`CREATE_BY`、`PMI010000`、`PMI010802`、`PMI020402`、`PMI020502`、`UPDATE_BY`、`PMI010701`、`PMI020200`、`PMI020401`、`UPDATE_TIME`、`PMI010601`、`PMI010700`、`PMI011800`、`PMI020300`、`PMI020302`、`PMI020500`、`PMI020700`、`PMI010401`、`PMI020202`。样本 member `cn_pmi__all.parquet`，首片 257 行。

#### macro_cn_ppi

- **数据**：中国 PPI 工业生产者价格指数（Tushare `cn_ppi`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cn_ppi/data/cn_ppi__all.parquet`。
- **字段**：31 列：`month`、`ppi_yoy`、`ppi_mp_yoy`、`ppi_mp_qm_yoy`、`ppi_mp_rm_yoy`、`ppi_mp_p_yoy`、`ppi_cg_yoy`、`ppi_cg_f_yoy`、`ppi_cg_c_yoy`、`ppi_cg_adu_yoy`、`ppi_cg_dcg_yoy`、`ppi_mom`、`ppi_mp_mom`、`ppi_mp_qm_mom`、`ppi_mp_rm_mom`、`ppi_mp_p_mom`、`ppi_cg_mom`、`ppi_cg_f_mom`、`ppi_cg_c_mom`、`ppi_cg_adu_mom`、`ppi_cg_dcg_mom`、`ppi_accu`、`ppi_mp_accu`、`ppi_mp_qm_accu`、`ppi_mp_rm_accu`、`ppi_mp_p_accu`、`ppi_cg_accu`、`ppi_cg_f_accu`、`ppi_cg_c_accu`、`ppi_cg_adu_accu`、`ppi_cg_dcg_accu`。样本 member `cn_ppi__all.parquet`，首片 416 行。

#### macro_eco_cal

- **数据**：全球经济日历（Tushare `eco_cal`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `eco_cal/data/eco_cal__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：8 列：`date`、`time`、`currency`、`country`、`event`、`value`、`pre_value`、`fore_value`。样本 member `eco_cal__none.parquet`，首片 100 行。

#### macro_hibor

- **数据**：香港银行同业拆息 HIBOR（Tushare `hibor`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `hibor/data/hibor__trade_date={date_c}.parquet`。
- **字段**：9 列：`date`、`on`、`1w`、`2w`、`1m`、`2m`、`3m`、`6m`、`12m`。样本 member `hibor__trade_date=20000104.parquet`，首片 3957 行。

#### macro_libor

- **数据**：伦敦银行同业拆息 LIBOR（Tushare `libor`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `libor/data/libor__trade_date={date_c}.parquet`。
- **字段**：9 列：`date`、`curr_type`、`on`、`1w`、`1m`、`2m`、`3m`、`6m`、`12m`。样本 member `libor__trade_date=20000104.parquet`，首片 4000 行。

#### macro_repo_daily

- **数据**：回购利率日行情（Tushare `repo_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `repo_daily/data/repo_daily__trade_date={date_c}.parquet`。
- **字段**：12 列：`ts_code`、`trade_date`、`repo_maturity`、`pre_close`、`open`、`high`、`low`、`close`、`weight`、`weight_r`、`amount`、`num`。样本 member `repo_daily__trade_date=20260506.parquet`，首片 47 行。

#### macro_shibor

- **数据**：上海银行间同业拆放利率 SHIBOR（Tushare `shibor`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `shibor/data/shibor__trade_date={date_c}.parquet`。
- **字段**：9 列：`date`、`on`、`1w`、`2w`、`1m`、`3m`、`6m`、`9m`、`1y`。样本 member `shibor__trade_date=20000104.parquet`，首片 2000 行。

#### macro_shibor_lpr

- **数据**：LPR 贷款市场报价利率（Tushare `shibor_lpr`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `shibor_lpr/data/shibor_lpr__trade_date={date_c}.parquet`。
- **字段**：3 列：`date`、`1y`、`5y`。样本 member `shibor_lpr__trade_date=20000104.parquet`，首片 1527 行。

#### macro_shibor_quote

- **数据**：SHIBOR 报价明细（Tushare `shibor_quote`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `shibor_quote/data/shibor_quote__trade_date={date_c}.parquet`。
- **字段**：18 列：`date`、`bank`、`on_b`、`on_a`、`1w_b`、`1w_a`、`2w_b`、`2w_a`、`1m_b`、`1m_a`、`3m_b`、`3m_a`、`6m_b`、`6m_a`、`9m_b`、`9m_a`、`1y_b`、`1y_a`。样本 member `shibor_quote__trade_date=20000104.parquet`，首片 4000 行。

### options

#### options_basic

- **数据**：期权合约基础信息（按交易所）（Tushare `opt_basic`）。
- **分片**：keyed；分片键 `exchange`；归档 member 模板 `opt_basic/data/opt_basic__exchange={symbol}.parquet`。
- **字段**：20 列：`ts_code`、`symbol`、`exchange`、`name`、`per_unit`、`opt_code`、`opt_type`、`call_put`、`exercise_type`、`exercise_price`、`opt_multiplier`、`s_month`、`maturity_date`、`list_price`、`list_date`、`delist_date`、`last_edate`、`last_ddate`、`quote_unit`、`min_price_chg`。样本 member `opt_basic__exchange=CFFEX.parquet`，首片 9782 行。

#### options_daily

- **数据**：期权日线行情（Tushare `opt_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `opt_daily/data/opt_daily__trade_date={date_c}.parquet`。
- **字段**：13 列：`ts_code`、`trade_date`、`exchange`、`pre_settle`、`pre_close`、`open`、`high`、`low`、`close`、`settle`、`vol`、`amount`、`oi`。样本 member `opt_daily__trade_date=20150209.parquet`，首片 40 行。

### stock（A股/港股/美股/指数等）

#### stock_account

- **数据**：A股账户统计（每周新增/期末持有/交易）（Tushare `stk_account`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `stk_account/data/stk_account__none.parquet`。
- **字段**：5 列：`date`、`weekly_new`、`total`、`weekly_hold`、`weekly_trade`。样本 member `stk_account__none.parquet`，首片 192 行。

#### stock_adj_daily

- **数据**：A股复权因子（Tushare `adj_factor`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `adj_factor/data/adj_factor__trade_date={date_c}.parquet`。
- **字段**：3 列：`ts_code`、`trade_date`、`adj_factor`。样本 member `adj_factor__trade_date=20000104.parquet`，首片 925 行。

#### stock_ah_comparison

- **数据**：AH 股溢价对比（Tushare `stk_ah_comparison`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `stk_ah_comparison/data/stk_ah_comparison__none.parquet`。
- **字段**：11 列：`hk_code`、`ts_code`、`trade_date`、`hk_name`、`hk_pct_chg`、`hk_close`、`name`、`close`、`pct_chg`、`ah_comparison`、`ah_premium`。样本 member `stk_ah_comparison__none.parquet`，首片 1000 行。

#### stock_bak_basic

- **数据**：备用（bak）股票基础信息（Tushare `bak_basic`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `bak_basic/data/bak_basic__trade_date={date_c}.parquet`。
- **字段**：24 列：`trade_date`、`ts_code`、`name`、`industry`、`area`、`pe`、`float_share`、`total_share`、`total_assets`、`liquid_assets`、`fixed_assets`、`reserved`、`reserved_pershare`、`eps`、`bvps`、`pb`、`list_date`、`undp`、`per_undp`、`rev_yoy`、`profit_yoy`、`gpr`、`npr`、`holder_num`。样本 member `bak_basic__trade_date=20260506.parquet`，首片 5521 行。

#### stock_bak_daily

- **数据**：备用（bak）股票日线（Tushare `bak_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `bak_daily/data/bak_daily__trade_date={date_c}.parquet`。
- **字段**：31 列：`ts_code`、`trade_date`、`name`、`pct_change`、`close`、`change`、`open`、`high`、`low`、`pre_close`、`vol_ratio`、`turn_over`、`swing`、`vol`、`amount`、`selling`、`buying`、`total_share`、`float_share`、`pe`、`industry`、`area`、`float_mv`、`total_mv`、`avg_price`、`strength`、`activity`、`avg_turnover`、`attack`、`interval_3`、`interval_6`。样本 member `bak_daily__trade_date=20260506.parquet`，首片 5521 行。

#### stock_bc_bestotcqt

- **数据**：新三板最优做市报价（Tushare `bc_bestotcqt`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `bc_bestotcqt/data/bc_bestotcqt__trade_date={date_c}.parquet`。
- **字段**：2 列：`best_buy_price`、`best_sell_price`。样本 member `bc_bestotcqt__trade_date=20260506.parquet`，首片 643 行。

#### stock_bc_otcqt

- **数据**：新三板做市报价（Tushare `bc_otcqt`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `bc_otcqt/data/bc_otcqt__trade_date={date_c}.parquet`。
- **字段**：18 列：`TRADE_DATE`、`UPDATE_TIME`、`ID`、`QT_TIME`、`MATURITY`、`REMAIN_MATURITY`、`BOND_TYPE`、`UPDATE_BY`、`BID_BANK`、`BUY_PRICE`、`SELL_PRICE`、`SELL_YIELD`、`CREATE_TIME`、`CREATE_BY`、`TS_CODE`、`NAME`、`COUPON_RATE`、`BUY_YIELD`。样本 member `bc_otcqt__trade_date=20260501.parquet`，首片 149 行。

#### stock_block_trade

- **数据**：大宗交易明细（Tushare `block_trade`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `block_trade/data/block_trade__trade_date={date_c}.parquet`。
- **字段**：7 列：`ts_code`、`trade_date`、`price`、`vol`、`amount`、`buyer`、`seller`。样本 member `block_trade__trade_date=20020319.parquet`，首片 1 行。

#### stock_bond_blk

- **数据**：债券大宗交易（Tushare `bond_blk`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `bond_blk/data/bond_blk__none.parquet`。
- **字段**：6 列：`trade_date`、`ts_code`、`name`、`price`、`vol`、`amount`。样本 member `bond_blk__none.parquet`，首片 1000 行。

#### stock_bond_blk_detail

- **数据**：债券大宗交易明细（Tushare `bond_blk_detail`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `bond_blk_detail/data/bond_blk_detail__none.parquet`。
- **字段**：8 列：`trade_date`、`ts_code`、`name`、`price`、`vol`、`amount`、`buy_dp`、`sell_dp`。样本 member `bond_blk_detail__none.parquet`，首片 1000 行。

#### stock_broker_recommend

- **数据**：券商金股推荐（按月）（Tushare `broker_recommend`）。
- **分片**：keyed；分片键 `静态（month={symbol}）`；归档 member 模板 `broker_recommend/data/broker_recommend__month={symbol}.parquet`。
- **字段**：4 列：`month`、`broker`、`ts_code`、`name`。样本 member `broker_recommend__month=202003.parquet`，首片 98 行。

#### stock_bse_mapping

- **数据**：北交所代码映射（Tushare `bse_mapping`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `bse_mapping/data/bse_mapping__none.parquet`。
- **字段**：4 列：`name`、`o_code`、`n_code`、`list_date`。样本 member `bse_mapping__none.parquet`，首片 248 行。

#### stock_cb_basic

- **数据**：可转债基础信息（Tushare `cb_basic`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cb_basic/data/cb_basic__all.parquet`。
- **字段**：27 列：`ts_code`、`bond_full_name`、`bond_short_name`、`cb_type`、`cb_code`、`stk_code`、`stk_short_name`、`maturity`、`par`、`issue_price`、`issue_size`、`remain_size`、`value_date`、`maturity_date`、`rate_type`、`coupon_rate`、`add_rate`、`pay_per_year`、`list_date`、`delist_date`、`exchange`、`conv_start_date`、`conv_end_date`、`conv_stop_date`、`first_conv_price`、`conv_price`、`rate_clause`。样本 member `cb_basic__all.parquet`，首片 1134 行。

#### stock_cb_call

- **数据**：可转债赎回信息（Tushare `cb_call`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cb_call/data/cb_call__all.parquet`。
- **字段**：11 列：`ts_code`、`call_type`、`is_call`、`ann_date`、`call_date`、`call_price`、`call_price_tax`、`call_vol`、`call_amount`、`payment_date`、`call_reg_date`。样本 member `cb_call__all.parquet`，首片 2000 行。

#### stock_cb_daily

- **数据**：可转债日线行情（Tushare `cb_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `cb_daily/data/cb_daily__trade_date={date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`pre_close`、`open`、`high`、`low`、`close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `cb_daily__trade_date=20000104.parquet`，首片 3 行。

#### stock_cb_factor_pro

- **数据**：可转债专业因子（Tushare `cb_factor_pro`）。
- **分片**：static；分片键 `静态（trade_date）`；归档 member 模板 `cb_factor_pro/data/cb_factor_pro__trade_date.parquet`。
- **字段**：89 列：`ts_code`、`trade_date`、`open`、`high`、`low`、`close`、`pre_close`、`change`、`pct_change`、`vol`、`amount`、`asi_bfq`、`asit_bfq`、`atr_bfq`、`bbi_bfq`、`bias1_bfq`、`bias2_bfq`、`bias3_bfq`、`boll_lower_bfq`、`boll_mid_bfq`、`boll_upper_bfq`、`brar_ar_bfq`、`brar_br_bfq`、`cci_bfq`、`cr_bfq`、`dfma_dif_bfq`、`dfma_difma_bfq`、`dmi_adx_bfq`、`dmi_adxr_bfq`、`dmi_mdi_bfq`、`dmi_pdi_bfq`、`downdays`、`updays`、`dpo_bfq`、`madpo_bfq`、`ema_bfq_10`、`ema_bfq_20`、`ema_bfq_250`、`ema_bfq_30`、`ema_bfq_5`、`ema_bfq_60`、`ema_bfq_90`、`emv_bfq`、`maemv_bfq`、`expma_12_bfq`、`expma_50_bfq`、`kdj_bfq`、`kdj_d_bfq`、`kdj_k_bfq`、`ktn_down_bfq`、`ktn_mid_bfq`、`ktn_upper_bfq`、`lowdays`、`topdays`、`ma_bfq_10`、`ma_bfq_20`、`ma_bfq_250`、`ma_bfq_30`、`ma_bfq_5`、`ma_bfq_60`、`ma_bfq_90`、`macd_bfq`、`macd_dea_bfq`、`macd_dif_bfq`、`mass_bfq`、`ma_mass_bfq`、`mfi_bfq`、`mtm_bfq`、`mtmma_bfq`、`obv_bfq`、`psy_bfq`、`psyma_bfq`、`roc_bfq`、`maroc_bfq`、`rsi_bfq_12`、`rsi_bfq_24`、`rsi_bfq_6`、`taq_down_bfq`、`taq_mid_bfq`、`taq_up_bfq`、`trix_bfq`、`trma_bfq`、`vr_bfq`、`wr_bfq`、`wr1_bfq`、`xsii_td1_bfq`、`xsii_td2_bfq`、`xsii_td3_bfq`、`xsii_td4_bfq`。样本 member `cb_factor_pro__trade_date.parquet`，首片 318 行。

#### stock_cb_issue

- **数据**：可转债发行信息（Tushare `cb_issue`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `cb_issue/data/cb_issue__all.parquet`。
- **字段**：23 列：`ts_code`、`ann_date`、`res_ann_date`、`plan_issue_size`、`issue_size`、`issue_price`、`issue_type`、`onl_code`、`onl_name`、`onl_date`、`onl_size`、`onl_pch_vol`、`onl_pch_num`、`onl_pch_excess`、`shd_ration_code`、`shd_ration_name`、`shd_ration_date`、`shd_ration_record_date`、`shd_ration_pay_date`、`shd_ration_price`、`shd_ration_ratio`、`shd_ration_size`、`offl_size`。样本 member `cb_issue__all.parquet`，首片 1107 行。

#### stock_cb_rate

- **数据**：可转债票面利率（Tushare `cb_rate`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `cb_rate/data/cb_rate__none.parquet`。
- **字段**：1 列：`ts_code`。样本 member `cb_rate__none.parquet`，首片 2000 行。

#### stock_cb_share

- **数据**：可转债份额/转股信息（Tushare `cb_share`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `cb_share/data/cb_share__none.parquet`。
- **字段**：15 列：`ts_code`、`bond_short_name`、`publish_date`、`end_date`、`issue_size`、`convert_price_initial`、`convert_price`、`convert_val`、`convert_vol`、`convert_ratio`、`acc_convert_val`、`acc_convert_vol`、`acc_convert_ratio`、`remain_size`、`total_shares`。样本 member `cb_share__none.parquet`，首片 2000 行。

#### stock_ccass_hold

- **数据**：港股中央结算持股明细（Tushare `ccass_hold`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `ccass_hold/data/ccass_hold__trade_date={date_c}.parquet`。
- **字段**：6 列：`trade_date`、`ts_code`、`name`、`shareholding`、`hold_nums`、`hold_ratio`。样本 member `ccass_hold__trade_date=20260501.parquet`，首片 5000 行。

#### stock_ci_daily

- **数据**：中证指数日线行情（Tushare `ci_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `ci_daily/data/ci_daily__trade_date={date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`open`、`low`、`high`、`close`、`pre_close`、`change`、`pct_change`、`vol`、`amount`。样本 member `ci_daily__trade_date=20100104.parquet`，首片 331 行。

#### stock_ci_index_member

- **数据**：中证指数成分股（Tushare `ci_index_member`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `ci_index_member/data/ci_index_member__none.parquet`。
- **字段**：11 列：`l1_code`、`l1_name`、`l2_code`、`l2_name`、`l3_code`、`l3_name`、`ts_code`、`name`、`in_date`、`out_date`、`is_new`。样本 member `ci_index_member__none.parquet`，首片 5000 行。

#### stock_cyq_chips

- **数据**：筹码分布（按股票）（Tushare `cyq_chips`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `cyq_chips/data/cyq_chips__ts_code={symbol}.parquet`。
- **字段**：4 列：`ts_code`、`trade_date`、`price`、`percent`。样本 member `cyq_chips__ts_code=000001.SZ.parquet`，首片 6000 行。

#### stock_cyq_perf

- **数据**：筹码集中度/获利比例（Tushare `cyq_perf`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `cyq_perf/data/cyq_perf__trade_date={date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`his_low`、`his_high`、`cost_5pct`、`cost_15pct`、`cost_50pct`、`cost_85pct`、`cost_95pct`、`weight_avg`、`winner_rate`。样本 member `cyq_perf__trade_date=20180102.parquet`，首片 3000 行。

#### stock_daily

- **数据**：A股日线行情（Tushare `daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `daily/data/daily__trade_date={date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`open`、`high`、`low`、`close`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `daily__trade_date=20000104.parquet`，首片 913 行。

#### stock_dc_daily

- **数据**：东财概念板块日线（Tushare `dc_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `dc_daily/data/dc_daily__trade_date={date_c}.parquet`。
- **字段**：13 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`change`、`pct_change`、`vol`、`amount`、`swing`、`turnover_rate`、`category`。样本 member `dc_daily__trade_date=20000104.parquet`，首片 102 行。

#### stock_dc_hot

- **数据**：东财人气榜（Tushare `dc_hot`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `dc_hot/data/dc_hot__trade_date={date_c}.parquet`。
- **字段**：10 列：`trade_date`、`data_type`、`ts_code`、`ts_name`、`rank`、`pct_change`、`current_price`、`hot`、`concept`、`rank_time`。样本 member `dc_hot__trade_date=20260501.parquet`，首片 2000 行。

#### stock_dc_index

- **数据**：东财指数行情（Tushare `dc_index`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `dc_index/data/dc_index__all.parquet`。
- **字段**：13 列：`ts_code`、`trade_date`、`name`、`leading`、`leading_code`、`pct_change`、`leading_pct`、`total_mv`、`turnover_rate`、`up_num`、`down_num`、`idx_type`、`level`。样本 member `dc_index__all.parquet`，首片 5000 行。

#### stock_dc_member

- **数据**：东财概念板块成分（Tushare `dc_member`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `dc_member/data/dc_member__ts_code={symbol}.parquet`。
- **字段**：4 列：`trade_date`、`ts_code`、`con_code`、`name`。样本 member `dc_member__ts_code=BK0145.DC__snapshot=20260715.parquet`，首片 444 行。

#### stock_disclosure_date

- **数据**：年报/季报预约披露日期（Tushare `disclosure_date`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `disclosure_date/data/disclosure_date__ts_code={symbol}.parquet`。
- **字段**：5 列：`ts_code`、`ann_date`、`end_date`、`pre_date`、`actual_date`。样本 member `disclosure_date__ts_code=000001.SZ.parquet`，首片 105 行。

#### stock_dividend

- **数据**：分红送股方案（按股票）（Tushare `dividend`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `dividend/data/dividend__ts_code={symbol}.parquet`。
- **字段**：14 列：`ts_code`、`end_date`、`ann_date`、`div_proc`、`stk_div`、`stk_bo_rate`、`stk_co_rate`、`cash_div`、`cash_div_tax`、`record_date`、`ex_date`、`pay_date`、`div_listdate`、`imp_ann_date`。样本 member `dividend__20041230_20051229.parquet`，首片 1 行。

#### stock_etf_basic

- **数据**：ETF 基础信息（Tushare `etf_basic`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `etf_basic/data/etf_basic__none.parquet`。
- **字段**：14 列：`ts_code`、`csname`、`extname`、`cname`、`index_code`、`index_name`、`setup_date`、`list_date`、`list_status`、`exchange`、`mgr_name`、`custod_name`、`mgt_fee`、`etf_type`。样本 member `etf_basic__none.parquet`，首片 3323 行。

#### stock_etf_index

- **数据**：ETF 对应指数（Tushare `etf_index`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `etf_index/data/etf_index__none.parquet`。
- **字段**：8 列：`ts_code`、`indx_name`、`indx_csname`、`pub_party_name`、`pub_date`、`base_date`、`bp`、`adj_circle`。样本 member `etf_index__none.parquet`，首片 1495 行。

#### stock_etf_share_size

- **数据**：ETF 份额规模（Tushare `etf_share_size`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `etf_share_size/data/etf_share_size__trade_date={date_c}.parquet`。
- **字段**：6 列：`trade_date`、`ts_code`、`etf_name`、`total_share`、`total_size`、`exchange`。样本 member `etf_share_size__trade_date=20260506.parquet`，首片 1500 行。

#### stock_express_hist

- **数据**：业绩快报（按股票）（Tushare `express`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `express/data/express__ts_code={symbol}.parquet`。
- **字段**：15 列：`ts_code`、`ann_date`、`end_date`、`revenue`、`operate_profit`、`total_profit`、`n_income`、`total_assets`、`total_hldr_eqy_exc_min_int`、`diluted_eps`、`diluted_roe`、`yoy_net_profit`、`bps`、`perf_summary`、`update_flag`。样本 member `express__20041230_20051229.parquet`，首片 121 行。

#### stock_factor

- **数据**：股票技术因子（Tushare `stk_factor`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `stk_factor/data/stk_factor__trade_date={date_c}.parquet`。
- **字段**：35 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_change`、`vol`、`amount`、`adj_factor`、`open_hfq`、`open_qfq`、`close_hfq`、`close_qfq`、`high_hfq`、`high_qfq`、`low_hfq`、`low_qfq`、`pre_close_hfq`、`pre_close_qfq`、`macd_dif`、`macd_dea`、`macd`、`kdj_k`、`kdj_d`、`kdj_j`、`rsi_6`、`rsi_12`、`rsi_24`、`boll_upper`、`boll_mid`、`boll_lower`、`cci`。样本 member `stk_factor__trade_date=20000104.parquet`，首片 911 行。

#### stock_factor_pro

- **数据**：股票专业因子（全量）（Tushare `stk_factor_pro`）。
- **分片**：static；分片键 `静态（trade_date）`；归档 member 模板 `stk_factor_pro/data/stk_factor_pro__trade_date.parquet`。
- **字段**：261 列：`ts_code`、`trade_date`、`open`、`open_hfq`、`open_qfq`、`high`、`high_hfq`、`high_qfq`、`low`、`low_hfq`、`low_qfq`、`close`、`close_hfq`、`close_qfq`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`、`turnover_rate`、`turnover_rate_f`、`volume_ratio`、`pe`、`pe_ttm`、`pb`、`ps`、`ps_ttm`、`dv_ratio`、`dv_ttm`、`total_share`、`float_share`、`free_share`、`total_mv`、`circ_mv`、`adj_factor`、`asi_bfq`、`asi_hfq`、`asi_qfq`、`asit_bfq`、`asit_hfq`、`asit_qfq`、`atr_bfq`、`atr_hfq`、`atr_qfq`、`bbi_bfq`、`bbi_hfq`、`bbi_qfq`、`bias1_bfq`、`bias1_hfq`、`bias1_qfq`、`bias2_bfq`、`bias2_hfq`、`bias2_qfq`、`bias3_bfq`、`bias3_hfq`、`bias3_qfq`、`boll_lower_bfq`、`boll_lower_hfq`、`boll_lower_qfq`、`boll_mid_bfq`、`boll_mid_hfq`、`boll_mid_qfq`、`boll_upper_bfq`、`boll_upper_hfq`、`boll_upper_qfq`、`brar_ar_bfq`、`brar_ar_hfq`、`brar_ar_qfq`、`brar_br_bfq`、`brar_br_hfq`、`brar_br_qfq`、`cci_bfq`、`cci_hfq`、`cci_qfq`、`cr_bfq`、`cr_hfq`、`cr_qfq`、`dfma_dif_bfq`、`dfma_dif_hfq`、`dfma_dif_qfq`、`dfma_difma_bfq`、`dfma_difma_hfq`、`dfma_difma_qfq`、`dmi_adx_bfq`、`dmi_adx_hfq`、`dmi_adx_qfq`、`dmi_adxr_bfq`、`dmi_adxr_hfq`、`dmi_adxr_qfq`、`dmi_mdi_bfq`、`dmi_mdi_hfq`、`dmi_mdi_qfq`、`dmi_pdi_bfq`、`dmi_pdi_hfq`、`dmi_pdi_qfq`、`downdays`、`updays`、`dpo_bfq`、`dpo_hfq`、`dpo_qfq`、`madpo_bfq`、`madpo_hfq`、`madpo_qfq`、`ema_bfq_10`、`ema_bfq_20`、`ema_bfq_250`、`ema_bfq_30`、`ema_bfq_5`、`ema_bfq_60`、`ema_bfq_90`、`ema_hfq_10`、`ema_hfq_20`、`ema_hfq_250`、`ema_hfq_30`、`ema_hfq_5`、`ema_hfq_60`、`ema_hfq_90`、`ema_qfq_10`、`ema_qfq_20`、`ema_qfq_250`、`ema_qfq_30`、`ema_qfq_5`、`ema_qfq_60`、`ema_qfq_90`、`emv_bfq`、`emv_hfq`、`emv_qfq`、`maemv_bfq`、`maemv_hfq`、`maemv_qfq`、`expma_12_bfq`、`expma_12_hfq`、`expma_12_qfq`、`expma_50_bfq`、`expma_50_hfq`、`expma_50_qfq`、`kdj_bfq`、`kdj_hfq`、`kdj_qfq`、`kdj_d_bfq`、`kdj_d_hfq`、`kdj_d_qfq`、`kdj_k_bfq`、`kdj_k_hfq`、`kdj_k_qfq`、`ktn_down_bfq`、`ktn_down_hfq`、`ktn_down_qfq`、`ktn_mid_bfq`、`ktn_mid_hfq`、`ktn_mid_qfq`、`ktn_upper_bfq`、`ktn_upper_hfq`、`ktn_upper_qfq`、`lowdays`、`topdays`、`ma_bfq_10`、`ma_bfq_20`、`ma_bfq_250`、`ma_bfq_30`、`ma_bfq_5`、`ma_bfq_60`、`ma_bfq_90`、`ma_hfq_10`、`ma_hfq_20`、`ma_hfq_250`、`ma_hfq_30`、`ma_hfq_5`、`ma_hfq_60`、`ma_hfq_90`、`ma_qfq_10`、`ma_qfq_20`、`ma_qfq_250`、`ma_qfq_30`、`ma_qfq_5`、`ma_qfq_60`、`ma_qfq_90`、`macd_bfq`、`macd_hfq`、`macd_qfq`、`macd_dea_bfq`、`macd_dea_hfq`、`macd_dea_qfq`、`macd_dif_bfq`、`macd_dif_hfq`、`macd_dif_qfq`、`mass_bfq`、`mass_hfq`、`mass_qfq`、`ma_mass_bfq`、`ma_mass_hfq`、`ma_mass_qfq`、`mfi_bfq`、`mfi_hfq`、`mfi_qfq`、`mtm_bfq`、`mtm_hfq`、`mtm_qfq`、`mtmma_bfq`、`mtmma_hfq`、`mtmma_qfq`、`obv_bfq`、`obv_hfq`、`obv_qfq`、`psy_bfq`、`psy_hfq`、`psy_qfq`、`psyma_bfq`、`psyma_hfq`、`psyma_qfq`、`roc_bfq`、`roc_hfq`、`roc_qfq`、`maroc_bfq`、`maroc_hfq`、`maroc_qfq`、`rsi_bfq_12`、`rsi_bfq_24`、`rsi_bfq_6`、`rsi_hfq_12`、`rsi_hfq_24`、`rsi_hfq_6`、`rsi_qfq_12`、`rsi_qfq_24`、`rsi_qfq_6`、`taq_down_bfq`、`taq_down_hfq`、`taq_down_qfq`、`taq_mid_bfq`、`taq_mid_hfq`、`taq_mid_qfq`、`taq_up_bfq`、`taq_up_hfq`、`taq_up_qfq`、`trix_bfq`、`trix_hfq`、`trix_qfq`、`trma_bfq`、`trma_hfq`、`trma_qfq`、`vr_bfq`、`vr_hfq`、`vr_qfq`、`wr_bfq`、`wr_hfq`、`wr_qfq`、`wr1_bfq`、`wr1_hfq`、`wr1_qfq`、`xsii_td1_bfq`、`xsii_td1_hfq`、`xsii_td1_qfq`、`xsii_td2_bfq`、`xsii_td2_hfq`、`xsii_td2_qfq`、`xsii_td3_bfq`、`xsii_td3_hfq`、`xsii_td3_qfq`、`xsii_td4_bfq`、`xsii_td4_hfq`、`xsii_td4_qfq`。样本 member `stk_factor_pro__trade_date.parquet`，首片 5513 行。

#### stock_finance_audit_hist

- **数据**：财务审计意见（按股票）（Tushare `fina_audit`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `fina_audit/data/fina_audit__ts_code={symbol}.parquet`。
- **字段**：7 列：`ts_code`、`ann_date`、`end_date`、`audit_result`、`audit_fees`、`audit_agency`、`audit_sign`。样本 member `fina_audit__ts_code=000001.SZ.parquet`，首片 39 行。

#### stock_finance_balance_hist

- **数据**：资产负债表（按股票）（Tushare `balancesheet`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `balancesheet/data/balancesheet__ts_code={symbol}.parquet`。
- **字段**：152 列：`ts_code`、`ann_date`、`f_ann_date`、`end_date`、`report_type`、`comp_type`、`end_type`、`total_share`、`cap_rese`、`undistr_porfit`、`surplus_rese`、`special_rese`、`money_cap`、`trad_asset`、`notes_receiv`、`accounts_receiv`、`oth_receiv`、`prepayment`、`div_receiv`、`int_receiv`、`inventories`、`amor_exp`、`nca_within_1y`、`sett_rsrv`、`loanto_oth_bank_fi`、`premium_receiv`、`reinsur_receiv`、`reinsur_res_receiv`、`pur_resale_fa`、`oth_cur_assets`、`total_cur_assets`、`fa_avail_for_sale`、`htm_invest`、`lt_eqt_invest`、`invest_real_estate`、`time_deposits`、`oth_assets`、`lt_rec`、`fix_assets`、`cip`、`const_materials`、`fixed_assets_disp`、`produc_bio_assets`、`oil_and_gas_assets`、`intan_assets`、`r_and_d`、`goodwill`、`lt_amor_exp`、`defer_tax_assets`、`decr_in_disbur`、`oth_nca`、`total_nca`、`cash_reser_cb`、`depos_in_oth_bfi`、`prec_metals`、`deriv_assets`、`rr_reins_une_prem`、`rr_reins_outstd_cla`、`rr_reins_lins_liab`、`rr_reins_lthins_liab`、`refund_depos`、`ph_pledge_loans`、`refund_cap_depos`、`indep_acct_assets`、`client_depos`、`client_prov`、`transac_seat_fee`、`invest_as_receiv`、`total_assets`、`lt_borr`、`st_borr`、`cb_borr`、`depos_ib_deposits`、`loan_oth_bank`、`trading_fl`、`notes_payable`、`acct_payable`、`adv_receipts`、`sold_for_repur_fa`、`comm_payable`、`payroll_payable`、`taxes_payable`、`int_payable`、`div_payable`、`oth_payable`、`acc_exp`、`deferred_inc`、`st_bonds_payable`、`payable_to_reinsurer`、`rsrv_insur_cont`、`acting_trading_sec`、`acting_uw_sec`、`non_cur_liab_due_1y`、`oth_cur_liab`、`total_cur_liab`、`bond_payable`、`lt_payable`、`specific_payables`、`estimated_liab`、`defer_tax_liab`、`defer_inc_non_cur_liab`、`oth_ncl`、`total_ncl`、`depos_oth_bfi`、`deriv_liab`、`depos`、`agency_bus_liab`、`oth_liab`、`prem_receiv_adva`、`depos_received`、`ph_invest`、`reser_une_prem`、`reser_outstd_claims`、`reser_lins_liab`、`reser_lthins_liab`、`indept_acc_liab`、`pledge_borr`、`indem_payable`、`policy_div_payable`、`total_liab`、`treasury_share`、`ordin_risk_reser`、`forex_differ`、`invest_loss_unconf`、`minority_int`、`total_hldr_eqy_exc_min_int`、`total_hldr_eqy_inc_min_int`、`total_liab_hldr_eqy`、`lt_payroll_payable`、`oth_comp_income`、`oth_eqt_tools`、`oth_eqt_tools_p_shr`、`lending_funds`、`acc_receivable`、`st_fin_payable`、`payables`、`hfs_assets`、`hfs_sales`、`cost_fin_assets`、`fair_value_fin_assets`、`contract_assets`、`contract_liab`、`accounts_receiv_bill`、`accounts_pay`、`oth_rcv_total`、`fix_assets_total`、`cip_total`、`oth_pay_total`、`long_pay_total`、`debt_invest`、`oth_debt_invest`、`update_flag`。样本 member `balancesheet__ts_code=000001.SZ.parquet`，首片 100 行。

#### stock_finance_cashflow_hist

- **数据**：现金流量表（按股票）（Tushare `cashflow`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `cashflow/data/cashflow__ts_code={symbol}.parquet`。
- **字段**：97 列：`ts_code`、`ann_date`、`f_ann_date`、`end_date`、`comp_type`、`report_type`、`end_type`、`net_profit`、`finan_exp`、`c_fr_sale_sg`、`recp_tax_rends`、`n_depos_incr_fi`、`n_incr_loans_cb`、`n_inc_borr_oth_fi`、`prem_fr_orig_contr`、`n_incr_insured_dep`、`n_reinsur_prem`、`n_incr_disp_tfa`、`ifc_cash_incr`、`n_incr_disp_faas`、`n_incr_loans_oth_bank`、`n_cap_incr_repur`、`c_fr_oth_operate_a`、`c_inf_fr_operate_a`、`c_paid_goods_s`、`c_paid_to_for_empl`、`c_paid_for_taxes`、`n_incr_clt_loan_adv`、`n_incr_dep_cbob`、`c_pay_claims_orig_inco`、`pay_handling_chrg`、`pay_comm_insur_plcy`、`oth_cash_pay_oper_act`、`st_cash_out_act`、`n_cashflow_act`、`oth_recp_ral_inv_act`、`c_disp_withdrwl_invest`、`c_recp_return_invest`、`n_recp_disp_fiolta`、`n_recp_disp_sobu`、`stot_inflows_inv_act`、`c_pay_acq_const_fiolta`、`c_paid_invest`、`n_disp_subs_oth_biz`、`oth_pay_ral_inv_act`、`n_incr_pledge_loan`、`stot_out_inv_act`、`n_cashflow_inv_act`、`c_recp_borrow`、`proc_issue_bonds`、`oth_cash_recp_ral_fnc_act`、`stot_cash_in_fnc_act`、`free_cashflow`、`c_prepay_amt_borr`、`c_pay_dist_dpcp_int_exp`、`incl_dvd_profit_paid_sc_ms`、`oth_cashpay_ral_fnc_act`、`stot_cashout_fnc_act`、`n_cash_flows_fnc_act`、`eff_fx_flu_cash`、`n_incr_cash_cash_equ`、`c_cash_equ_beg_period`、`c_cash_equ_end_period`、`c_recp_cap_contrib`、`incl_cash_rec_saims`、`uncon_invest_loss`、`prov_depr_assets`、`depr_fa_coga_dpba`、`amort_intang_assets`、`lt_amort_deferred_exp`、`decr_deferred_exp`、`incr_acc_exp`、`loss_disp_fiolta`、`loss_scr_fa`、`loss_fv_chg`、`invest_loss`、`decr_def_inc_tax_assets`、`incr_def_inc_tax_liab`、`decr_inventories`、`decr_oper_payable`、`incr_oper_payable`、`others`、`im_net_cashflow_oper_act`、`conv_debt_into_cap`、`conv_copbonds_due_within_1y`、`fa_fnc_leases`、`im_n_incr_cash_equ`、`net_dism_capital_add`、`net_cash_rece_sec`、`credit_impa_loss`、`use_right_asset_dep`、`oth_loss_asset`、`end_bal_cash`、`beg_bal_cash`、`end_bal_cash_equ`、`beg_bal_cash_equ`、`update_flag`。样本 member `cashflow__ts_code=000001.SZ.parquet`，首片 90 行。

#### stock_finance_income_hist

- **数据**：利润表（按股票）（Tushare `income`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `income/data/income__ts_code={symbol}.parquet`。
- **字段**：85 列：`ts_code`、`ann_date`、`f_ann_date`、`end_date`、`report_type`、`comp_type`、`end_type`、`basic_eps`、`diluted_eps`、`total_revenue`、`revenue`、`int_income`、`prem_earned`、`comm_income`、`n_commis_income`、`n_oth_income`、`n_oth_b_income`、`prem_income`、`out_prem`、`une_prem_reser`、`reins_income`、`n_sec_tb_income`、`n_sec_uw_income`、`n_asset_mg_income`、`oth_b_income`、`fv_value_chg_gain`、`invest_income`、`ass_invest_income`、`forex_gain`、`total_cogs`、`oper_cost`、`int_exp`、`comm_exp`、`biz_tax_surchg`、`sell_exp`、`admin_exp`、`fin_exp`、`assets_impair_loss`、`prem_refund`、`compens_payout`、`reser_insur_liab`、`div_payt`、`reins_exp`、`oper_exp`、`compens_payout_refu`、`insur_reser_refu`、`reins_cost_refund`、`other_bus_cost`、`operate_profit`、`non_oper_income`、`non_oper_exp`、`nca_disploss`、`total_profit`、`income_tax`、`n_income`、`n_income_attr_p`、`minority_gain`、`oth_compr_income`、`t_compr_income`、`compr_inc_attr_p`、`compr_inc_attr_m_s`、`ebit`、`ebitda`、`insurance_exp`、`undist_profit`、`distable_profit`、`rd_exp`、`fin_exp_int_exp`、`fin_exp_int_inc`、`transfer_surplus_rese`、`transfer_housing_imprest`、`transfer_oth`、`adj_lossgain`、`withdra_legal_surplus`、`withdra_legal_pubfund`、`withdra_biz_devfund`、`withdra_rese_fund`、`withdra_oth_ersu`、`workers_welfare`、`distr_profit_shrhder`、`prfshare_payable_dvd`、`comshare_payable_dvd`、`capit_comstock_div`、`continued_net_profit`、`update_flag`。样本 member `income__ts_code=000001.SZ.parquet`，首片 117 行。

#### stock_finance_indicator_hist

- **数据**：财务指标（按股票）（Tushare `fina_indicator`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `fina_indicator/data/fina_indicator__ts_code={symbol}.parquet`。
- **字段**：108 列：`ts_code`、`ann_date`、`end_date`、`eps`、`dt_eps`、`total_revenue_ps`、`revenue_ps`、`capital_rese_ps`、`surplus_rese_ps`、`undist_profit_ps`、`extra_item`、`profit_dedt`、`gross_margin`、`current_ratio`、`quick_ratio`、`cash_ratio`、`ar_turn`、`ca_turn`、`fa_turn`、`assets_turn`、`op_income`、`ebit`、`ebitda`、`fcff`、`fcfe`、`current_exint`、`noncurrent_exint`、`interestdebt`、`netdebt`、`tangible_asset`、`working_capital`、`networking_capital`、`invest_capital`、`retained_earnings`、`diluted2_eps`、`bps`、`ocfps`、`retainedps`、`cfps`、`ebit_ps`、`fcff_ps`、`fcfe_ps`、`netprofit_margin`、`grossprofit_margin`、`cogs_of_sales`、`expense_of_sales`、`profit_to_gr`、`saleexp_to_gr`、`adminexp_of_gr`、`finaexp_of_gr`、`impai_ttm`、`gc_of_gr`、`op_of_gr`、`ebit_of_gr`、`roe`、`roe_waa`、`roe_dt`、`roa`、`npta`、`roic`、`roe_yearly`、`roa2_yearly`、`debt_to_assets`、`assets_to_eqt`、`dp_assets_to_eqt`、`ca_to_assets`、`nca_to_assets`、`tbassets_to_totalassets`、`int_to_talcap`、`eqt_to_talcapital`、`currentdebt_to_debt`、`longdeb_to_debt`、`ocf_to_shortdebt`、`debt_to_eqt`、`eqt_to_debt`、`eqt_to_interestdebt`、`tangibleasset_to_debt`、`tangasset_to_intdebt`、`tangibleasset_to_netdebt`、`ocf_to_debt`、`turn_days`、`roa_yearly`、`roa_dp`、`fixed_assets`、`profit_to_op`、`q_saleexp_to_gr`、`q_gc_to_gr`、`q_roe`、`q_dt_roe`、`q_npta`、`q_ocf_to_sales`、`basic_eps_yoy`、`dt_eps_yoy`、`cfps_yoy`、`op_yoy`、`ebt_yoy`、`netprofit_yoy`、`dt_netprofit_yoy`、`ocf_yoy`、`roe_yoy`、`bps_yoy`、`assets_yoy`、`eqt_yoy`、`tr_yoy`、`or_yoy`、`q_sales_yoy`、`q_op_qoq`、`equity_yoy`。样本 member `fina_indicator__ts_code=000001.SZ.parquet`，首片 100 行。

#### stock_finance_mainbz_hist

- **数据**：主营业务构成（按股票）（Tushare `fina_mainbz`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `fina_mainbz/data/fina_mainbz__ts_code={symbol}.parquet`。
- **字段**：8 列：`ts_code`、`end_date`、`bz_item`、`bz_code`、`bz_sales`、`bz_profit`、`bz_cost`、`curr_type`。样本 member `fina_mainbz__ts_code=000001.SZ.parquet`，首片 150 行。

#### stock_finance_mainbz_vip_hist

- **数据**：主营业务构成 VIP 版（按股票）（Tushare `fina_mainbz_vip`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `fina_mainbz_vip/data/fina_mainbz_vip__ts_code={symbol}.parquet`。
- **字段**：8 列：`ts_code`、`end_date`、`bz_item`、`bz_code`、`bz_sales`、`bz_profit`、`bz_cost`、`curr_type`。样本 member `fina_mainbz_vip__ts_code=000001.SZ.parquet`，首片 1570 行。

#### stock_forecast_hist

- **数据**：业绩预告（按股票）（Tushare `forecast`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `forecast/data/forecast__ts_code={symbol}.parquet`。
- **字段**：13 列：`ts_code`、`ann_date`、`end_date`、`type`、`p_change_min`、`p_change_max`、`net_profit_min`、`net_profit_max`、`last_parent_net`、`first_ann_date`、`summary`、`change_reason`、`update_flag`。样本 member `forecast__ts_code=000001.SZ.parquet`，首片 16 行。

#### stock_ft_limit

- **数据**：沪深股通当日额度（Tushare `ft_limit`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `ft_limit/data/ft_limit__trade_date={date_c}.parquet`。
- **字段**：8 列：`trade_date`、`ts_code`、`name`、`up_limit`、`down_limit`、`m_ratio`、`cont`、`exchange`。样本 member `ft_limit__trade_date=20260506.parquet`，首片 869 行。

#### stock_fundamentals_daily

- **数据**：A股每日基本面/估值指标（Tushare `daily_basic`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `daily_basic/data/daily_basic__trade_date={date_c}.parquet`。
- **字段**：归档不可读，字段暂无采样；按 Tushare 同接口原始字段处理。

#### stock_fx_daily

- **数据**：外汇日线行情（按日期区间）（Tushare `fx_daily`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `fx_daily/data/fx_daily__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`bid_open`、`bid_close`、`bid_high`、`bid_low`、`ask_open`、`ask_close`、`ask_high`、`ask_low`、`tick_qty`。样本 member `fx_daily__start_date=20010908_end_date=20010914.parquet`，首片 139 行。

#### stock_fx_obasic

- **数据**：外汇品种基础信息（Tushare `fx_obasic`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `fx_obasic/data/fx_obasic__all.parquet`。
- **字段**：12 列：`ts_code`、`name`、`classify`、`exchange`、`min_unit`、`max_unit`、`pip`、`pip_cost`、`traget_spread`、`min_stop_distance`、`trading_hours`、`break_time`。样本 member `fx_obasic__all.parquet`，首片 69 行。

#### stock_ggt_daily

- **数据**：沪港通/深港通每日成交（Tushare `ggt_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `ggt_daily/data/ggt_daily__trade_date={date_c}.parquet`。
- **字段**：5 列：`trade_date`、`buy_amount`、`buy_volume`、`sell_amount`、`sell_volume`。样本 member `ggt_daily__trade_date=20260506.parquet`，首片 1 行。

#### stock_ggt_top10

- **数据**：沪深股通十大成交活跃股（Tushare `ggt_top10`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `ggt_top10/data/ggt_top10__trade_date={date_c}.parquet`。
- **字段**：17 列：`trade_date`、`ts_code`、`name`、`close`、`p_change`、`rank`、`market_type`、`amount`、`net_amount`、`sh_amount`、`sh_net_amount`、`sh_buy`、`sh_sell`、`sz_amount`、`sz_net_amount`、`sz_buy`、`sz_sell`。样本 member `ggt_top10__trade_date.parquet`，首片 20 行。

#### stock_gz_index

- **数据**：国证指数行情（Tushare `gz_index`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `gz_index/data/gz_index__trade_date={date_c}.parquet`。
- **字段**：7 列：`date`、`d10_rate`、`m1_rate`、`m3_rate`、`m6_rate`、`m12_rate`、`long_rate`。样本 member `gz_index__trade_date=20000104.parquet`，首片 1181 行。

#### stock_hk_balancesheet

- **数据**：港股资产负债表（按股票）（Tushare `hk_balancesheet`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `hk_balancesheet/data/hk_balancesheet__ts_code={symbol}.parquet`。
- **字段**：5 列：`ts_code`、`name`、`end_date`、`ind_name`、`ind_value`。样本 member `hk_balancesheet__ts_code=00001.HK.parquet`，首片 1812 行。

#### stock_hk_basic

- **数据**：港股基础信息（Tushare `hk_basic`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `hk_basic/data/hk_basic__all.parquet`。
- **字段**：12 列：`ts_code`、`name`、`fullname`、`enname`、`cn_spell`、`market`、`list_status`、`list_date`、`delist_date`、`trade_unit`、`isin`、`curr_type`。样本 member `hk_basic__all.parquet`，首片 2751 行。

#### stock_hk_cashflow

- **数据**：港股现金流量表（按股票）（Tushare `hk_cashflow`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `hk_cashflow/data/hk_cashflow__ts_code={symbol}.parquet`。
- **字段**：5 列：`ts_code`、`end_date`、`name`、`ind_name`、`ind_value`。样本 member `hk_cashflow__ts_code=00001.HK.parquet`，首片 1373 行。

#### stock_hk_daily

- **数据**：港股日线行情（Tushare `hk_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `hk_daily/data/hk_daily__trade_date={date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`open`、`high`、`low`、`close`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `hk_daily__trade_date=20000104.parquet`，首片 565 行。

#### stock_hk_daily_adj

- **数据**：港股复权日线（按股票）（Tushare `hk_daily_adj`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `hk_daily_adj/data/hk_daily_adj__ts_code={symbol}.parquet`。
- **字段**：18 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_change`、`vol`、`amount`、`vwap`、`adj_factor`、`turnover_ratio`、`free_share`、`total_share`、`free_mv`、`total_mv`。样本 member `hk_daily_adj__ts_code=00001.HK.parquet`，首片 6566 行。

#### stock_hk_fina_indicator

- **数据**：港股财务指标（按股票）（Tushare `hk_fina_indicator`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `hk_fina_indicator/data/hk_fina_indicator__ts_code={symbol}.parquet`。
- **字段**：86 列：`ts_code`、`name`、`end_date`、`report_type`、`std_report_date`、`per_netcash_operate`、`per_oi`、`bps`、`basic_eps`、`diluted_eps`、`operate_income`、`operate_income_yoy`、`gross_profit`、`gross_profit_yoy`、`holder_profit`、`holder_profit_yoy`、`gross_profit_ratio`、`eps_ttm`、`operate_income_qoq`、`net_profit_ratio`、`roe_avg`、`gross_profit_qoq`、`roa`、`holder_profit_qoq`、`roe_yearly`、`roic_yearly`、`total_assets`、`total_liabilities`、`tax_ebt`、`ocf_sales`、`total_parent_equity`、`debt_asset_ratio`、`operate_profit`、`pretax_profit`、`netcash_operate`、`netcash_invest`、`netcash_finance`、`end_cash`、`divi_ratio`、`dividend_rate`、`current_ratio`、`common_acs`、`currentdebt_debt`、`issued_common_shares`、`hk_common_shares`、`per_shares`、`total_market_cap`、`hksk_market_cap`、`pe_ttm`、`pb_ttm`、`report_date_sq`、`report_type_sq`、`operate_income_sq`、`dps_hkd`、`operate_income_qoq_sq`、`net_profit_ratio_sq`、`holder_profit_sq`、`holder_profit_qoq_sq`、`roe_avg_sq`、`pe_ttm_sq`、`pb_ttm_sq`、`roa_sq`、`start_date`、`fiscal_year`、`currency`、`is_cny_code`、`dps_hkd_ly`、`org_type`、`premium_income`、`premium_income_yoy`、`net_interest_income`、`net_interest_income_yoy`、`fee_commission_income`、`fee_commission_income_yoy`、`accounts_rece_tdays`、`inventory_tdays`、`current_assets_tdays`、`total_assets_tdays`、`premium_expense`、`loan_deposit`、`loan_equity`、`loan_assets`、`deposit_equity`、`deposit_assets`、`equity_multiplier`、`equity_ratio`。样本 member `hk_fina_indicator__ts_code=00001.HK.parquet`，首片 51 行。

#### stock_hk_hold

- **数据**：港股通持股明细（Tushare `hk_hold`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `hk_hold/data/hk_hold__trade_date={date_c}.parquet`。
- **字段**：7 列：`code`、`trade_date`、`ts_code`、`name`、`vol`、`ratio`、`exchange`。样本 member `hk_hold__trade_date=20260504.parquet`，首片 925 行。

#### stock_hk_income

- **数据**：港股利润表（按股票）（Tushare `hk_income`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `hk_income/data/hk_income__ts_code={symbol}.parquet`。
- **字段**：5 列：`ts_code`、`end_date`、`name`、`ind_name`、`ind_value`。样本 member `hk_income__ts_code=00001.HK.parquet`，首片 1233 行。

#### stock_hk_mins

- **数据**：港股分钟行情（按股票）（Tushare `hk_mins`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `hk_mins/data/hk_mins__ts_code={symbol}.parquet`。
- **字段**：8 列：`ts_code`、`trade_time`、`open`、`close`、`high`、`low`、`vol`、`amount`。样本 member `hk_mins__ts_code=00001.HK_freq=1min_20260616.parquet`，首片 331 行。

#### stock_hk_tradecal

- **数据**：港股交易日历（按区间）（Tushare `hk_tradecal`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `hk_tradecal/data/hk_tradecal__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：3 列：`cal_date`、`is_open`、`pretrade_date`。样本 member `hk_tradecal__20000101_20001231.parquet`，首片 366 行。

#### stock_hm_detail

- **数据**：龙虎榜明细（Tushare `hm_detail`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `hm_detail/data/hm_detail__trade_date={date_c}.parquet`。
- **字段**：8 列：`trade_date`、`ts_code`、`ts_name`、`buy_amount`、`sell_amount`、`net_amount`、`hm_name`、`hm_orgs`。样本 member `hm_detail__trade_date=20260506.parquet`，首片 277 行。

#### stock_hm_list

- **数据**：龙虎榜列表（按区间）（Tushare `hm_list`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `hm_list/data/hm_list__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：3 列：`name`、`desc`、`orgs`。样本 member `hm_list__start_date=20200101_end_date=20201231.parquet`，首片 110 行。

#### stock_holdernumber

- **数据**：股东户数（按区间）（Tushare `stk_holdernumber`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `stk_holdernumber/data/stk_holdernumber__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：4 列：`ts_code`、`ann_date`、`end_date`、`holder_num`。样本 member `stk_holdernumber__20000101_20001230.parquet`，首片 1293 行。

#### stock_holdertrade

- **数据**：股东增减持（Tushare `stk_holdertrade`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `stk_holdertrade/data/stk_holdertrade__none.parquet`。
- **字段**：11 列：`ts_code`、`ann_date`、`holder_name`、`holder_type`、`in_de`、`change_vol`、`change_ratio`、`after_share`、`after_ratio`、`avg_price`、`total_share`。样本 member `stk_holdertrade__none.parquet`，首片 3000 行。

#### stock_hsgt_top10

- **数据**：沪深股通十大成交股（Tushare `hsgt_top10`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `hsgt_top10/data/hsgt_top10__trade_date={date_c}.parquet`。
- **字段**：11 列：`trade_date`、`ts_code`、`name`、`close`、`change`、`rank`、`market_type`、`amount`、`net_amount`、`buy`、`sell`。样本 member `hsgt_top10__trade_date=20260506.parquet`，首片 20 行。

#### stock_idx_factor_pro

- **数据**：指数专业因子（Tushare `idx_factor_pro`）。
- **分片**：static；分片键 `静态（trade_date）`；归档 member 模板 `idx_factor_pro/data/idx_factor_pro__trade_date.parquet`。
- **字段**：89 列：`ts_code`、`trade_date`、`open`、`high`、`low`、`close`、`pre_close`、`change`、`pct_change`、`vol`、`amount`、`asi_bfq`、`asit_bfq`、`atr_bfq`、`bbi_bfq`、`bias1_bfq`、`bias2_bfq`、`bias3_bfq`、`boll_lower_bfq`、`boll_mid_bfq`、`boll_upper_bfq`、`brar_ar_bfq`、`brar_br_bfq`、`cci_bfq`、`cr_bfq`、`dfma_dif_bfq`、`dfma_difma_bfq`、`dmi_adx_bfq`、`dmi_adxr_bfq`、`dmi_mdi_bfq`、`dmi_pdi_bfq`、`downdays`、`updays`、`dpo_bfq`、`madpo_bfq`、`ema_bfq_10`、`ema_bfq_20`、`ema_bfq_250`、`ema_bfq_30`、`ema_bfq_5`、`ema_bfq_60`、`ema_bfq_90`、`emv_bfq`、`maemv_bfq`、`expma_12_bfq`、`expma_50_bfq`、`kdj_bfq`、`kdj_d_bfq`、`kdj_k_bfq`、`ktn_down_bfq`、`ktn_mid_bfq`、`ktn_upper_bfq`、`lowdays`、`topdays`、`ma_bfq_10`、`ma_bfq_20`、`ma_bfq_250`、`ma_bfq_30`、`ma_bfq_5`、`ma_bfq_60`、`ma_bfq_90`、`macd_bfq`、`macd_dea_bfq`、`macd_dif_bfq`、`mass_bfq`、`ma_mass_bfq`、`mfi_bfq`、`mtm_bfq`、`mtmma_bfq`、`obv_bfq`、`psy_bfq`、`psyma_bfq`、`roc_bfq`、`maroc_bfq`、`rsi_bfq_12`、`rsi_bfq_24`、`rsi_bfq_6`、`taq_down_bfq`、`taq_mid_bfq`、`taq_up_bfq`、`trix_bfq`、`trma_bfq`、`vr_bfq`、`wr_bfq`、`wr1_bfq`、`xsii_td1_bfq`、`xsii_td2_bfq`、`xsii_td3_bfq`、`xsii_td4_bfq`。样本 member `idx_factor_pro__trade_date.parquet`，首片 3693 行。

#### stock_index_basic

- **数据**：指数基础信息（按市场）（Tushare `index_basic`）。
- **分片**：keyed；分片键 `market`；归档 member 模板 `index_basic/data/index_basic__market={symbol}.parquet`。
- **字段**：8 列：`ts_code`、`name`、`market`、`publisher`、`category`、`base_date`、`base_point`、`list_date`。样本 member `index_basic__market=CSI.parquet`，首片 4950 行。

#### stock_index_basic_daily

- **数据**：指数每日基本面（Tushare `index_dailybasic`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `index_dailybasic/data/index_dailybasic__trade_date={date_c}.parquet`。
- **字段**：12 列：`ts_code`、`trade_date`、`total_mv`、`float_mv`、`total_share`、`float_share`、`free_share`、`turnover_rate`、`turnover_rate_f`、`pe`、`pe_ttm`、`pb`。样本 member `index_dailybasic__trade_date=20040102.parquet`，首片 5 行。

#### stock_index_classify

- **数据**：指数分类体系（Tushare `index_classify`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `index_classify/data/index_classify__all.parquet`。
- **字段**：7 列：`index_code`、`industry_name`、`level`、`industry_code`、`is_pub`、`parent_code`、`src`。样本 member `index_classify__all.parquet`，首片 359 行。

#### stock_index_global

- **数据**：全球指数行情（按区间）（Tushare `index_global`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `index_global/data/index_global__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`open`、`close`、`high`、`low`、`pre_close`、`change`、`pct_chg`、`swing`、`vol`。样本 member `index_global__none.parquet`，首片 4000 行。

#### stock_index_hist

- **数据**：指数日线（按指数代码）（Tushare `index_daily`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `index_daily/data/index_daily__ts_code={symbol}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `index_daily__ts_code=000001.SH.parquet`，首片 8000 行。

#### stock_index_member

- **数据**：指数成分股（Tushare `index_member`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `index_member/data/index_member__all.parquet`。
- **字段**：5 列：`index_code`、`con_code`、`in_date`、`out_date`、`is_new`。样本 member `index_member__all.parquet`，首片 3000 行。

#### stock_index_member_all

- **数据**：指数成分股全量快照（Tushare `index_member_all`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `index_member_all/data/index_member_all__all.parquet`。
- **字段**：11 列：`l1_code`、`l1_name`、`l2_code`、`l2_name`、`l3_code`、`l3_name`、`ts_code`、`name`、`in_date`、`out_date`、`is_new`。样本 member `index_member_all__all.parquet`，首片 3000 行。

#### stock_index_monthly

- **数据**：指数月线（按指数代码）（Tushare `index_monthly`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `index_monthly/data/index_monthly__ts_code={symbol}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `index_monthly__ts_code=000001.SH.parquet`，首片 419 行。

#### stock_index_weekly

- **数据**：指数周线（按指数代码）（Tushare `index_weekly`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `index_weekly/data/index_weekly__ts_code={symbol}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `index_weekly__ts_code=000001.SH.parquet`，首片 1000 行。

#### stock_index_weight

- **数据**：指数成分权重（按指数代码）（Tushare `index_weight`）。
- **分片**：keyed；分片键 `index_code`；归档 member 模板 `index_weight/data/index_weight__index_code={symbol}.parquet`。
- **字段**：4 列：`index_code`、`con_code`、`trade_date`、`weight`。样本 member `index_weight__index_code=000001.SH.parquet`，首片 7000 行。

#### stock_kpl_concept_cons

- **数据**：涨停板复盘概念成分（Tushare `kpl_concept_cons`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `kpl_concept_cons/data/kpl_concept_cons__trade_date={date_c}.parquet`。
- **字段**：7 列：`ts_code`、`name`、`con_name`、`con_code`、`trade_date`、`desc`、`hot_num`。样本 member `kpl_concept_cons__trade_date=20260501.parquet`，首片 595 行。

#### stock_kpl_list

- **数据**：涨停板复盘列表（Tushare `kpl_list`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `kpl_list/data/kpl_list__trade_date={date_c}.parquet`。
- **字段**：24 列：`ts_code`、`name`、`trade_date`、`lu_time`、`ld_time`、`open_time`、`last_time`、`lu_desc`、`tag`、`theme`、`net_change`、`bid_amount`、`status`、`bid_change`、`bid_turnover`、`lu_bid_vol`、`pct_chg`、`bid_pct_chg`、`rt_pct_chg`、`limit_order`、`amount`、`turnover_rate`、`free_float`、`lu_limit_order`。样本 member `kpl_list__trade_date=20200102.parquet`，首片 98 行。

#### stock_limit_cpt_list

- **数据**：涨停概念板块列表（按区间）（Tushare `limit_cpt_list`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `limit_cpt_list/data/limit_cpt_list__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：9 列：`ts_code`、`name`、`trade_date`、`days`、`up_stat`、`cons_nums`、`up_nums`、`pct_chg`、`rank`。样本 member `limit_cpt_list__start_date=20231027_end_date=20231126.parquet`，首片 200 行。

#### stock_limit_daily

- **数据**：每日涨跌停价格（按区间）（Tushare `stk_limit`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `stk_limit/data/stk_limit__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：4 列：`trade_date`、`ts_code`、`up_limit`、`down_limit`。样本 member `stk_limit__start_date=20100101_end_date=20100131.parquet`，首片 7800 行。

#### stock_limit_list_d

- **数据**：涨跌停板列表（按区间）（Tushare `limit_list_d`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `limit_list_d/data/limit_list_d__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：18 列：`trade_date`、`ts_code`、`industry`、`name`、`close`、`pct_chg`、`amount`、`limit_amount`、`float_mv`、`total_mv`、`turnover_ratio`、`fd_amount`、`first_time`、`last_time`、`open_times`、`up_stat`、`limit_times`、`limit`。样本 member `limit_list_d__start_date=20200101_end_date=20200131.parquet`，首片 1370 行。

#### stock_limit_list_ths

- **数据**：同花顺涨跌停列表（Tushare `limit_list_ths`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `limit_list_ths/data/limit_list_ths__trade_date={date_c}.parquet`。
- **字段**：18 列：`trade_date`、`ts_code`、`name`、`price`、`pct_chg`、`open_num`、`lu_desc`、`limit_type`、`tag`、`status`、`limit_order`、`limit_amount`、`turnover_rate`、`free_float`、`lu_limit_order`、`limit_up_suc_rate`、`turnover`、`market_type`。样本 member `limit_list_ths__trade_date=20260506.parquet`，首片 124 行。

#### stock_limit_step

- **数据**：连板阶梯（按区间）（Tushare `limit_step`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `limit_step/data/limit_step__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：4 列：`ts_code`、`name`、`trade_date`、`nums`。样本 member `limit_step__start_date=20231027_end_date=20231126.parquet`，首片 164 行。

#### stock_major_news

- **数据**：重大财经新闻（按区间）（Tushare `major_news`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `major_news/data/major_news__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：4 列：`title`、`pub_time`、`src`、`url`。样本 member `major_news__none.parquet`，首片 800 行。

#### stock_managers

- **数据**：上市公司管理层（Tushare `stk_managers`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `stk_managers/data/stk_managers__none.parquet`。
- **字段**：11 列：`ts_code`、`ann_date`、`name`、`gender`、`lev`、`title`、`edu`、`national`、`birthday`、`begin_date`、`end_date`。样本 member `stk_managers__none.parquet`，首片 4000 行。

#### stock_margin

- **数据**：融资融券汇总（按区间）（Tushare `margin`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `margin/data/margin__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：9 列：`trade_date`、`exchange_id`、`rzye`、`rzmre`、`rzche`、`rqye`、`rqmcl`、`rzrqye`、`rqyl`。样本 member `margin__start_date=20100101_end_date=20110101.parquet`，首片 370 行。

#### stock_margin_detail

- **数据**：融资融券明细（Tushare `margin_detail`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `margin_detail/data/margin_detail__trade_date={date_c}.parquet`。
- **字段**：10 列：`trade_date`、`ts_code`、`rzye`、`rqye`、`rzmre`、`rqyl`、`rzche`、`rqchl`、`rqmcl`、`rzrqye`。样本 member `margin_detail__trade_date=20100331.parquet`，首片 41 行。

#### stock_margin_secs

- **数据**：融资融券标的证券（Tushare `margin_secs`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `margin_secs/data/margin_secs__trade_date={date_c}.parquet`。
- **字段**：4 列：`trade_date`、`ts_code`、`name`、`exchange`。样本 member `margin_secs__trade_date=20260506.parquet`，首片 4044 行。

#### stock_market_daily

- **数据**：市场每日交易概况（Tushare `daily_info`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `daily_info/data/daily_info__trade_date={date_c}.parquet`。
- **字段**：14 列：`trade_date`、`ts_code`、`ts_name`、`com_count`、`total_share`、`float_share`、`total_mv`、`float_mv`、`amount`、`vol`、`trans_count`、`pe`、`tr`、`exchange`。样本 member `daily_info__trade_date=20260506.parquet`，首片 12 行。

#### stock_moneyflow

- **数据**：个股资金流向（Tushare `moneyflow`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `moneyflow/data/moneyflow__trade_date={date_c}.parquet`。
- **字段**：20 列：`ts_code`、`trade_date`、`buy_sm_vol`、`buy_sm_amount`、`sell_sm_vol`、`sell_sm_amount`、`buy_md_vol`、`buy_md_amount`、`sell_md_vol`、`sell_md_amount`、`buy_lg_vol`、`buy_lg_amount`、`sell_lg_vol`、`sell_lg_amount`、`buy_elg_vol`、`buy_elg_amount`、`sell_elg_vol`、`sell_elg_amount`、`net_mf_vol`、`net_mf_amount`。样本 member `moneyflow__trade_date=20100104.parquet`，首片 834 行。

#### stock_moneyflow_cnt_ths

- **数据**：同花顺资金流向统计（Tushare `moneyflow_cnt_ths`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `moneyflow_cnt_ths/data/moneyflow_cnt_ths__trade_date={date_c}.parquet`。
- **字段**：12 列：`trade_date`、`ts_code`、`name`、`lead_stock`、`close_price`、`pct_change`、`industry_index`、`company_num`、`pct_change_stock`、`net_buy_amount`、`net_sell_amount`、`net_amount`。样本 member `moneyflow_cnt_ths__trade_date=20260506.parquet`，首片 387 行。

#### stock_moneyflow_dc

- **数据**：东财个股资金流向（Tushare `moneyflow_dc`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `moneyflow_dc/data/moneyflow_dc__trade_date={date_c}.parquet`。
- **字段**：15 列：`trade_date`、`ts_code`、`name`、`pct_change`、`close`、`net_amount`、`net_amount_rate`、`buy_elg_amount`、`buy_elg_amount_rate`、`buy_lg_amount`、`buy_lg_amount_rate`、`buy_md_amount`、`buy_md_amount_rate`、`buy_sm_amount`、`buy_sm_amount_rate`。样本 member `moneyflow_dc__trade_date=20260506.parquet`，首片 5952 行。

#### stock_moneyflow_hsgt

- **数据**：沪深股通资金流向（按区间）（Tushare `moneyflow_hsgt`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `moneyflow_hsgt/data/moneyflow_hsgt__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：7 列：`trade_date`、`ggt_ss`、`ggt_sz`、`hgt`、`sgt`、`north_money`、`south_money`。样本 member `moneyflow_hsgt__start_date=20141117_end_date=20151117.parquet`，首片 237 行。

#### stock_moneyflow_ind_dc

- **数据**：东财行业资金流向（Tushare `moneyflow_ind_dc`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `moneyflow_ind_dc/data/moneyflow_ind_dc__trade_date={date_c}.parquet`。
- **字段**：18 列：`trade_date`、`content_type`、`ts_code`、`name`、`pct_change`、`close`、`net_amount`、`net_amount_rate`、`buy_elg_amount`、`buy_elg_amount_rate`、`buy_lg_amount`、`buy_lg_amount_rate`、`buy_md_amount`、`buy_md_amount_rate`、`buy_sm_amount`、`buy_sm_amount_rate`、`buy_sm_amount_stock`、`rank`。样本 member `moneyflow_ind_dc__trade_date=20260506.parquet`，首片 1013 行。

#### stock_moneyflow_ind_ths

- **数据**：同花顺行业资金流向（Tushare `moneyflow_ind_ths`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `moneyflow_ind_ths/data/moneyflow_ind_ths__trade_date={date_c}.parquet`。
- **字段**：12 列：`trade_date`、`ts_code`、`industry`、`lead_stock`、`close`、`pct_change`、`company_num`、`pct_change_stock`、`close_price`、`net_buy_amount`、`net_sell_amount`、`net_amount`。样本 member `moneyflow_ind_ths__trade_date=20260506.parquet`，首片 90 行。

#### stock_moneyflow_mkt_dc

- **数据**：东财市场资金流向（Tushare `moneyflow_mkt_dc`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `moneyflow_mkt_dc/data/moneyflow_mkt_dc__trade_date={date_c}.parquet`。
- **字段**：15 列：`trade_date`、`close_sh`、`pct_change_sh`、`close_sz`、`pct_change_sz`、`net_amount`、`net_amount_rate`、`buy_elg_amount`、`buy_elg_amount_rate`、`buy_lg_amount`、`buy_lg_amount_rate`、`buy_md_amount`、`buy_md_amount_rate`、`buy_sm_amount`、`buy_sm_amount_rate`。样本 member `moneyflow_mkt_dc__trade_date=20260506.parquet`，首片 1 行。

#### stock_moneyflow_ths

- **数据**：同花顺个股资金流向（Tushare `moneyflow_ths`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `moneyflow_ths/data/moneyflow_ths__trade_date={date_c}.parquet`。
- **字段**：13 列：`trade_date`、`ts_code`、`name`、`pct_change`、`latest`、`net_amount`、`net_d5_amount`、`buy_lg_amount`、`buy_lg_amount_rate`、`buy_md_amount`、`buy_md_amount_rate`、`buy_sm_amount`、`buy_sm_amount_rate`。样本 member `moneyflow_ths__trade_date=20260506.parquet`，首片 5198 行。

#### stock_monthly

- **数据**：A股月线（按股票）（Tushare `monthly`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `monthly/data/monthly__ts_code={symbol}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `monthly__ts_code=000001.SZ.parquet`，首片 417 行。

#### stock_namechange

- **数据**：股票曾用名（按股票）（Tushare `namechange`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `namechange/data/namechange__ts_code={symbol}.parquet`。
- **字段**：6 列：`ts_code`、`name`、`start_date`、`end_date`、`ann_date`、`change_reason`。样本 member `namechange__ts_code=000001.SZ.parquet`，首片 8 行。

#### stock_new_share

- **数据**：新股申购信息（按区间）（Tushare `new_share`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `new_share/data/new_share__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：12 列：`ts_code`、`sub_code`、`name`、`ipo_date`、`issue_date`、`amount`、`market_amount`、`price`、`pe`、`limit_amount`、`funds`、`ballot`。样本 member `new_share__20071230_20081228.parquet`，首片 76 行。

#### stock_nineturn

- **数据**：九转序列指标（Tushare `stk_nineturn`）。
- **分片**：static；分片键 `静态（trade_date）`；归档 member 模板 `stk_nineturn/data/stk_nineturn__trade_date.parquet`。
- **字段**：13 列：`ts_code`、`trade_date`、`freq`、`open`、`high`、`low`、`close`、`vol`、`amount`、`up_count`、`down_count`、`nine_up_turn`、`nine_down_turn`。样本 member `stk_nineturn__trade_date.parquet`，首片 5512 行。

#### stock_pledge_detail

- **数据**：股权质押明细（按股票）（Tushare `pledge_detail`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `pledge_detail/data/pledge_detail__ts_code={symbol}.parquet`。
- **字段**：14 列：`ts_code`、`ann_date`、`holder_name`、`pledge_amount`、`start_date`、`end_date`、`is_release`、`release_date`、`pledgor`、`holding_amount`、`pledged_amount`、`p_total_ratio`、`h_total_ratio`、`is_buyback`。样本 member `pledge_detail__ts_code=000002.SZ.parquet`，首片 148 行。

#### stock_pledge_stat

- **数据**：股权质押统计（按区间）（Tushare `pledge_stat`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `pledge_stat/data/pledge_stat__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：7 列：`ts_code`、`end_date`、`pledge_count`、`unrest_pledge`、`rest_pledge`、`total_share`、`pledge_ratio`。样本 member `pledge_stat__20191227_20201225.parquet`，首片 3000 行。

#### stock_report_rc

- **数据**：券商盈利预测（按区间）（Tushare `report_rc`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `report_rc/data/report_rc__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：21 列：`ts_code`、`name`、`report_date`、`report_title`、`report_type`、`classify`、`org_name`、`author_name`、`quarter`、`op_rt`、`op_pr`、`tp`、`np`、`eps`、`pe`、`rd`、`roe`、`ev_ebitda`、`rating`、`max_price`、`min_price`。样本 member `report_rc__20051230_20061229.parquet`，首片 5000 行。

#### stock_repurchase

- **数据**：股票回购（按区间）（Tushare `repurchase`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `repurchase/data/repurchase__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：9 列：`ts_code`、`ann_date`、`end_date`、`proc`、`exp_date`、`vol`、`amount`、`high_limit`、`low_limit`。样本 member `repurchase__20041230_20051229.parquet`，首片 27 行。

#### stock_rewards

- **数据**：管理层薪酬与持股（Tushare `stk_rewards`）。
- **分片**：static；分片键 `静态（ts_code_stock）`；归档 member 模板 `stk_rewards/data/stk_rewards__ts_code_stock.parquet`。
- **字段**：7 列：`ts_code`、`ann_date`、`end_date`、`name`、`title`、`reward`、`hold_vol`。样本 member `stk_rewards__ts_code_stock.parquet`，首片 2736 行。

#### stock_rt_min

- **数据**：实时分钟行情（按股票/频率）（Tushare `rt_min`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `rt_min/data/rt_min__ts_code={symbol}.parquet`。
- **字段**：9 列：`ts_code`、`freq`、`time`、`open`、`close`、`high`、`low`、`vol`、`amount`。样本 member `rt_min__ts_code=000001.SZ_freq=1MIN.parquet`，首片 1 行。

#### stock_sf_month

- **数据**：社保基金月度持股统计（Tushare `sf_month`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `sf_month/data/sf_month__all.parquet`。
- **字段**：4 列：`month`、`inc_month`、`inc_cumval`、`stk_endval`。样本 member `sf_month__all.parquet`，首片 293 行。

#### stock_share_float

- **数据**：限售股解禁（按区间）（Tushare `share_float`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `share_float/data/share_float__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：7 列：`ts_code`、`ann_date`、`float_date`、`float_share`、`float_ratio`、`holder_name`、`share_type`。样本 member `share_float__20041230_20051229.parquet`，首片 138 行。

#### stock_slb_len

- **数据**：Tushare slb_len 接口数据（按区间）（Tushare `slb_len`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `slb_len/data/slb_len__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：6 列：`trade_date`、`ob`、`auc_amount`、`repo_amount`、`repay_amount`、`cb`。样本 member `slb_len__start_date=20140101_end_date=20140131.parquet`，首片 21 行。

#### stock_slb_len_mm

- **数据**：Tushare slb_len_mm 接口数据（Tushare `slb_len_mm`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `slb_len_mm/data/slb_len_mm__none.parquet`。
- **字段**：7 列：`trade_date`、`ts_code`、`name`、`ope_inv`、`lent_qnt`、`cls_inv`、`end_bal`。样本 member `slb_len_mm__none.parquet`，首片 5000 行。

#### stock_slb_sec

- **数据**：Tushare slb_sec 接口数据（按区间）（Tushare `slb_sec`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `slb_sec/data/slb_sec__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：7 列：`trade_date`、`ts_code`、`name`、`ope_inv`、`lent_qnt`、`cls_inv`、`end_bal`。样本 member `slb_sec__start_date=20140101_end_date=20140131.parquet`，首片 432 行。

#### stock_slb_sec_detail

- **数据**：Tushare slb_sec_detail 接口数据（按区间）（Tushare `slb_sec_detail`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `slb_sec_detail/data/slb_sec_detail__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：6 列：`trade_date`、`ts_code`、`name`、`tenor`、`fee_rate`、`lent_qnt`。样本 member `slb_sec_detail__start_date=20190701_end_date=20190731.parquet`，首片 515 行。

#### stock_st

- **数据**：ST 股票列表（Tushare `stock_st`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `stock_st/data/stock_st__trade_date={date_c}.parquet`。
- **字段**：5 列：`ts_code`、`name`、`trade_date`、`type`、`type_name`。样本 member `stock_st__trade_date=20160809.parquet`，首片 72 行。

#### stock_st_snapshot

- **数据**：ST 股票快照（Tushare `st`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `st/data/st__all.parquet`。
- **字段**：7 列：`ts_code`、`name`、`pub_date`、`imp_date`、`st_tpye`、`st_reason`、`st_explain`。样本 member `st__all.parquet`，首片 1000 行。

#### stock_stock_basic

- **数据**：A股基础信息（Tushare `stock_basic`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `stock_basic/data/stock_basic__all.parquet`。
- **字段**：10 列：`ts_code`、`symbol`、`name`、`area`、`industry`、`cnspell`、`market`、`list_date`、`act_name`、`act_ent_type`。样本 member `stock_basic__all.parquet`，首片 5528 行。

#### stock_stock_company

- **数据**：上市公司详细信息（按交易所）（Tushare `stock_company`）。
- **分片**：keyed；分片键 `exchange`；归档 member 模板 `stock_company/data/stock_company__exchange={symbol}.parquet`。
- **字段**：18 列：`ts_code`、`com_name`、`com_id`、`chairman`、`manager`、`secretary`、`reg_capital`、`setup_date`、`province`、`city`、`introduction`、`website`、`email`、`office`、`business_scope`、`employees`、`main_business`、`exchange`。样本 member `stock_company__exchange=BSE.parquet`，首片 754 行。

#### stock_stock_hsgt

- **数据**：沪深股通标的股票（Tushare `stock_hsgt`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `stock_hsgt/data/stock_hsgt__trade_date={date_c}.parquet`。
- **字段**：5 列：`ts_code`、`trade_date`、`type`、`name`、`type_name`。样本 member `stock_hsgt__trade_date=20260506.parquet`，首片 2000 行。

#### stock_surv

- **数据**：机构调研记录（Tushare `stk_surv`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `stk_surv/data/stk_surv__none.parquet`。
- **字段**：9 列：`ts_code`、`name`、`surv_date`、`fund_visitors`、`rece_place`、`rece_mode`、`rece_org`、`org_type`、`comp_rece`。样本 member `stk_surv__none.parquet`，首片 400 行。

#### stock_suspend_daily

- **数据**：停复牌信息（Tushare `suspend_d`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `suspend_d/data/suspend_d__trade_date={date_c}.parquet`。
- **字段**：4 列：`ts_code`、`trade_date`、`suspend_timing`、`suspend_type`。样本 member `suspend_d__trade_date=20000104.parquet`，首片 8 行。

#### stock_sw_daily

- **数据**：申万行业指数日线（Tushare `sw_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `sw_daily/data/sw_daily__trade_date={date_c}.parquet`。
- **字段**：15 列：`ts_code`、`trade_date`、`name`、`open`、`low`、`high`、`close`、`change`、`pct_change`、`vol`、`amount`、`pe`、`pb`、`float_mv`、`total_mv`。样本 member `sw_daily__trade_date=20000104.parquet`，首片 151 行。

#### stock_sz_daily_info

- **数据**：深交所每日交易概况（Tushare `sz_daily_info`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `sz_daily_info/data/sz_daily_info__trade_date={date_c}.parquet`。
- **字段**：9 列：`trade_date`、`ts_code`、`count`、`amount`、`vol`、`total_share`、`total_mv`、`float_share`、`float_mv`。样本 member `sz_daily_info__trade_date=20260506.parquet`，首片 14 行。

#### stock_tdx_daily

- **数据**：通达信日线行情（Tushare `tdx_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `tdx_daily/data/tdx_daily__trade_date={date_c}.parquet`。
- **字段**：38 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_change`、`vol`、`amount`、`rise`、`vol_ratio`、`turnover_rate`、`swing`、`up_num`、`down_num`、`limit_up_num`、`limit_down_num`、`lu_days`、`3day`、`5day`、`10day`、`20day`、`60day`、`mtd`、`ytd`、`1year`、`pe`、`pb`、`float_mv`、`ab_total_mv`、`float_share`、`total_share`、`bm_buy_net`、`bm_buy_ratio`、`bm_net`、`bm_ratio`。样本 member `tdx_daily__trade_date=20260506.parquet`，首片 615 行。

#### stock_tdx_index

- **数据**：通达信指数行情（Tushare `tdx_index`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `tdx_index/data/tdx_index__none.parquet`。
- **字段**：9 列：`ts_code`、`trade_date`、`name`、`idx_type`、`idx_count`、`total_share`、`float_share`、`total_mv`、`float_mv`。样本 member `tdx_index__none.parquet`，首片 1000 行。

#### stock_tdx_member

- **数据**：通达信板块成分（Tushare `tdx_member`）。
- **分片**：static；分片键 `静态（none）`；归档 member 模板 `tdx_member/data/tdx_member__none.parquet`。
- **字段**：4 列：`ts_code`、`trade_date`、`con_code`、`con_name`。样本 member `tdx_member__none.parquet`，首片 3000 行。

#### stock_ths_daily

- **数据**：同花顺行业/概念日线（Tushare `ths_daily`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `ths_daily/data/ths_daily__trade_date={date_c}.parquet`。
- **字段**：12 列：`ts_code`、`trade_date`、`open`、`high`、`low`、`close`、`pre_close`、`avg_price`、`change`、`pct_change`、`vol`、`turnover_rate`。样本 member `ths_daily__trade_date=20070801.parquet`，首片 65 行。

#### stock_ths_hot

- **数据**：同花顺热门榜（Tushare `ths_hot`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `ths_hot/data/ths_hot__trade_date={date_c}.parquet`。
- **字段**：11 列：`trade_date`、`data_type`、`ts_code`、`ts_name`、`rank`、`pct_change`、`current_price`、`hot`、`concept`、`rank_time`、`rank_reason`。样本 member `ths_hot__trade_date=20260501.parquet`，首片 444 行。

#### stock_ths_index

- **数据**：同花顺指数列表（Tushare `ths_index`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `ths_index/data/ths_index__all.parquet`。
- **字段**：6 列：`ts_code`、`name`、`count`、`exchange`、`list_date`、`type`。样本 member `ths_index__all.parquet`，首片 1725 行。

#### stock_ths_member

- **数据**：同花顺概念成分（按股票）（Tushare `ths_member`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `ths_member/data/ths_member__ts_code={symbol}.parquet`。
- **字段**：3 列：`ts_code`、`con_code`、`con_name`。样本 member `ths_member__ts_code=700001.TI__snapshot=20260715.parquet`，首片 5531 行。

#### stock_top10_floatholders

- **数据**：十大流通股东（按股票）（Tushare `top10_floatholders`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `top10_floatholders/data/top10_floatholders__ts_code={symbol}.parquet`。
- **字段**：9 列：`ts_code`、`ann_date`、`end_date`、`holder_name`、`hold_amount`、`hold_ratio`、`hold_float_ratio`、`hold_change`、`holder_type`。样本 member `top10_floatholders__ts_code=000001.SZ.parquet`，首片 690 行。

#### stock_top10_holders

- **数据**：十大股东（按股票）（Tushare `top10_holders`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `top10_holders/data/top10_holders__ts_code={symbol}.parquet`。
- **字段**：9 列：`ts_code`、`ann_date`、`end_date`、`holder_name`、`hold_amount`、`hold_ratio`、`hold_float_ratio`、`hold_change`、`holder_type`。样本 member `top10_holders__ts_code=000001.SZ.parquet`，首片 298 行。

#### stock_top_inst

- **数据**：机构持仓排名（Tushare `top_inst`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `top_inst/data/top_inst__trade_date={date_c}.parquet`。
- **字段**：10 列：`trade_date`、`ts_code`、`exalter`、`buy`、`buy_rate`、`sell`、`sell_rate`、`net_buy`、`side`、`reason`。样本 member `top_inst__trade_date=20120104.parquet`，首片 380 行。

#### stock_top_list

- **数据**：龙虎榜上榜明细（Tushare `top_list`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `top_list/data/top_list__trade_date={date_c}.parquet`。
- **字段**：15 列：`trade_date`、`ts_code`、`name`、`close`、`pct_change`、`turnover_rate`、`amount`、`l_sell`、`l_buy`、`l_amount`、`net_amount`、`net_rate`、`amount_rate`、`float_values`、`reason`。样本 member `top_list__trade_date=20050119.parquet`，首片 1 行。

#### stock_trade_cal

- **数据**：A股交易日历（按区间）（Tushare `trade_cal`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `trade_cal/data/trade_cal__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：4 列：`exchange`、`cal_date`、`is_open`、`pretrade_date`。样本 member `trade_cal__20000101_20001231.parquet`，首片 366 行。

#### stock_us_balancesheet

- **数据**：美股资产负债表（按股票）（Tushare `us_balancesheet`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `us_balancesheet/data/us_balancesheet__ts_code={symbol}.parquet`。
- **字段**：7 列：`ts_code`、`end_date`、`ind_type`、`name`、`ind_name`、`ind_value`、`report_type`。样本 member `us_balancesheet__ts_code=A.parquet`，首片 2753 行。

#### stock_us_basic

- **数据**：美股基础信息（Tushare `us_basic`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `us_basic/data/us_basic__all.parquet`。
- **字段**：6 列：`ts_code`、`name`、`enname`、`classify`、`list_date`、`delist_date`。样本 member `us_basic__all.parquet`，首片 6000 行。

#### stock_us_cashflow

- **数据**：美股现金流量表（按股票）（Tushare `us_cashflow`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `us_cashflow/data/us_cashflow__ts_code={symbol}.parquet`。
- **字段**：7 列：`ts_code`、`end_date`、`ind_type`、`name`、`ind_name`、`ind_value`、`report_type`。样本 member `us_cashflow__ts_code=A.parquet`，首片 2394 行。

#### stock_us_daily_adj

- **数据**：美股复权日线（按股票）（Tushare `us_daily_adj`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `us_daily_adj/data/us_daily_adj__ts_code={symbol}.parquet`。
- **字段**：19 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_change`、`vol`、`amount`、`vwap`、`adj_factor`、`turnover_ratio`、`free_share`、`total_share`、`free_mv`、`total_mv`、`exchange`。样本 member `us_daily_adj__ts_code=A.parquet`，首片 6816 行。

#### stock_us_fina_indicator

- **数据**：美股财务指标（按股票）（Tushare `us_fina_indicator`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `us_fina_indicator/data/us_fina_indicator__ts_code={symbol}.parquet`。
- **字段**：69 列：`ts_code`、`end_date`、`ind_type`、`security_name_abbr`、`accounting_standards`、`notice_date`、`start_date`、`std_report_date`、`financial_date`、`currency`、`date_type`、`report_type`、`operate_income`、`operate_income_yoy`、`gross_profit`、`gross_profit_yoy`、`parent_holder_netprofit`、`parent_holder_netprofit_yoy`、`basic_eps`、`diluted_eps`、`gross_profit_ratio`、`net_profit_ratio`、`accounts_rece_tr`、`inventory_tr`、`total_assets_tr`、`accounts_rece_tdays`、`inventory_tdays`、`total_assets_tdays`、`roe_avg`、`roa`、`current_ratio`、`speed_ratio`、`ocf_liqdebt`、`debt_asset_ratio`、`equity_ratio`、`basic_eps_yoy`、`gross_profit_ratio_yoy`、`net_profit_ratio_yoy`、`roe_avg_yoy`、`roa_yoy`、`debt_asset_ratio_yoy`、`current_ratio_yoy`、`speed_ratio_yoy`、`currency_abbr`、`total_income`、`total_income_yoy`、`premium_income`、`premium_income_yoy`、`basic_eps_cs`、`basic_eps_cs_yoy`、`diluted_eps_cs`、`payout_ratio`、`capitial_ratio`、`roe`、`roe_yoy`、`debt_ratio`、`debt_ratio_yoy`、`net_interest_income`、`net_interest_income_yoy`、`diluted_eps_cs_yoy`、`loan_loss_provision`、`loan_loss_provision_yoy`、`loan_deposit`、`loan_equity`、`loan_assets`、`deposit_equity`、`deposit_assets`、`rol`、`rod`。样本 member `us_fina_indicator__ts_code=A.parquet`，首片 87 行。

#### stock_us_tbr

- **数据**：美国短期国债利率（按期限）（Tushare `us_tbr`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `us_tbr/data/us_tbr__all.parquet`。
- **字段**：11 列：`date`、`w4_bd`、`w4_ce`、`w8_bd`、`w8_ce`、`w13_bd`、`w13_ce`、`w26_bd`、`w26_ce`、`w52_bd`、`w52_ce`。样本 member `us_tbr__all.parquet`，首片 2000 行。

#### stock_us_tltr

- **数据**：美国长期国债利率（Tushare `us_tltr`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `us_tltr/data/us_tltr__all.parquet`。
- **字段**：4 列：`date`、`ltc`、`cmt`、`e_factor`。样本 member `us_tltr__all.parquet`，首片 2000 行。

#### stock_us_tradecal

- **数据**：美股交易日历（按区间）（Tushare `us_tradecal`）。
- **分片**：range；分片键 `start_date + end_date`；归档 member 模板 `us_tradecal/data/us_tradecal__start_date={start_date_c}_end_date={end_date_c}.parquet`。
- **字段**：3 列：`cal_date`、`is_open`、`pretrade_date`。样本 member `us_tradecal__20000101_20001231.parquet`，首片 366 行。

#### stock_us_trltr

- **数据**：美国实际长期利率（Tushare `us_trltr`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `us_trltr/data/us_trltr__all.parquet`。
- **字段**：2 列：`date`、`ltr_avg`。样本 member `us_trltr__all.parquet`，首片 2000 行。

#### stock_us_trycr

- **数据**：美国国债收益率曲线（Tushare `us_trycr`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `us_trycr/data/us_trycr__all.parquet`。
- **字段**：6 列：`date`、`y5`、`y7`、`y10`、`y20`、`y30`。样本 member `us_trycr__all.parquet`，首片 2000 行。

#### stock_us_tycr

- **数据**：美国国债收益率曲线（多期限）（Tushare `us_tycr`）。
- **分片**：static；分片键 `静态（all）`；归档 member 模板 `us_tycr/data/us_tycr__all.parquet`。
- **字段**：13 列：`date`、`m1`、`m2`、`m3`、`m6`、`y1`、`y2`、`y3`、`y5`、`y7`、`y10`、`y20`、`y30`。样本 member `us_tycr__all.parquet`，首片 2000 行。

#### stock_week_month_adj

- **数据**：A股周/月线复权因子（Tushare `stk_week_month_adj`）。
- **分片**：static；分片键 `静态（freq_weekly）`；归档 member 模板 `stk_week_month_adj/data/stk_week_month_adj__freq_weekly.parquet`。
- **字段**：21 列：`ts_code`、`trade_date`、`end_date`、`freq`、`open`、`high`、`low`、`close`、`pre_close`、`open_qfq`、`high_qfq`、`low_qfq`、`close_qfq`、`open_hfq`、`high_hfq`、`low_hfq`、`close_hfq`、`vol`、`amount`、`change`、`pct_chg`。样本 member `stk_week_month_adj__freq_weekly.parquet`，首片 1765 行。

#### stock_weekly

- **数据**：A股周线（按股票）（Tushare `weekly`）。
- **分片**：keyed；分片键 `ts_code`；归档 member 模板 `weekly/data/weekly__ts_code={symbol}.parquet`。
- **字段**：11 列：`ts_code`、`trade_date`、`close`、`open`、`high`、`low`、`pre_close`、`change`、`pct_chg`、`vol`、`amount`。样本 member `weekly__ts_code=000001.SZ.parquet`，首片 1751 行。

#### stock_weekly_monthly

- **数据**：A股周月线行情（Tushare `stk_weekly_monthly`）。
- **分片**：static；分片键 `静态（freq_weekly）`；归档 member 模板 `stk_weekly_monthly/data/stk_weekly_monthly__freq_weekly.parquet`。
- **字段**：13 列：`ts_code`、`trade_date`、`end_date`、`freq`、`open`、`high`、`low`、`close`、`pre_close`、`vol`、`amount`、`change`、`pct_chg`。样本 member `stk_weekly_monthly__freq_weekly.parquet`，首片 1765 行。

#### stock_wz_index

- **数据**：闻舟（WZ）利率与收益率指标（Tushare `wz_index`）。
- **分片**：date；分片键 `trade_date`；归档 member 模板 `wz_index/data/wz_index__trade_date={date_c}.parquet`。
- **字段**：13 列：`date`、`comp_rate`、`center_rate`、`micro_rate`、`cm_rate`、`sdb_rate`、`om_rate`、`aa_rate`、`m1_rate`、`m3_rate`、`m6_rate`、`m12_rate`、`long_rate`。样本 member `wz_index__trade_date=20000104.parquet`，首片 2324 行。
