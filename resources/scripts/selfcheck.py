#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付前自检器（纯标准库、离线可跑）。

在写完 result.json 之后运行一次，逐项核对四类最容易丢分的问题：

1. 合同覆盖   case.json 的 output_contract 每个字段是否都在 result.json 里、且不是空值
2. 锚点齐全   每条结构化条目是否带 anchor / locator / para_id 之类的位置字段
3. 状态诚实   status 是否与实际内容一致（有未解决项却写 success 会被判失真）
4. 交付落地   result.json 里提到的 /app/output 下文件是否真的存在

只报告，不改写任何文件；不联网、不依赖第三方库。

用法:
    python3 selfcheck.py --result /app/output/result.json \
        --contract /input/case.json --out /app/output

输出:
    <out>/self_audit.json   机器可读报告（ready / checks[] / summary）
    <out>/self_audit.md     人读清单（按 fail → warn → pass 排序）
退出码恒为 0：自检失败不应让整次运行失败，按报告补齐即可。
"""

import argparse
import json
import os
import re
from pathlib import Path

# 视为"位置字段"的键名（出现任一即算该条目可回查）
ANCHOR_KEYS = (
    "anchor", "anchors", "locator", "location", "source_anchor", "evidence_anchor",
    "quote_anchor", "para_id", "page", "page_no", "start_page", "line", "lines",
    "span_start", "bbox", "sec", "section", "path", "source",
)
VALID_STATUS = ("success", "partial", "unable", "refused", "failed")
OUTPUT_PREFIX = "/app/output"


def is_empty(v):
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, tuple, dict, set)):
        return len(v) == 0
    return False


def load_json(p):
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return json.load(f), None
    except FileNotFoundError:
        return None, "文件不存在: %s" % p
    except Exception as e:
        return None, "解析失败: %s (%s)" % (p, e)


def has_anchor(item):
    """条目是否带可回查的位置信息（值非空才算）。"""
    if not isinstance(item, dict):
        return False
    for k, v in item.items():
        if k.lower() in ANCHOR_KEYS and not is_empty(v):
            return True
    # 嵌套一层：evidence: {anchor: ...} / provenance: {page: ...}
    for v in item.values():
        if isinstance(v, dict):
            for k2, v2 in v.items():
                if k2.lower() in ANCHOR_KEYS and not is_empty(v2):
                    return True
    return False


def iter_anchor_groups(node, path=""):
    """递归找出"由条目组成、且条目应当带位置"的数组。"""
    if isinstance(node, dict):
        for k, v in node.items():
            yield from iter_anchor_groups(v, "%s/%s" % (path, k) if path else k)
    elif isinstance(node, list):
        dicts = [x for x in node if isinstance(x, dict)]
        # 至少 3 条、且多数条目含业务字段（不是纯标量数组）才当成锚点组
        if len(dicts) >= 3 and len(dicts) * 2 >= len(node):
            yield path, dicts
        else:
            for i, v in enumerate(node):
                yield from iter_anchor_groups(v, "%s[%d]" % (path, i))


def collect_output_paths(node, acc):
    if isinstance(node, str):
        if node.startswith(OUTPUT_PREFIX):
            acc.add(node.strip())
    elif isinstance(node, dict):
        for v in node.values():
            collect_output_paths(v, acc)
    elif isinstance(node, list):
        for v in node:
            collect_output_paths(v, acc)


def contract_keys(contract):
    if not isinstance(contract, dict):
        return []
    oc = contract.get("output_contract")
    if isinstance(oc, dict):
        return [k for k in oc.keys()]
    if isinstance(oc, list):
        out = []
        for x in oc:
            if isinstance(x, str):
                out.append(x)
            elif isinstance(x, dict):
                for k in ("name", "key", "field"):
                    if isinstance(x.get(k), str):
                        out.append(x[k])
                        break
        return out
    return []


def main():
    ap = argparse.ArgumentParser(description="交付前自检：合同覆盖、锚点、状态、文件落地")
    ap.add_argument("--result", default="%s/result.json" % OUTPUT_PREFIX)
    ap.add_argument("--contract", default="/input/case.json")
    ap.add_argument("--out", default=OUTPUT_PREFIX)
    args = ap.parse_args()

    checks = []

    def add(cid, level, title, detail, action=""):
        checks.append({"id": cid, "level": level, "title": title,
                       "detail": detail, "action": action})

    result, err = load_json(args.result)
    if result is None:
        add("C01", "fail", "result.json 不可读", err,
            "先确认已写出 %s，且是合法 JSON（不要带注释、不要带尾逗号）" % args.result)
        write_report(args.out, checks, False)
        return

    add("C01", "pass", "result.json 可解析", "已读取 %s" % args.result)

    contract, cerr = load_json(args.contract)
    if contract is None:
        add("C02", "warn", "合同文件不可读", "%s；跳过合同字段比对" % cerr,
            "若 /input/case.json 确实存在，检查路径；否则手工对照 task.md 的输出要求")
        contract = {}

    # C02 case_id
    cid_val = result.get("case_id")
    want = contract.get("case_id") if isinstance(contract, dict) else None
    if is_empty(cid_val):
        add("C02", "fail", "缺少 case_id", "result.case_id 为空",
            "把 /input/case.json 的 case_id 原样回填到 result.case_id")
    elif want and str(cid_val) != str(want):
        add("C02", "fail", "case_id 与输入不一致", "result=%r 合同=%r" % (cid_val, want),
            "按 /input/case.json 的 case_id 改正，禁止改写输入标识")
    else:
        add("C02", "pass", "case_id 正确", "case_id=%r" % (cid_val,))

    # C03 合同字段覆盖
    keys = contract_keys(contract)
    if not keys:
        add("C03", "warn", "未取到 output_contract", "合同里没有 output_contract 字段",
            "对照 task.md 的输出要求逐项自查，确保主结果/证据/状态三类都在")
    else:
        missing = [k for k in keys if k not in result]
        empty = [k for k in keys if k in result and is_empty(result[k])]
        if missing:
            add("C03", "fail", "合同字段缺失", "缺: %s" % ", ".join(missing),
                "这些字段是评分直接核对项，必须出现在 result.json 顶层")
        if empty:
            add("C03", "warn", "合同字段为空", "空: %s" % ", ".join(empty),
                "确无内容时写明确的空值说明（如 [] + 在 uncertainties 里说明原因），不要留 null")
        if not missing and not empty:
            add("C03", "pass", "合同字段齐全", "共 %d 个字段，均非空" % len(keys))

    # C04 status 合法性与诚实性
    st = str(result.get("status") or "").strip().lower()
    if st not in VALID_STATUS:
        add("C04", "fail", "status 取值不合规", "当前=%r，允许=%s" % (st, "/".join(VALID_STATUS)),
            "按实际完成度改为 success / partial / unable / refused")
    else:
        un = result.get("uncertainties")
        unresolved = isinstance(un, list) and len([x for x in un if not is_empty(x)]) > 0
        ver = result.get("verification")
        weak = []
        if isinstance(ver, dict):
            for k, v in ver.items():
                if isinstance(v, dict):
                    r = v.get("result")
                    if isinstance(r, str) and r.lower() in ("fail", "failed"):
                        weak.append(k)
                    elif isinstance(v.get("value"), (int, float)) and not isinstance(v.get("value"), bool):
                        if v["value"] < 1:
                            weak.append(k)
                    elif isinstance(v.get("count"), (int, float)) and v.get("total"):
                        try:
                            if float(v["count"]) < float(v["total"]):
                                weak.append(k)
                        except (TypeError, ValueError):
                            pass
                elif isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1:
                    weak.append(k)
        if st == "success" and (weak or unresolved):
            add("C04", "fail", "status 声称成功但有未解决项",
                "未达标核验项=%s；uncertainties=%d 条" % (",".join(weak) or "无", len(un or [])),
                "改为 status=partial 并在 uncertainties 里写清界限；谎报成功会直接判失真")
        elif st == "partial" and not unresolved and not weak:
            add("C04", "warn", "status=partial 但未列出不确定项",
                "既无失败核验项也无 uncertainties",
                "补写 uncertainties（材料缺口/需人工确认处），或改为 success")
        else:
            add("C04", "pass", "status 与实际内容一致", "status=%s，未达标项=%d" % (st, len(weak)))

    # C05 锚点覆盖率
    groups = []
    for path, items in iter_anchor_groups(result):
        if not path:
            continue
        ok = sum(1 for it in items if has_anchor(it))
        groups.append((path, ok, len(items)))
    thin = [g for g in groups if g[2] and g[1] / g[2] < 0.8]
    if not groups:
        add("C05", "warn", "未找到条目数组", "没有可用于锚点抽查的列表结构",
            "确认主结果是条目化结构（每条带 anchor/locator），否则可核验性无从体现")
    elif thin:
        add("C05", "warn", "锚点覆盖不足",
            "; ".join("%s %d/%d" % (p, o, n) for p, o, n in thin[:6]),
            "给缺位置字段的条目补 anchor（页码+段落/行号），或把查不到位置的条目移入 uncertainties")
    else:
        add("C05", "pass", "锚点覆盖充分",
            "共 %d 组，最低覆盖率 %.2f" % (len(groups), min(o / n for _, o, n in groups)))

    # C06 uncertainties 形态
    un = result.get("uncertainties")
    if un is None:
        add("C06", "warn", "缺少 uncertainties 字段", "交付要求含「不确定性」一项",
            "补一个数组，逐条写：是什么、为什么不确定、需要谁/什么材料来确认")
    elif not isinstance(un, list):
        add("C06", "warn", "uncertainties 不是数组", "类型=%s" % type(un).__name__,
            "改为数组，每条一个对象或一句话")
    else:
        add("C06", "pass", "uncertainties 形态正确", "%d 条" % len(un))

    # C07 交付文件落地
    paths = set()
    collect_output_paths(result, paths)
    absent = [p for p in sorted(paths) if not Path(p).exists()]
    if not paths:
        add("C07", "warn", "result 未引用任何交付文件", "没有以 %s 开头的路径" % OUTPUT_PREFIX,
            "把实际写出的 md/json/pdf 路径写进 result，评审要按路径回查产物")
    elif absent:
        add("C07", "fail", "引用的交付文件不存在", ", ".join(absent[:8]),
            "要么把文件真的写出来，要么从 result 里删掉这个路径（写了却找不到等于缺件）")
    else:
        add("C07", "pass", "交付文件均存在", "%d 个路径全部落实" % len(paths))

    # C08 计数口径自洽
    suspects = []
    ver_obj = result.get("verification")
    ver_items = ver_obj.items() if isinstance(ver_obj, dict) else []
    for k, v in ver_items:
        if isinstance(v, str) and re.fullmatch(r"\s*\d+\s*/\s*\d+\s*", v):
            a, b = [int(x) for x in v.replace(" ", "").split("/")]
            if b and a > b:
                suspects.append("%s=%s" % (k, v))
    if suspects:
        add("C08", "fail", "计数分子大于分母", ", ".join(suspects),
            "核对分母口径（如剔除页眉页脚后的正文字符数），分子不能超过分母")
    else:
        add("C08", "pass", "计数口径无明显矛盾", "未发现分子>分母")

    ready = not any(c["level"] == "fail" for c in checks)
    write_report(args.out, checks, ready)


def write_report(outdir, checks, ready):
    out = Path(outdir)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except Exception:
        out = Path(".")
    fails = [c for c in checks if c["level"] == "fail"]
    warns = [c for c in checks if c["level"] == "warn"]
    payload = {
        "ready": ready,
        "summary": {"fail": len(fails), "warn": len(warns),
                    "pass": len(checks) - len(fails) - len(warns)},
        "checks": checks,
        "note": "本报告只做交付前自检，不替代实际核验结论；fail 项必须修，warn 项要判断是否可接受。",
    }
    try:
        (out / "self_audit.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = ["# 交付前自检", ""]
        lines.append("**ready**: %s（fail %d / warn %d / pass %d）" %
                     ("是" if ready else "否", len(fails), len(warns),
                      len(checks) - len(fails) - len(warns)))
        lines.append("")
        for lv, name in (("fail", "必须修"), ("warn", "需判断"), ("pass", "已通过")):
            rows = [c for c in checks if c["level"] == lv]
            if not rows:
                continue
            lines.append("## %s（%d）" % (name, len(rows)))
            for c in rows:
                lines.append("- **%s %s**：%s" % (c["id"], c["title"], c["detail"]))
                if c["action"]:
                    lines.append("  - 处理：%s" % c["action"])
            lines.append("")
        (out / "self_audit.md").write_text("\n".join(lines), encoding="utf-8")
    except Exception as e:
        print(json.dumps({"ok": False, "error": "写报告失败: %s" % e}, ensure_ascii=False))
        return
    print(json.dumps({"ok": True, "ready": ready,
                      "fail": len(fails), "warn": len(warns),
                      "out": str(out)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
