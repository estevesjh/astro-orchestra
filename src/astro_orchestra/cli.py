"""Command-line interface for AstroOrchestra."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .banned import compile_ban_rules, scan_repo
from .classifier import classify_manuscript
from .graph_engine import (
    audit_paper_graph,
    compile_paper_graph,
    export_derived_artifacts,
    render_notation_table_markdown,
    subgraph_for_section,
)
from .schemas import BannedTermsSpec
from .store import load_all_specs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="astro-orchestra",
        description="AstroOrchestra Lite CLI — 4-layer paper graph engine & 757-paper classifier",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_comp = sub.add_parser("compile", help="Compile paper_spec/*.yaml into 4-layer paper_graph.db")
    p_comp.add_argument("--repo", required=True, help="Path to paper repository")
    p_comp.add_argument("--sync-global", action="store_true", help="Sync sync_to_global bans")
    p_comp.add_argument("--json", action="store_true", help="Emit JSON output")

    p_aud = sub.add_parser("audit", help="Run all 4 deterministic graph & banned-term audits")
    p_aud.add_argument("--repo", required=True)
    p_aud.add_argument("--json", action="store_true")

    p_slice = sub.add_parser("slice", help="Return k-hop SectionSubgraphPacket for one section")
    p_slice.add_argument("--repo", required=True)
    p_slice.add_argument("--section", required=True)
    p_slice.add_argument("--hops", type=int, default=2)
    p_slice.add_argument("--view", choices=["writing", "plotting", "code"], default="writing")

    p_ban = sub.add_parser("scan-banned", help="Scan repo against unified 4-source banned terms")
    p_ban.add_argument("--repo", required=True)
    p_ban.add_argument("--include-briefs", action="store_true")
    p_ban.add_argument("--json", action="store_true")

    p_exp = sub.add_parser("export-macros", help="Export draft/notation_macros.tex and .terminology.yaml")
    p_exp.add_argument("--repo", required=True)

    p_ntable = sub.add_parser("notation-table", help="Render 4-column Markdown Notation Table from paper_graph.db")
    p_ntable.add_argument("--repo", required=True)
    p_ntable.add_argument("--section", default=None)

    p_cls = sub.add_parser(
        "classify",
        help="Classify a manuscript (.tex/.md/.pdf) against the 757-paper empirical rubric",
    )
    p_cls.add_argument("--file", required=True, help="Path to manuscript (.tex, .md, or .pdf)")
    p_cls.add_argument("--repo", default=None, help="Optional paper repo for paper_spec/banned_terms.yaml")
    p_cls.add_argument("--ppl", type=float, default=None, help="Optional entity-masked median perplexity")
    p_cls.add_argument("--strict", action="store_true", help="Exit 1 when tier is FLAG")
    p_cls.add_argument("--json", action="store_true", help="Emit JSON output")

    args = parser.parse_args(argv)

    if args.cmd == "compile":
        res = compile_paper_graph(args.repo, sync_global=args.sync_global, export_artifacts=True)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            s = res["findings_summary"]
            print(
                f"Compiled {res['repo']} -> {res['db_path']} "
                f"({res['node_count']} nodes, {res['edge_count']} edges) | "
                f"Findings: FATAL={s['FATAL']} MAJOR={s['MAJOR']} MINOR={s['MINOR']}"
            )
            for f in res["findings"]:
                print(f"  [{f['severity']}] ({f['gate_name']}) {f['message']} @ {f['location']}")
        return 1 if res["findings_summary"]["FATAL"] > 0 else 0

    if args.cmd == "audit":
        res = audit_paper_graph(args.repo)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            s = res["findings_summary"]
            print(f"Audit {res['repo']}: FATAL={s['FATAL']} MAJOR={s['MAJOR']} MINOR={s['MINOR']}")
            for f in res["findings"]:
                print(f"  [{f['severity']}] ({f['gate_name']}) {f['message']} @ {f['location']}")
        return 1 if res["findings_summary"]["FATAL"] > 0 else 0

    if args.cmd == "slice":
        pkt = subgraph_for_section(args.repo, args.section, hops=args.hops, view=args.view)
        print(json.dumps(pkt, indent=2))
        return 0

    if args.cmd == "scan-banned":
        specs, _, _ = load_all_specs(args.repo)
        banned_spec: BannedTermsSpec = specs["banned_terms"]  # type: ignore[assignment]
        rules = compile_ban_rules(banned_spec)
        hits = [h.to_dict() for h in scan_repo(args.repo, rules, include_briefs=args.include_briefs)]
        if args.json:
            print(json.dumps({"hits": hits, "count": len(hits)}, indent=2))
        else:
            print(f"Banned-term scan ({len(rules)} compiled rules): {len(hits)} hit(s)")
            for h in hits:
                print(f"  [{h['severity']}] {h['file']}:{h['line']} '{h['matched']}' ({h['source']}) -> {h['replacement']}")
        return 0

    if args.cmd == "export-macros":
        specs, _, _ = load_all_specs(args.repo)
        out = export_derived_artifacts(
            args.repo,
            specs["notation"],  # type: ignore[arg-type]
            specs["banned_terms"],  # type: ignore[arg-type]
        )
        print(json.dumps(out, indent=2))
        return 0

    if args.cmd == "notation-table":
        print(render_notation_table_markdown(args.repo, section_id=args.section))
        return 0

    if args.cmd == "classify":
        res = classify_manuscript(
            args.file,
            repo=args.repo,
            entity_masked_median_ppl=args.ppl,
        )
        if args.json:
            print(json.dumps(res.to_dict(), indent=2))
        else:
            print(res.format_report())
        if args.strict and res.tier == "FLAG":
            return 1
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
