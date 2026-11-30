"""Unit tests for the 757-paper empirical manuscript classifier."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from astro_orchestra.classifier import classify_manuscript, classify_text  # noqa: E402
from astro_orchestra.cli import main as cli_main  # noqa: E402

MINIMAL_TEX = PLUGIN_ROOT / "examples" / "minimal_paper" / "draft" / "main.tex"
MINIMAL_REPO = PLUGIN_ROOT / "examples" / "minimal_paper"


class TestClassifier(unittest.TestCase):
    def test_minimal_paper_classifies_top_tier(self) -> None:
        res = classify_manuscript(MINIMAL_TEX, repo=MINIMAL_REPO)
        self.assertEqual(res.tier, "TOP_TIER")
        self.assertEqual(res.promotion_gate, "PASS")
        self.assertGreaterEqual(res.composite_score, 87.5)
        self.assertGreaterEqual(res.percentile, 75.0)

    def test_flag_tier_catches_runons_abstract_and_placeholders(self) -> None:
        sloppy_tex = r"""\documentclass{aastex701}
\begin{document}
\begin{abstract}
In this paper we present a comprehensive pipeline framework leveraging cosmological simulations \citep{2020ApJ...1..1A} where $x = a + b$ and $y = c + d$ and we compute the equation
\begin{equation}
E = m c^2
\end{equation}
and we discuss many extra implementation details here so that the word count goes well beyond the usual two hundred and fifty word limit imposed by astrophysical journals while stacking comma clauses together without stopping to breathe and mixing symbols $a$, $b$, $c$, $d$, $e$, $f$ in one unreadable sentence that keeps going and going and going until everyone stops reading and wonders what the main scientific claim was supposed to be in the first place.
\end{abstract}
\section{Introduction}
We delve into the synergy of leveraging legacy proxy pipelines where we compute $\alpha$, $\beta$, $\gamma$, $\delta$, $\epsilon$, $\zeta$, $\eta$, and $\theta$ across every single tomographic redshift bin while joining seven redundant subordinate clauses together into an enormous sixty-five word mega sentence that keeps adding weak qualifiers, parenthetical disclaimers, and repetitive methodological caveats long after the actual physical point has vanished \REF{add citation}.
This second enormous mega sentence also packs well over sixty words of meandering subordinate clauses about mock galaxy catalogs, radial aperture choices, photometric redshift uncertainties, systematic offsets, and numerical tolerances together with $\mu$, $\nu$, $\rho$, $\sigma$, $\tau$, $\phi$, $\chi$, and $\psi$ without ever pausing to state a clear physical claim \TODO{finish paragraph}.
\end{document}
"""
        res = classify_text(sloppy_tex, source="sloppy.tex", fmt="tex", repo=MINIMAL_REPO)
        self.assertEqual(res.tier, "FLAG")
        self.assertEqual(res.promotion_gate, "FLAG")
        self.assertLess(res.composite_score, 70.0)
        self.assertLess(res.percentile, 15.0)
        codes = {f.code for f in res.flags}
        self.assertIn("abstract_gate", codes)
        self.assertIn("unresolved_placeholders", codes)
        self.assertIn("mega_sentences", codes)

    def test_middle_tier_paper(self) -> None:
        long_sent = (
            "Although photometric cluster catalogs trace dark matter halos across wide sky areas, "
            "projection effects along the line of sight mix foreground and background galaxies into the observed richness aperture, "
            "which broadens the mass-observable scatter, perturbs stacked weak-lensing amplitudes across intermediate scales, "
            "and requires careful calibration against realistic mock catalogs before cosmological inference can proceed. "
        )
        short_sent = "We forward-model the shear profile across three richness bins and confirm agreement with N-body mocks. "
        middle_tex = (
            r"""\documentclass{aastex701}
\begin{document}
\begin{abstract}
We calibrate stacked weak-lensing mass profiles in wide-field galaxy cluster surveys \citep{2020ApJ...1..1A}. Line-of-sight projection inflates observed richness and biases naive mass scaling relations across the full richness range. Using forward-modeled mock catalogs, we separate correlated triaxial structure from the underlying halo density profile. Across all richness bins, our calibrated mass scale matches simulation truth within four percent.
\end{abstract}
\section{Introduction}
"""
            + (long_sent * 5 + short_sent * 5)
            + r"""
\section{Results}
"""
            + (long_sent * 5 + short_sent * 5)
            + r"""
\end{document}
"""
        )
        res = classify_text(middle_tex, source="middle.tex", fmt="tex")
        self.assertEqual(res.tier, "MIDDLE_TIER")
        self.assertGreaterEqual(res.percentile, 15.0)
        self.assertLess(res.percentile, 75.0)

    def test_macro_and_citealias_expansion(self) -> None:
        raw_tex = r"""\documentclass{aastex701}
\defcitealias{2021A&A...650A..81L}{L21}
\newcommand{\NEW}[1]{#1}
\begin{document}
\section{Introduction}
\NEW{Following \citetalias{2021A&A...650A..81L}, we model atmospheric residuals on a regular focal-plane grid.}
\NEW{The empirical kernel removes ninety percent of the variance without nonlinear fits.}
\end{document}
"""
        expanded_tex = r"""\documentclass{aastex701}
\begin{document}
\section{Introduction}
Following L21, we model atmospheric residuals on a regular focal-plane grid.
The empirical kernel removes ninety percent of the variance without nonlinear fits.
\end{document}
"""
        r1 = classify_text(raw_tex, fmt="tex")
        r2 = classify_text(expanded_tex, fmt="tex")
        self.assertEqual(r1.word_count, r2.word_count)
        self.assertEqual(r1.sentence_count, r2.sentence_count)
        self.assertEqual(r1.composite_score, r2.composite_score)

    def test_severe_perplexity_breaker(self) -> None:
        res = classify_manuscript(MINIMAL_TEX, repo=MINIMAL_REPO, entity_masked_median_ppl=115.0)
        self.assertEqual(res.tier, "FLAG")
        self.assertEqual(res.promotion_gate, "FLAG")
        self.assertLessEqual(res.composite_score, 64.0)
        self.assertIn("perplexity_severe_breaker", {f.code for f in res.flags})

    def test_cli_classify_json(self) -> None:
        buf = StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["classify", "--file", str(MINIMAL_TEX), "--repo", str(MINIMAL_REPO), "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["tier"], "TOP_TIER")
        self.assertEqual(payload["promotion_gate"], "PASS")
        self.assertIn("percentile", payload)


if __name__ == "__main__":
    unittest.main()
