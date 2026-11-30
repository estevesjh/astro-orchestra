"""Self-contained unit and integration tests for AstroOrchestra Lite."""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from astro_orchestra.banned import compile_ban_rules, scan_repo, test_regex  # noqa: E402
from astro_orchestra.graph_engine import (  # noqa: E402
    audit_paper_graph,
    compile_paper_graph,
    render_notation_table_markdown,
    subgraph_for_section,
    to_cytoscape_json,
)
from astro_orchestra.store import (  # noqa: E402
    EtagConflictError,
    SpecValidationError,
    UnknownSpecError,
    load_all_specs,
    load_spec,
    save_spec,
)

MINIMAL_EXAMPLE = ROOT / "examples" / "minimal_paper"


class TestAstroOrchestraLite(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="ao_lite_"))
        self.repo = self.tmp / "minimal_paper"
        shutil.copytree(MINIMAL_EXAMPLE, self.repo)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_store_round_trip_and_etag_conflict(self) -> None:
        model, _, etag = load_spec(self.repo, "storyline")
        d = model.model_dump()
        d["manuscript"]["short_title"] = "Updated Short Title"
        _, _, new_etag = save_spec(self.repo, "storyline", d, expected_etag=etag)
        self.assertNotEqual(etag, new_etag)

        with self.assertRaises(EtagConflictError):
            save_spec(self.repo, "storyline", d, expected_etag=etag)
        with self.assertRaises(UnknownSpecError):
            load_spec(self.repo, "../secret")
        with self.assertRaises(SpecValidationError):
            save_spec(self.repo, "claims", "claims: [not_a_dict]")

    def test_minimal_paper_compiles_with_zero_findings(self) -> None:
        res = compile_paper_graph(self.repo, export_artifacts=True)
        self.assertEqual(res["findings_summary"]["FATAL"], 0, res["findings"])
        self.assertEqual(res["findings_summary"]["MAJOR"], 0, res["findings"])
        self.assertEqual(res["findings_summary"]["MINOR"], 0, res["findings"])
        self.assertTrue((self.repo / "draft" / "notation_macros.tex").is_file())
        self.assertTrue((self.repo / ".terminology.yaml").is_file())

        cy = to_cytoscape_json(self.repo)
        self.assertGreater(len(cy["nodes"]), 5)
        self.assertGreater(len(cy["edges"]), 5)

    def test_broken_invariants_are_caught(self) -> None:
        _, raw_claims, etag_c = load_spec(self.repo, "claims")
        save_spec(
            self.repo,
            "claims",
            raw_claims.replace("tested_in: results", "tested_in: null"),
            expected_etag=etag_c,
        )

        specs, _, etags = load_all_specs(self.repo)
        figs = specs["figures"]
        figs.figures[0].layout = "2x2"
        save_spec(self.repo, "figures", figs, expected_etag=etags["figures"])

        nt = specs["notation"]
        s1 = nt.symbols[0].model_copy(
            update={
                "id": "SYM-CYC-A",
                "role": "derived",
                "latex": "\\alpha_a",
                "macro": "\\ala",
                "depends_on": ["SYM-CYC-B"],
            }
        )
        s2 = nt.symbols[0].model_copy(
            update={
                "id": "SYM-CYC-B",
                "concept_id": "radial.projected_radius_b",
                "role": "parameter",
                "latex": "\\beta_b",
                "macro": "\\beb",
                "depends_on": ["SYM-CYC-A"],
            }
        )
        nt.symbols.extend([s1, s2])
        save_spec(self.repo, "notation", nt, expected_etag=etags["notation"])

        (self.repo / "draft" / "main.tex").write_text(
            "We apply a legacy proxy in this section.\n",
            encoding="utf-8",
        )

        audit = audit_paper_graph(self.repo)
        gates = {f["gate_name"] for f in audit["findings"]}
        self.assertIn("assumption_conservation", gates)
        self.assertIn("figure_restraint", gates)
        self.assertIn("banned_term", gates)
        self.assertIn("circular_notation", gates)

    def test_subgraph_slice_banned_scan_and_notation_table(self) -> None:
        compile_paper_graph(self.repo, export_artifacts=False)
        pkt_theory = subgraph_for_section(self.repo, "theory", hops=2, view="writing")
        pkt_results = subgraph_for_section(self.repo, "results", hops=2, view="plotting")

        self.assertEqual(pkt_theory["owned_claims"], [])
        self.assertEqual(len(pkt_results["owned_claims"]), 1)
        self.assertEqual(len(pkt_results["owned_figures"]), 1)

        con = sqlite3.connect(str(self.repo / ".astro-orchestra" / "paper_graph.db"))
        defs = con.execute("SELECT src_id, dst_id FROM edges WHERE rel_type='DEFINES'").fetchall()
        con.close()
        self.assertIn(("EQ-eq:dsig", "SYM-DSIG"), defs)

        md_tbl = render_notation_table_markdown(self.repo, section_id="theory")
        self.assertIn("| Symbol | Description | Defining Equation / Units | Depends On |", md_tbl)
        self.assertIn("$\\Delta\\Sigma(R)$", md_tbl)

        specs, _, _ = load_all_specs(self.repo)
        rules = compile_ban_rules(specs["banned_terms"])  # type: ignore[arg-type]
        rx_res = test_regex(r"\blegacy proxy\b", "Use legacy proxy here.")
        self.assertTrue(rx_res["valid"])
        self.assertEqual(len(rx_res["matches"]), 1)

        (self.repo / "draft" / "main.tex").write_text("Avoid legacy proxy phrasing.\n", encoding="utf-8")
        hits = scan_repo(self.repo, rules)
        self.assertIn("legacy proxy", {h.term for h in hits})


if __name__ == "__main__":
    unittest.main()
