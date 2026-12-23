# PMU 采集与 SPEC 汇总

复制整个 `pmu/` 目录即可使用。需要 Python 3.9+ 和 Linux perf，离线汇总只用 Python 标准库。采集优先使用 `~/perf`，也可以用 `--perf` 或 `PMU_PERF` 指定其他路径。

`~/runspec/pmu/collect_pmu.py` 可直接运行，也可以用 `python3 ~/runspec/pmu/collect_pmu.py` 调用。无需切换工作目录或设置 `PYTHONPATH`。

## 独立采集

```bash
~/runspec/pmu/collect_pmu.py -o result --stdin input.txt --stdout output.txt --stderr errors.txt -- ./program arg1 arg2
PMU_PROFILE=branch PMU_REPEAT=2 ~/runspec/pmu/collect_pmu.py -o branch -- ./program
~/runspec/pmu/collect_pmu.py --platform auto --profile branch -o once -- ./program
~/runspec/pmu/collect_pmu.py --profile generic -o basic -- /bin/ls -l
~/runspec/pmu/collect_pmu.py --profile two_counters -o example -- /bin/ls -l
```

`-o` 使用新目录，省略时在当前目录生成唯一目录。工作负载的路径相对其工作目录解析。采集器把指标 CSV 写到自己的标准输出，进度与错误写到标准错误，`--quiet` 关闭正常提示和指标打印。

- 默认不把调用者的标准流交给被测程序。无输入时读取 `/dev/null`，未指定输出文件时写到结果目录中的 `stdout` 和 `stderr`。
- 每个事件组独立打开输入文件。管道需显式使用 `--stdin -`，先缓存在临时文件，再逐次重读。
- 只保留最后一次执行的程序输出。默认覆盖，`--append-stdout` 和 `--append-stderr` 分别追加。两路指向同一文件时合并，采用 stdout 的写入模式。早期失败的诊断会转给采集器的标准错误。
- 每个事件组串行运行一次。`--repeat N` 可重复 N 轮，总执行次数为 N 乘以事件组数。只用于可重放的非交互命令。程序自行写入的文件、缓存和外部状态不会回滚。
- 采集器沿用外部调度，不选核、不加锁、不记录核号。需要固定在同一核时可用 `taskset -c 24 ~/runspec/pmu/collect_pmu.py -- ./program`。

## 平台与采集方案

先选平台（`platform`），再选该平台的采集方案（`profile`）。同一条命令可在 Zen 5、GNR、Neoverse V2 和 V3 上运行。采集时命令行选项优先，其次是环境变量，最后是默认值。

| 命令行 | 环境变量 | 默认值 | 作用 |
|---|---|---|---|
| `--platform` | `PMU_PLATFORM` | `auto` | 自动识别 CPU，也可手动指定 `zen5`、`gnr`、`v2`、`v3`、`generic` |
| `--profile` | `PMU_PROFILE` | `default` | 可选 `branch`、`generic`、`two_counters` 或可信的 Python 配置路径 |
| `--repeat` | `PMU_REPEAT` | `1` | 每条输入命令的采集轮数，必须为正整数 |
| `--perf` | `PMU_PERF` | 先找 `~/perf`，再查 `PATH` | perf 可执行文件 |

| 平台 | 自动匹配条件 | `default` | `branch` |
|---|---|---|---|
| `zen5` | AuthenticAMD，Family 26，Model 2 | 8 组，33 项指标 | 1 组，7 项指标 |
| `gnr` | GenuineIntel，Family 6，Model 173 | 5 组，33 项指标 | 1 组，7 项指标 |
| `v2` | Arm implementer 0x41，CPU part 0xd4f | 5 组，33 列 | 1 组，7 项指标 |
| `v3` | Arm implementer 0x41，CPU part 0xd83 | 5 组，33 列 | 1 组，7 项指标 |
| `generic` | 其他 CPU | 1 组，5 项通用指标 | 未定义 |

### branch

只需运行一次程序就能同时测到四个计数。输出 `instructions`、`cycles`、`ipc`、`branches`、`branch_misses`、`branch_miss_ratio`（误预测数除以退休分支数）和 `branch_mpki`（每千条退休指令的误预测数）。

| 平台 | 退休分支 | 退休误预测分支 |
|---|---|---|
| Zen 5 | `ex_ret_brn` (`r00c2`) | `ex_ret_brn_misp` (`r00c3`) |
| GNR | `br_inst_retired.all_branches` (`r00c4`) | `br_misp_retired.all_branches` (`r00c5`) |
| Neoverse V2 / V3 | `br_retired` (`r21`) | `br_mis_pred_retired` (`r22`) |

### default

四个平台的默认方案均输出指令数、周期数和工作簿中的 31 项指标。Zen 5 的组号为 `1` 到 `8`，其余平台为 `1` 到 `5`，平台由 `platform` 字段标识。同号组在不同平台上的用途可以不同。首轮第 1 组日志为 `001-1.perf`，在 Python 中用字符串组号访问计数，如 `counts["4", "l2_rqsts.rfo_miss"]`。通用配置和自定义配置保留各自的组名。

每组都测退休指令和核心周期。Zen 5 前两项为 `r00c0`、`r0076`，GNR 最后两项为 `r003c`、`r00c0`。GNR 第 1 组将 PMC0 专属事件放在首位，第 2、3、4 组的前四项都要求 PMC0–3，保持列表顺序。旧版分组日志不再适用，汇总时会核对 `result.json` 中的分组配置。

| 组号 | Zen 5 | GNR | Neoverse V2 / V3 |
|---|---|---| --- |
| 1 | 主 IPC、一级四项槽位 | 主 IPC、一级槽位、前端及错误推测 | 主 IPC、一级槽位 |
| 2 | 前端延迟和后端等待 | 后端、ITLB 和 L3 | 退休分支及误预测 |
| 3 | 退休分支、重启和微码操作 | L1I、分支、退休访存和 STLB 命中 | L1I、ITLB 和取指遍历 |
| 4 | L1I | L2 读写、L1D 回填估计和退休拆分 | L1D、DTLB 和数据遍历 |
| 5 | ITLB 与取指遍历 | 数据页表遍历 | 统一 L2 和 LLC 读 |
| 6 | L1D 和 L1 DTLB | — | — |
| 7 | L3 供数来源估计 | — | — |
| 8 | L2 读写和数据页表遍历 | — | — |

`--profile generic` 在各平台均可使用，采集 Linux 的 cycles、instructions、branches、branch-misses。实际支持取决于目标 PMU、内核、权限及硬件计数器数量。若最多只能同时测两项，可用内置的 `two_counters`。仅在确认事件编码和计数器限制匹配时手动选择特定架构。

### Neoverse V2 / V3

```bash
PMU_PROFILE=default ~/runspec/pmu/collect_pmu.py -o trial -- ./program
~/runspec/pmu/collect_pmu.py --report trial
```

- 每组都含 `inst_retired` 和 `cpu_cycles`。使用 `r08/name=inst_retired/` 等原始选择器，适配名称不同的 Arm 核心 PMU。默认方案需要一个周期计数器和至多六个可编程计数器。硬件或虚拟机无法同时调度时，采集报错退出。
- 第 1 组用前端和后端停顿槽之和代替 `stall_slot`。V2 每周期 8 槽，用 `br_mis_pred` 做 1、3、4 周期的前端、后端和错误推测修正。V3 每周期 10 槽，将 `stall_frontend_flush` 对应的比例从前端转到错误推测。第 2 组的分支指标都只用退休事件。各项均按比例输出。8 项二级 TMA 缺少等价的总槽位拆分，保留指标列，值留空。
- V2 使用标准 TLB 访问及遍历事件，数据侧遍历可能包含软件预取。V3 用 `l1i_tlb_rd`、`l1d_tlb_rw`、`itlb_walk_rd` 和 `dtlb_walk_rw` 选择需求请求。两代的 `l1d_tlb_refill` 均可能包含预取，访问分母与回填范围存在差异。
- V2 的 L1D 采用回填与访问，V3 使用 `l1d_cache_miss` 和 `l1d_cache_rw`。两代的 L1I 和 L2 使用内核预定义的回填与访问指标。统一 L2 包含取指，V3 的 L2 还计入预取。沿用 `l3_*` 列名展示 LLC 读，具体层级由硬件配置决定，不含写分配。不能直接等同于 x86 的数据读写请求。
- 指标依据为 Arm [V2](https://documentation-service.arm.com/static/66f715dc1669c0388dca6d08) 和 [V3](https://documentation-service.arm.com/static/66f71ac61669c0388dca6d9b) 的 Core Telemetry Specification，以及内核 [N2/V2](https://github.com/torvalds/linux/tree/master/tools/perf/pmu-events/arch/arm64/arm/neoverse-n2-v2) 和 [V3](https://github.com/torvalds/linux/tree/master/tools/perf/pmu-events/arch/arm64/arm/neoverse-v3) 事件表。V2 已实机短测，V3 仅验证了编码、公式和离线汇总。

## Python 调用与扩展

在 `pmu/` 的上一级目录或将该目录添加到 `PYTHONPATH` 后调用库。每次采集在独立子进程内执行，调用者的 CPU 亲和性和子进程管理不变。

```python
import csv
import pmu

result = pmu.collect(["/bin/cat"], output="sample", stdin="input.txt",
                     stdout="output.txt", stderr="err.txt", profile="branch")
print(result["metrics"]["ipc"])

# 同一配置的多条命令，可把各次 raw.csv 的行放在一起计算。
profile = pmu.load_profile(result["profile"], platform=result["platform"])
with open("sample/raw.csv", newline="") as f:
    events, metrics = pmu.summarize(profile, csv.DictReader(f))
print(metrics)

# 只生成 argv，不执行。
args = pmu.command(["./program", "arg 1"], output="run-dir", stdin="input.txt")
```

内置方案按平台放在 [zen5.py](zen5.py)、[gnr.py](gnr.py) 和 [neoverse.py](neoverse.py)。每个平台的 `EVENTS` 只定义一次事件名与编码。为现有平台增加方案时，参考 `BRANCH_GROUPS` 按顺序选取事件，实现指标函数，再把二者登记到该平台的 `PROFILES`（Arm 为 `V2_PROFILES` 或 `V3_PROFILES`）。其他平台无需同步增加同名方案。新平台的自动识别和注册在 [__init__.py](__init__.py) 中。

临时方案也可以独立保存为 `example.py`，通过 `--profile /path/to/example.py` 或 `PMU_PROFILE=/path/to/example.py` 加载。

```python
from pmu import Profile, execution_metrics, ratio


def metrics(counts):
    return {
        **execution_metrics(counts["execution", "instructions"], counts["execution", "cycles"]),
        "branch_miss_ratio": ratio(
            counts["branch", "branch-misses"], counts["branch", "branches"]
        ),
    }


PROFILE = Profile("my_events", {
    "execution": ["cycles", "instructions"],
    "branch": ["branches", "branch-misses"],
}, metrics)
```

组名映射到按顺序排列的 perf 事件名列表，或映射到 `{输出名: 编码}`。编码可写成 `r00c0` 等当前平台的原始码，或完整的 `cpu/event=...,umask=...,name=输出名/`。指标函数接收 `counts[组名, 输出名]` 的整数计数，返回由指标名映射到数值或 None 的字典。跨组比率各用同组分母。自定义方案由采集和汇总两端显式加载，使用绝对路径，避免工作目录变化。配置文件执行 Python 代码，请只加载受信任的文件。

## 接入 runspec.py

两种回调都继承以上四个采集环境变量。例如在 Bash 中用 `PMU_PROFILE=branch PMU_REPEAT=2 ~/runspec/runspec.py ...` 只采集分支方案，每条命令测两次。以下示例省略这两个变量时采用默认方案，每条命令采集一轮。输入、输出和日志路径由 runspec 逐条指定。

### 方式一，使用 --cmd-script

在目标机上用 Bash 执行。命令使用准备好的 SPEC CPU2017 test 工作目录，示例选择三个 benchmark，测全部时把 `-b 500,503,519` 改为 `-b all`。需要保留原测试输出时，先复制工作目录。

```bash
if [[ -d "$HOME/xt_benchmark/spec2017_just_run" ]]; then
    root="$HOME/xt_benchmark"
    exe="$root/spec2017_exe/base.x86_64.gcc16.O3.lto.znver5.znver5.jemalloc"
else
    root=/data/lxy497151/xt_benchmark
    exe="$root/spec2017_exe/x86_64/base.x86_64.gcc16.O3.lto.graniterapids.graniterapids"
fi
stamp=$(date +%Y%m%d-%H%M%S)
logs="$HOME/runspec_result/pmu_2017_test_$stamp"
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1
~/runspec/runspec.py --dir "$root/spec2017_just_run" --exe "$exe" --no_copy_exe \
    -i test -b 500,503,519 -t 1 --title pmu --stamp "$stamp" \
    --cmd-script "$HOME/runspec/pmu/collect_pmu.py" &&
~/runspec/pmu/collect_pmu.py --report "$logs"
```

### 方式二，使用 --cmd-eval

可将上面的 `--cmd-script "$HOME/runspec/pmu/collect_pmu.py"` 换成下列参数，同样使用脚本适配器构建参数。

```bash
--cmd-eval '__import__("pmu").build(ctx)'
```

也可以自己构造 argv，按需加入 `--profile` 等选项。

```bash
--cmd-eval '[
    os.path.expanduser("~/runspec/pmu/collect_pmu.py"),
    "--quiet", "--output", log + ".pmu",
    opt("--stdin", stdin), opt("--stdout", stdout), opt("--stderr", stderr),
    "--append-stdout" if append_stdout else None,
    "--append-stderr" if append_stderr else None,
    "--", *argv
]'
```

表达式和脚本都不要用 `inherit()` 再绑定程序的重定向。runspec 的 `--redirect_stderr` 只重定向采集器的诊断。

`-t 1` 是 runspec 的默认值，每次只运行一条输入命令。固定核时在 `~/runspec/runspec.py` 前加 `taskset -c 24` 即可。runspec 的 `--repeat N` 按套件重复，每轮单独汇总。超时和耗时覆盖所有事件组，分数不能用作单次 SPEC 成绩。

## 汇总结果

每个输入命令独占 `<ctx.log>.pmu/`。采集器当场解析、校验各组 `.perf`，写出 `raw.csv` 和 `metrics.csv`，最后生成 `result.json` 标记成功。完成后可将 `.perf` 单独归档。

`~/runspec/pmu/collect_pmu.py --report LOGDIR` 只从各命令的 `raw.csv` 取计数，按 `result.json` 核对平台、方案、分组和采集轮数。`result.json` 和各份 CSV 都记录 `platform` 与 `profile`。汇总忽略当前机器的 CPU 和采集环境变量，拒绝混合不同平台或方案的结果。组内 IPC 和指标全部重算，不读取 `.perf` 或 `metrics.csv`。缺少 `raw.csv`、缺项、重复记录和计时异常都会报错。自定义方案请指定相同的 `--profile FILE.py`。

汇总器优先使用 runspec 同名 `.json` 清单核对输入命令和轮次，缺少顶层清单时使用 `run_NNN/result.json`。所有清单都缺失时，仍可按标准 `.pmu` 目录名汇总，但无法发现已丢失的整个命令目录。默认写入 `LOGDIR/summary/`，可用 `-o` 指定独立的汇总目录。标准输出为 benchmark 指标 CSV。

| 文件 | 每行含义 |
|---|---|
| `raw.csv` | 每条命令、每次采集、每组的单个事件 |
| `metrics.csv` | 每条输入命令的指标，名称和数量由配置决定 |
| `benchmark_raw.csv` | 同一轮次同一 benchmark 内，按组和事件汇总的计数 |
| `benchmark_metrics.csv` | 由上述汇总计数计算的指标，不对各条命令的比率做算术平均 |

内置配置在 `metrics.csv` 和 `benchmark_metrics.csv` 的标识列之后依次输出 `instructions`、`cycles`、`ipc`。`result.json` 的 `metrics` 字段使用相同名称。三项都取第一组，四个硬件平台均为 `1`，generic 为 `core`，two_counters 为 `execution`。

同一轮 SPEC 的不同输入命令先累加第一组指令数和周期数，再相除得到 IPC。采集器的 `--repeat N` 也按第一组累计 N 轮，runspec 的各轮则分别输出。其他组重复采集的指令和周期不计入这两个总数。MPKI 等指标仍使用各自同组分母。四个硬件平台的每组 IPC 仍在 `raw.csv`、`benchmark_raw.csv` 的退休指令行以及 `result.json` 的 `group_ipc` 中保留。

分支误预测、页表遍历和缓存或 TLB 未命中的比率统一使用 `_ratio` 后缀。`branch_miss_ratio` 以退休分支数为分母，`itlb_walk_ratio` 和 `dtlb_walk_ratio` 分别以指令和数据 TLB 的访问数为分母。`_mpki` 表示每千条退休指令的事件次数。

比率和槽位占比以小数存储，如 0.125 表示 12.5%。GNR 的 L1I 和指令 TLB 缺少同口径访问分母，三个比率留空，MPKI 正常计算。

指标不可用或分母为零时，CSV 文件和标准输出保留空字段，JSON 写入 `null`，Python 返回 `None`。实际测得的零值仍为数字。原始事件的 `count` 必须是非负整数，留空会导致汇总报错。

- Zen 5 第 1 组同时测量四项一级指标。第 2 组内计算完全断供占前端空槽的比例，以及等待加载占无退休周期的比例，分别分摊第 1 组的前端和后端受限。第 3 组内计算分支误预测与重启占比，分摊第 1 组的错误推测。轻量操作占比为第 1 组退休占比减去第 3 组微码占比。第 6 组 L1D 按需求数据回填计，分母从派发数中扣除软件预取。L2 数据读写请求不含 L2 自身预取，仍可能包含上游预取。L3 使用第 7 组的总回填及本地来源估计。
- GNR 核心受限为第 1 组后端占比减去第 2 组访存占比，轻量操作为第 1 组退休占比减去第 4 组重量级操作占比。两个差值最低为零。第 4 组的 L2 数据读与 RFO 之和除以本组指令数，再除以第 3 组的每指令退休访存数，得到 L1D 未命中率估计值。L1D MPKI 只使用第 4 组。L2 读写未命中率使用第 4 组，L3 只计核外需求读。第 5 组的 DTLB 遍历与第 3 组的 STLB 命中分别按本组分母归一化后相加。
- 两机的部分 TLB 计数及 GNR 的取指、读写请求会计入预取。原始事件范围沿用工作簿，未通过关闭预取器改变测试条件。

每组只统计进程用户态，保持强分组、固定组长和禁止缩放。GNR 的低位计数器顺序已按两台实机的约束排好。若普通用户无权访问 PMU、程序失败、计数缺失、全组为零、输出顺序错误或逐事件的启用和运行时间不相等，脚本返回非零。此时查看对应日志并换新目录重测。
