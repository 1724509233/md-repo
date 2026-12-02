"""recall_stats tool: the recall-QUALITY read face (spec 2026-11-13 §1.5,
D1 revised 2026-11-14; output restructured by SUBJECT on 2026-12-02 —
contract-gap repair for vault issue sentinel-recall-telemetry-contract-gaps).

Single responsibility: exposure → failure → consumption. The output is
COMPUTED signals organized one section per SUBJECT (window aggregate /
failed queries / documents / sessions); the LLM only interprets, never
computes. Raw detail (the traffic table, all failed queries, all clicks)
stays on the ``/api/recall/stats`` endpoint (the UI deep-dive face).

Section contract (2026-12-02):
- ``== Window Nd ==`` — traffic / quality / coverage readings plus a
  defs line: denominators are part of the contract, the model must
  never guess them (consumed is doc-level, CTR@5 click-level).
- ``== Failed queries ==`` — top-N census by repeat count, present
  whenever the window has ANY failed query. Query text used to be
  gated behind the repeat-failure signal, stranding downstream
  evidence discipline when no signal fired; the census un-gates it.
  Evidence attributes (sources / terminal tier / newest ts) ride
  inline on each row — the detached Evidence appendix is retired.
- ``== Document signals ==`` / ``== Session signals ==`` — threshold-
  exceeded anomalies only, subject-homogeneous. Empty sections omit.

Answer quality (useful / grounded / cited-clicked) is the SEPARATE
``recall_feedback_stats`` tool (D23) — one output, one judgment.
"""
from __future__ import annotations

import time

from pydantic import BaseModel, Field

from .tool import Tool, ToolContext


class RecallStatsArgs(BaseModel):
    """Recall quality over a window: zero-hit / low-score / click signals,
    with the previous window as trend baseline."""
    days: int = Field(default=30, description="Lookback window in days (the previous window of the same length is the trend baseline)")
    half_life_days: float = Field(default=30.0, description="Time-decay half-life in days (demand-coverage weights)")


# Signal thresholds (spec §1.5: "Signals (threshold-exceeded only)").
# Boundary semantics (验收 1: 恰在阈值不出现): the signal appears only when
# the value EXCEEDS the threshold — exactly at the threshold it is silent.
REPEAT_FAILURE_THRESHOLD = 3      # same normalized query zero-hit > 3x
EXPOSED_NOT_CONSUMED_HITS = 10    # doc hits > 10 with zero clicks
DEMAND_HUMAN_W = 3.0              # demand-coverage: human_w >= 3 AND
DEMAND_ON_DEMAND_W = 1.0          # ... on_demand_w < 1 (G2 tier contrast)
LEAKAGE_CAP = 10                  # leaked paths listed per leakage signal
CENSUS_TOP_N = 5                  # failed-query census rows (top by repeats)
DOC_SIGNAL_CAP = 10               # paths listed per document signal line


class RecallStatsTool(Tool):
    name = "recall_stats"
    args_model = RecallStatsArgs

    @staticmethod
    def no_data() -> str:
        return ("No recall data in window. Telemetry started recently, or no "
                "searches have been made yet.")

    # ── rendering helpers ─────────────────────────────────────────────────

    @staticmethod
    def _pct(rate: float | None) -> str:
        return "—" if rate is None else f"{rate * 100:.0f}%"

    @staticmethod
    def _pt_delta(cur: float | None, prev: float | None) -> str:
        """Trend delta in percentage points (None on either side → no note)."""
        if cur is None or prev is None:
            return ""
        d = (cur - prev) * 100
        if abs(d) < 0.5:
            return " → flat"
        return f" {'↑' if d > 0 else '↓'}{abs(d):.0f}pt"

    # ── section: window aggregate ─────────────────────────────────────────

    def _window_section(self, args, cur: dict, prev: dict) -> list[str]:
        srcs = ", ".join(
            f"{s} {n['q']}" for s, n in sorted(cur["by_source"].items()))
        src_zero = "/".join(
            f"{s} {self._pct(n['f'] / n['q'] if n['q'] else None)}"
            for s, n in sorted(cur["by_source"].items()))
        zero_hit = f"zero-hit {self._pct(cur['zero_hit_rate'])}"
        if src_zero:
            zero_hit += f" ({src_zero}"
            if prev["zero_hit_rate"] is not None:
                zero_hit += (f"; prev {self._pct(prev['zero_hit_rate'])}"
                             f"{self._pt_delta(cur['zero_hit_rate'], prev['zero_hit_rate'])}")
            zero_hit += ")"
        elif prev["zero_hit_rate"] is not None:
            zero_hit += (f" (prev {self._pct(prev['zero_hit_rate'])}"
                         f"{self._pt_delta(cur['zero_hit_rate'], prev['zero_hit_rate'])})")
        low_score = f"low-score {self._pct(cur['low_score_rate'])}"
        delta = self._pt_delta(cur["low_score_rate"], prev["low_score_rate"])
        if delta:
            low_score += f" ({delta.strip()})"
        ctr5 = f"CTR@5 {cur['ctr5']:.2f}" if cur["ctr5"] is not None \
            else "CTR@5 —"
        if cur["ctr5"] is not None and prev["ctr5"] is not None:
            ctr5 += f" (prev {prev['ctr5']:.2f})"

        traffic = f"traffic:  queries {cur['n_queries']}"
        if srcs:
            traffic += f" — {srcs}"
        quality = f"quality:  {zero_hit} | {low_score} | {ctr5}"
        coverage = (f"coverage: exposed {cur['exposed']} docs, of which "
                    f"clicked {cur['consumed']} "
                    f"({self._pct(cur['consumed_rate'])})")
        defs = ("defs:     zero-hit=零命中查询/总查询 · "
                "CTR@5=落进top5的带名次点击/全部带名次点击 · "
                "consumed=被点击文档/曝光文档")
        return [f"== Window {args.days}d (vs prev {args.days}d) ==",
                traffic, quality, coverage, defs]

    # ── section: failed-query census (ungated by signals) ─────────────────

    @staticmethod
    def _census_section(m: dict) -> list[str]:
        """Top-N failed queries by repeat count. Repeat-failure threshold
        still gates the INTERPRETATION arrow (验收 1 boundary semantics
        preserved); the census rows themselves are ungated — query text is
        contract, not anomaly bonus."""
        rows = sorted(m["fail_by_query"].items(),
                      key=lambda kv: (-kv[1]["count"], kv[0]))[:CENSUS_TOP_N]
        if not rows:
            return []
        lines = ["", f"== Failed queries (top {CENSUS_TOP_N} by repeats) =="]
        for q, e in rows:
            srcs = "/".join(f"{s}×{n}" for s, n in
                            sorted(e["sources"].items(),
                                   key=lambda kv: (-kv[1], kv[0])))
            ev = e["evidence"][0] if e["evidence"] else None
            tier = (ev["recall"] or "?") if ev else "?"
            ts = (time.strftime("%m-%d %H:%M", time.localtime(ev["ts"]))
                  if ev else "?")
            line = f'{e["count"]}× "{q}"  {srcs}, 终档 {tier}, 最近 {ts}'
            if e["count"] > REPEAT_FAILURE_THRESHOLD:
                line += " → suspected content gap"
            lines.append(line)
        return lines

    # ── sections: document / session signals (threshold-exceeded only) ────

    @staticmethod
    def _doc_section(m: dict) -> list[str]:
        lines: list[str] = []
        nc = [(p, d["hits"]) for p, d in
              sorted(m["docs"].items(), key=lambda kv: -kv[1]["hits"])
              if d["hits"] > EXPOSED_NOT_CONSUMED_HITS
              and m["click_counts"].get(p, 0) == 0]
        if nc:
            shown = " · ".join(f"{p} {h} hits" for p, h in nc[:DOC_SIGNAL_CAP])
            more = f" … (+{len(nc) - DOC_SIGNAL_CAP} more)" if len(nc) > DOC_SIGNAL_CAP else ""
            lines.append(f"not-consumed (>{EXPOSED_NOT_CONSUMED_HITS} hits, "
                         f"0 clicks): {shown}{more}")
        tg = [(p, d) for p, d in
              sorted(m["docs"].items(), key=lambda kv: -kv[1]["human_w"])
              if d["human_w"] >= DEMAND_HUMAN_W
              and d["on_demand_w"] < DEMAND_ON_DEMAND_W]
        if tg:
            shown = " · ".join(f"{p} w {d['human_w']:.1f}/{d['on_demand_w']:.1f}"
                               for p, d in tg[:DOC_SIGNAL_CAP])
            more = f" … (+{len(tg) - DOC_SIGNAL_CAP} more)" if len(tg) > DOC_SIGNAL_CAP else ""
            lines.append(f"task-gap (human_w≥{DEMAND_HUMAN_W:.0f}, "
                         f"on_demand_w<{DEMAND_ON_DEMAND_W:.0f}): {shown}{more}")
        if not lines:
            return []
        return ["", "== Document signals =="] + lines

    @staticmethod
    def _session_section(m: dict) -> list[str]:
        if not m["leaked"]:
            return []
        n = len(m["leaked"])
        paths = sorted(m["leaked"], key=lambda p: (-m["leaked"][p], p))
        shown = ", ".join(paths[:LEAKAGE_CAP])
        more = f" (+{n - LEAKAGE_CAP} more)" if n > LEAKAGE_CAP else ""
        return ["", "== Session signals ==",
                f"leakage: {n} docs cited without recall — {shown}{more}"]

    # ── assembly ──────────────────────────────────────────────────────────

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...vault.db import recall as recall_db

        conn = ctx.db_conn
        if conn is None:
            return "Error: database not available"
        now = time.time()
        window = args.days * 86400
        cur = recall_db.window_metrics(conn, now - window, now,
                                       args.half_life_days)
        prev = recall_db.window_metrics(conn, now - 2 * window, now - window,
                                        args.half_life_days)
        if cur["n_queries"] == 0 and cur["n_log"] == 0 and not cur["docs"]:
            return self.no_data()
        ctx.last_meta = {"count": cur["exposed"]}

        lines = self._window_section(args, cur, prev)
        lines += self._census_section(cur)
        lines += self._doc_section(cur)
        lines += self._session_section(cur)
        return "\n".join(lines)
