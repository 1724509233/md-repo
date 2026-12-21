"""recall_stats tool: the recall telemetry RAW read face (v3, spec
2026-12-03 — supersedes the 2026-12-02 computed-signal layout; the
framework inherited from 2026-11-13 §1.5 stands).

Design law (spec §3): 计算留任，判断出域 — the code aggregates (grouping,
counting, tier-ladder trajectories, sorting, set differences) and renders
RAW numbers by dimension; no rates, no thresholds, no interpretation
arrows, no decay weights. Judgment leaves the tool: the human — and the
sentinel, per pattern — reads the tables. Definitions travel beside the
numbers (defs lines, §3-6) and scale facts travel in every list header
(共 N，列 M / (+K more), §3-7) so the model cannot mistake a capped head
for the whole.

Blocks (spec §4):
- ``== Window Nd (vs prev Nd) ==`` — per-source query / zero-hit raw
  counts, current and previous equal-length window side by side (raw
  numbers only: no delta, no arrow, no rate).
- ``== Failed queries ==`` — zero-hit groups (ungated: one failure
  enters), per-group source spread, terminal-tier ladder trajectory over
  ALL executions of the same normalized query (success rows included,
  marked ``(中)``; consecutive equal runs collapsed), newest failure ts.
- ``== Exposure ledger ==`` — per-document FULL-HISTORY exposure counts
  (h/od/syn), raw click count, last non-synthetic exposure (never first,
  oldest mtime first among nevers). Doubles as the cold-candidate view
  (the standalone cold_candidates tool debate dies here).
- ``== Dir rollup ==`` — per top-level dir zero-in-window / never counts
  (``rollup=false`` drops the block).
- ``defs:`` — dimension abbreviations + measurement-basis notes.

An empty result set (the universe filtered to zero) renders an explicit
``(空结果…)`` marker under the block header instead of dropping the block
(2026-12-21 fix): evaluated-but-empty is a state the caller must see —
distinct from ``no_data()`` (no queries AND zero exposure in window) and
from a silently omitted block. The rollup marker only appears when
``rollup=true`` (the assembly gates the call); the ledger marker always.

The deep-dive face (raw rows, half-life weighting, the full ledgers)
stays on the ``/api/recall/stats`` endpoint — the human UI may wear
weighted glasses (spec §4.3); this LLM-facing surface wears none.
Answer quality is the separate ``recall_feedback_stats`` tool (D23).
"""
from __future__ import annotations

import time

from pydantic import BaseModel, Field

from .tool import Tool, ToolContext


class RecallStatsArgs(BaseModel):
    """召回遥测原始统计（v3 表形）：窗口按源计数 / 失败查询聚组（含档位轨迹）/
    全史曝光账 + 目录 rollup。全部为原始计数——比率与判断不在本面。"""

    days: int = Field(
        default=30, ge=1, le=3650,
        description="窗口天数：仅管辖 Window 与 Failed queries 两块（并排上一等长窗的原始数）；曝光账为全史口径")
    failed_limit: int = Field(
        default=10, ge=1, le=100,
        description="失败查询最多列出的组数（按零命中次数降序，并列按最近失败时间降序）")
    docs_limit: int = Field(
        default=20, ge=1, le=500,
        description="曝光账最多列出的文档行数（宇宙总数与 never 总数恒在段头）")
    rollup: bool = Field(
        default=True,
        description="false 关闭目录 rollup 块（默认开）")


class RecallStatsTool(Tool):
    name = "recall_stats"
    args_model = RecallStatsArgs

    # Channel display order: human-facing channels first (spec §4 example
    # order web/agent/mcp), unknown sources (bgagent aliases) after,
    # alphabetical. Display convention only — never a semantic ranking.
    _CHANNEL_ORDER = ("web", "agent", "mcp")

    @staticmethod
    def no_data() -> str:
        return ("No recall data in window. Telemetry started recently, or no "
                "searches have been made yet.")

    # ── rendering helpers ─────────────────────────────────────────────────

    @classmethod
    def _src_key(cls, source: str) -> tuple:
        try:
            return (cls._CHANNEL_ORDER.index(source), "")
        except ValueError:
            return (len(cls._CHANNEL_ORDER), source)

    @staticmethod
    def _src_label(source: str) -> str:
        return source or "(空)"

    @staticmethod
    def _fmt_ts(ts: float) -> str:
        return time.strftime("%m-%d %H:%M", time.localtime(ts))

    # ── block: window raw counts ──────────────────────────────────────────

    def _window_block(self, args, cur: dict, prev: dict) -> list[str]:
        """Per-source query / zero-hit raw counts, both windows side by
        side. Raw numbers only — no delta, no arrow, no rate (spec §4.1)."""
        srcs = sorted(set(cur) | set(prev), key=self._src_key)

        def seg(field: str, d: dict) -> str:
            if not srcs:
                return "(无)"
            return ", ".join(
                f"{self._src_label(s)} {d.get(s, {}).get(field, 0)}"
                for s in srcs)

        q_cur, q_prev = seg("q", cur), seg("q", prev)
        z_cur, z_prev = seg("f", cur), seg("f", prev)
        w = max(len(q_cur), len(z_cur))
        return [f"== Window {args.days}d (vs prev {args.days}d) ==",
                f"queries:  {q_cur:<{w}}  | prev: {q_prev}",
                f"zero-hit: {z_cur:<{w}}  | prev: {z_prev}"]

    # ── block: failed-query groups ────────────────────────────────────────

    def _failed_block(self, failed: dict) -> list[str]:
        """Zero-hit groups, ungated (one failure enters — no threshold).
        Scale fact in the header (共 N，列 top M). Trajectory = terminal
        tiers of ALL executions of the same normalized query (success rows
        included, marked (中)); the ``→`` here is a data separator, not an
        interpretation arrow (spec §8-1 exemption)."""
        groups = failed["groups"]
        if not groups:
            return []
        lines = ["", f"== Failed queries (共 {failed['total']} 个，"
                     f"列 top {len(groups)} by repeats) =="]
        for g in groups:
            srcs = ", ".join(
                f"{self._src_label(s)}×{n}"
                for s, n in sorted(g["sources"].items(),
                                   key=lambda kv: (-kv[1], kv[0])))
            traj = "→".join(self._traj_seg(t) for t in g["trajectory"]) or "?"
            lines.append(f'{g["fails"]}× "{g["query"]}"  {srcs}, 轨迹 {traj}, '
                         f'最近 {self._fmt_ts(g["last_fail_ts"])}')
        return lines

    @staticmethod
    def _traj_seg(seg: tuple) -> str:
        tier, count, hit = seg
        out = tier or "?"
        if count > 1:
            out += f"×{count}"
        if hit:
            out += "(中)"
        return out

    # ── block: exposure ledger ────────────────────────────────────────────

    def _ledger_block(self, ledger: dict) -> list[str]:
        """Per-doc full-history exposure rows (never pinned first, oldest
        mtime first among nevers — sorting, not judging). Header carries
        the full-history basis + never totals; truncation gets (+K more).
        Empty universe → explicit empty-state marker, never a silent drop
        (2026-12-21 fix): the caller must be able to tell evaluated-empty
        apart from no_data()/an omitted block."""
        rows = ledger["rows"]
        if not rows:
            return ["", "== Exposure ledger (全史口径) ==",
                    "(空结果：评估后 0 篇合格文档，非缺数据)"]
        lines = ["", (f"== Exposure ledger (全史口径; oldest non-synthetic "
                      f"exposure first; never 共 {ledger['never_total']} 篇，"
                      f"列 {len(rows)} 篇) ==")]
        segs = [f"h{r['h']} od{r['od']} syn{r['syn']}" for r in rows]
        w = max(len(s) for s in segs)
        for r, seg in zip(rows, segs):
            last = "never" if r["last_ts"] is None else self._fmt_ts(r["last_ts"])
            lines.append(f"{r['path']}  {seg:<{w}}  clicks {r['clicks']}  "
                         f"last {last}")
        more = ledger["universe_total"] - len(rows)
        if more > 0:
            lines.append(f"(+{more} more)")
        return lines

    # ── block: dir rollup ─────────────────────────────────────────────────

    def _rollup_block(self, args, ledger: dict) -> list[str]:
        """Per top-level dir raw counts: zero-non-synthetic-exposure docs
        in the window / never docs in full history (batch-analysis
        dimension, raw counts only). Empty universe → explicit empty-state
        marker (only reached when rollup=true — the assembly gates the
        call; rollup=false dropping the block is design, not a defect)."""
        dirs = ledger["dirs"]
        if not dirs:
            return ["", "== Dir rollup ==",
                    "(空结果：评估后 0 个目录，非缺数据)"]
        lines = ["", f"== Dir rollup (共 {len(dirs)} 个目录; {args.days}d 内"
                     f"零曝光 / 全史从未曝光) =="]
        for d in dirs:
            lines.append(f"{d['dir'] or '(根目录)'}: {d['zero_in_window']} / "
                         f"{d['never']}")
        return lines

    # ── block: defs ───────────────────────────────────────────────────────

    @staticmethod
    def _defs_block() -> list[str]:
        """口径注记随行（§3-6：模型运行时读不到 spec，定义印在数字旁）。"""
        return [
            "",
            "defs:     h=human(web检索) od=on_demand(agent任务检索) "
            "syn=synthetic(后台角色)",
            "          clicks 仅含 web 端；机器读与 Obsidian 阅读不记账",
            "          轨迹=同查询全部执行行的终档序列（含成功行，成功标\"(中)\"；"
            "连续同档折叠）",
            "          曝光账为全史口径（计数与 last 均不限窗），Window 头仅辖上两块",
        ]

    # ── assembly ──────────────────────────────────────────────────────────

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...vault.db import recall as recall_db

        conn = ctx.db_conn
        if conn is None:
            return "Error: database not available"
        now = time.time()
        window = args.days * 86400
        cur = recall_db.v3_window_counts(conn, now - window, now)
        prev = recall_db.v3_window_counts(conn, now - 2 * window, now - window)
        failed = recall_db.v3_failed_groups(conn, now - window, now,
                                            args.failed_limit)
        privacy_dirs = ctx.privacy.dirs if ctx.privacy is not None else ()
        ledger = recall_db.v3_exposure_ledger(conn, ctx.vault_dir,
                                              privacy_dirs, args.days,
                                              args.docs_limit)
        exposed = ledger["universe_total"] - ledger["never_total"]
        if not any(c["q"] for c in cur.values()) and exposed == 0:
            return self.no_data()
        ctx.last_meta = {"count": exposed}

        lines = self._window_block(args, cur, prev)
        lines += self._failed_block(failed)
        lines += self._ledger_block(ledger)
        if args.rollup:
            lines += self._rollup_block(args, ledger)
        lines += self._defs_block()
        return "\n".join(lines)
