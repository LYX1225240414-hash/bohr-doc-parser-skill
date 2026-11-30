---
name: literature-pdf-parser
description: "面向科研 PDF 文献解析的 Agent Skill：内置可离线运行的 resources/pdf_parser.py，逐页抽取正文、题注、脚注、表格、公式、图表与章节层次，按块左边缘聚类校正双栏/多栏阅读顺序并剔除页眉页脚，还原多级章节树（1/1.1/1.1.1）、窄间距与跨页续表，为每段结论绑定页码与区块锚点并做真实短引回查，输出带计数自检的 result.json 与 ARM v1.1 复核产物；当用户要求解析、结构化或逐字抽取科研文献时使用，支持中英文与扫描件。"
---

# 文献文档解析：提得全、排得对、拆得清、核得回

把真实 PDF 变成**可继续使用、可逐条回查**的结构化结果，而不是一段"看起来像全文"的文本。四项判据对应题面：**提得全**（正文/题注/脚注/参考文献不漏，页眉页脚不混入）、**排得对**（双栏跨栏跨页顺序正确）、**拆得清**（章节层级、表格行列归属、公式符号保真）、**核得回**（每条指回页码与区块，读不出如实标注）。

## 何时使用

- 解析科研 PDF，抽取结构化正文/表格/公式/图表/参考文献，并让结论回到原文。
- 处理双栏论文、跨页续表、题注与正文分离、窄间距表格、扫描件无文字层等真实版式问题。

不适用：无原文材料、只要一句摘要、要求编造内容或评测成绩的场景。

## 运行契约

- Skill 安装在 `/skills/weekly-skill`，输入为 `/input/case.json` 与 `/input/task.md`。**以 case.json 的实际字段为准**，不从题目标签、文件名推断内容；PDF 案例给真实 PDF，没有预抽文字层。
- 中间件写 `/app/work`，最终交 `/app/output`。预算 64 次模型请求 / 900 秒 / 单次 16384 tokens——**先跑内核拿到骨架，再逐页复核**，不要从零手写解析器。
- 资源限制：≤50 个 UTF-8 文本文件、单文件 ≤500KB、总 ≤2MB、无符号链接；包里不得有预制 `result.json` 或正式案例答案。

## 第 1 步（先做，别省）

```bash
python3 /skills/weekly-skill/resources/pdf_parser.py --case /input/case.json --out /app/output
```

一次调用产出：

| 产物 | 内容 |
|---|---|
| `result.json` | `case_id` + `output_contract` 全部字段原样回填，另加 blocks / section_tree / tables / figures / formulas / reading_order / evidence_map / verification / uncertainties / sources / change_log |
| `parsed_text.md` | 按正确阅读顺序的正文与题注，逐块带 `[锚点]` |
| `structure_map.md` | 逐页区块坐标表（锚点/页/栏/类型/bbox/文本） |
| `evidence_map.md` | 锚点回查表 |
| `parse_log.txt` | 工具探测结果、页数、栏数、剔除数、每步动作 |
| ARM v1.1 | `arm_manifest.json`、`README.md`、`src/reproduce.py`、`execution/run.log`、`execution/results/`、`characterization.json`、`trace/trace.jsonl` |

内核能力（这些是它替你做的机械活，别再手工重做）：

- 抽取链按序探测 PyMuPDF → pdfplumber → 平台 `pdf-text-tool` → `pdftotext -layout` → pypdf，失败逐条记日志，不假装可用；全不可用才报 `unable`。
- **栏序**：按块左边缘 x0 聚类判栏（不用中心，通栏标题会造假栏缝），再用"跨栏缝块数 ≤ max(2,15%)"否决单栏误判；栏内按 y→x 排序；行距 ≤1.25 倍行高且非"句末+大写起头"的折行合并成段，**拼接处按标点/词界补空格**（避免 `1C,compared` 这类失真）。
- **页眉页脚**：跨页重复 running head（去数字后比对）+ 页码形态（`12`/`- 12 -`/`iv`/`12/24`/`第 12 页`）双规则剔除，命中块标 `header_footer` 并给 `edge_reason`。
- **章节树**：按编号深度建父子（`1` / `1.1` / `1.1.1`），无编号的 Abstract/References 作 level 1，正文块挂到最近的前置标题，输出嵌套 `children` 与 `content_anchors`。
- **表格**：宽空白切列，切不开的窄间距行按单空格回切并统一到该表列数；缺列用 `colspan` 补足；表头行误判为正文时回收为第 0 行；**跨页续表按"同列数 + 相邻页 + 中间无新题注"合并**成一张，`pages` 记跨度。
- **图表**：`Fig./Figure/图 N` 题注单列成 `figures`（题面把"图表位置"算进完整性），与 `tables` 的 `caption` 一起构成图表清单。
- **锚点回查**：把每条 `evidence_map.evidence` 的短引归一化后回到其 anchor 所在页做子串匹配，输出"命中/总数"，失败的条目自动进 `uncertainties`。

## 第 2 步：逐页复核（内核不替代判断）

打开真实 PDF，抽查内核最容易错的三处，发现错误直接改 `/app/output/result.json` 并写 `change_log`：

1. **题注归属**：表题在表上方、图题在图下方；跨栏图表的题注是否落到了隔壁栏。
2. **表格归属**：合并单元格的 `rowspan/colspan`、跨页续表是否被并成一张、表头是否被当成正文。
3. **锚点短引**：随机抽 5–10 条，核对短引在原文该页真实存在（`verification.anchor_spotcheck` 已给全量命中数，抽样是为了看内容对不对，不只看命中率）。

## 第 3 步：异常与如实披露

| 情况 | 处理 |
|---|---|
| 无文字层 / 扫描件 | OCR 回退，`source_type: ocr`，低置信片段与人工接管位置写进 `uncertainties` |
| 加密 / 损坏 PDF | 记 `status: unable` 或 `partial`，写明具体路径与报错，不猜内容 |
| 双栏串栏 / 页眉混入 | 用坐标重排并记栏边界与修正前后顺序；页眉移入 `header_footer` 并计数 |
| 图片型表格 / 公式符号失真 | 保留占位与锚点，列出 `uncertain_symbols`，不静默替换、不猜数值 |
| 工具缺失 / 超时 | 尽早落盘 `partial`，写清失败命令与已完成范围，不伪造日志 |

`status` 必须与内容一致：有未解决项就写 `partial` 并给出人工接管位置，不写 `success`。

## 第 4 步：交付前自检

```bash
python3 /skills/weekly-skill/resources/scripts/selfcheck.py \
  --result /app/output/result.json --contract /input/case.json --out /app/output
cat /app/output/self_audit.md
```

`ready=false` 时：fail 项逐个修（合同字段缺、`case_id` 不符、status 谎报、引用的文件不存在、计数分子>分母），warn 项逐条判断（补锚点或移入 `uncertainties`）。修完重跑至 `ready=true`。

最后核对 ARM v1.1 七个产物齐全，`arm_manifest.json` 的 `expected_outputs`/`execution.artifacts` 是相对 `/app/output` 的真实路径（逐条 `test -e` 为真，不写 `outputs/...`）。

## 字段与文档

字段字典、锚点格式见 `resources/field_dict.md`；ARM 产物清单见 `resources/arm_contract.md`；版式判据与回退流程见 `resources/parsing_playbook.md`；自检项与计数口径见 `resources/checklist.md`；结构示意见 `resources/output_example.json`（占位示例，非答案）；最小调用示例见 `examples/README.md`。
