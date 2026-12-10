# 不扩散原则

> 一条贯穿 fetch → clean → slice → select → derive 全流程的总原则。

## 定义

上游发生变动（抓到新源、补到新数据、修正了缺漏）时，**只有直接下游会被触发重算**。
重算完成后，如果结果与变动前**在统计意义上没有变化**，就**不改动原有数据结果**
（不重写 parquet、不重写 manifest、不更新 mtime）。这样再下一个阶段看不到任何变化，
也就不会被触发。**只有实际发生变化，才允许继续向下游扩散。**

## 为什么必须有这条

没有它的时候，一次回补会沿着整条链把每一层都重算一遍。而多数回补对最终结果其实没有
影响——比如 hist 补到的数据与 daily 已有的数据一致。按 mtime 一路传播会让下游反复做
无效计算，也让"数据还在变"的信号失真。这条原则把变化限制在**真正发生变化的那一层**。

## 判定链

每个阶段都按这三步走：

| 步骤 | 判断 | 动作 |
| --- | --- | --- |
| 1. 触发 | 上游输入的 fingerprint 变了？ | 否 → 不动；是 → 重算本阶段 |
| 2. 比较 | 新结果与旧结果统计意义上相同？ | 是 → **抑制写盘**：保留旧文件与 mtime，`changed=false` |
| 3. 扩散 | 结果真的变了？ | 是 → 原子写盘 + 更新 manifest/mtime → 下一阶段被触发 |

## 等价判定算法

比较结果是否等价，按四步走（顺序不能颠倒）：

1. **字段与顺序**：列名、列顺序、行数必须一致。列顺序不同会让后续所有行的按位比较
   都失败，所以必须先排除。
2. **行顺序**：如果有 `symbol` / `trade_date` 这类键列，它们的顺序也必须一致。
   行序不同视为变化——不做隐式排序，避免"看起来一样但被吞掉"的静默错误。
3. **diff 找不同行**：逐列比较，定位真正不同的单元格。
4. **统计容差**：只有数值列的差异才走容判，其余类型严格相等。容差沿用 old-fetch
   `utils/values.py` 的两级判据：

   | 判据 | 阈值 | 覆盖 |
   | --- | --- | --- |
   | 绝对差 | ≤ 0.01（A 股 tick size） | 价格、change 的"分"级差异 |
   | 相对差 | ≤ 1e-4 | volume / amount 等大数值的浮点末位抖动 |

   NA 位置必须逐格一致。任何比较异常按"不相等"处理（保守：宁可多算一次，不漏真变化）。

四步都无差异 → 数据没变 → 抑制写盘。

## 开关

等价比较需要读旧 parquet 并逐列比对，是**有成本的**。当明确希望无条件重写时用：

```
--no-equivalence-check
```

- `darwin-select --no-equivalence-check` / `darwin-derive --no-equivalence-check`
- `select_batch.sh --no-equivalence-check` / `derive_batch.sh --no-equivalence-check`
- wrapper 同样接受该参数并透传给 python

该开关只影响第 2 步（比较），不影响第 1 步（触发）与第 3 步（写盘）。

## 各层的现状

| 层 | 触发依据 | 抑制写盘 |
| --- | --- | --- |
| fetch | prefilter 看终态记录 | 有终态 → 不请求 |
| clean | fetch done 的 mtime join | 有 clean done → 不重洗 |
| slice | `src_max_mtime_ns` vs 目录最大 mtime | 相等 → 不重切 |
| select (stage 1/2) | `input_fingerprint` | 上述等价算法 → 不变则不写 |
| derive | 依赖的 select 输出 | 同上（与 select 共用 `equivalence.df_equal`） |

**实现位置**：`src/darwin_fetcher/equivalence.py::df_equal`（`selector._df_equal` 是该函数的
兼容别名）。Stage 1、Stage 2 都从这一处导入，判据（列/键顺序 → diff → 两级容差 →
NA 位置一致 → 异常按"变化"）不变；要收紧或放宽等价口径只改这一处。
`relative_to_root` 与 `sort_for_output` 也在同一模块，root 逐单元显式传入，
不再使用模块级可变全局。

一句话：**上游变化只触发一层重算；重算结果不变就原地不动，变化才向下传播。**
