"""757-paper empirical astrophysics manuscript classifier, percentile estimator, and promotion gate.

Evaluates LaTeX (`.tex`), Markdown (`.md`), or PDF (`.pdf`) manuscripts against the
757-paper empirical promotion rubric without requiring external LLM tokens.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

Tier = Literal["TOP_TIER", "MIDDLE_TIER", "FLAG"]
AxisBand = Literal["PASS", "POLISH", "REWRITE"]
PromotionGate = Literal["PASS", "POLISH", "FLAG"]

# 757-paper empirical calibration anchors: (composite_score, empirical_percentile)
_PERCENTILE_ANCHORS: tuple[tuple[float, float], ...] = (
    (0.0, 0.0),
    (45.0, 1.0),
    (58.0, 5.0),
    (70.0, 15.0),
    (78.5, 45.0),
    (83.0, 60.0),
    (87.5, 75.0),
    (92.5, 90.0),
    (97.0, 99.0),
    (100.0, 99.9),
)

_BUILTIN_BANNED_PROSE: tuple[str, ...] = (
    "leverage",
    "leveraging",
    "delve",
    "tapestry",
    "holistic",
    "synergy",
    "forensics",
    "ledger",
    "pedestal",
    "closure",
)

_KNOWN_COMMON_ACRONYMS: frozenset[str] = frozenset(
    {
        "AASTEX",
        "AGN",
        "BBN",
        "BCG",
        "CMB",
        "COSMOS",
        "DES",
        "DESI",
        "E2V",
        "ELT",
        "ESA",
        "EUCLID",
        "FITS",
        "FWHM",
        "GAIA",
        "GP",
        "HSC",
        "HST",
        "IMF",
        "ITL",
        "JWST",
        "LCDM",
        "LSST",
        "MCMC",
        "MNRAS",
        "NASA",
        "NSF",
        "NFW",
        "PDF",
        "PSF",
        "RGB",
        "RMS",
        "SED",
        "S/N",
        "SDSS",
        "SNR",
        "UV",
        "WCS",
    }
)

_SIMPLE_ABBREVS: tuple[str, ...] = (
    "Fig.",
    "Figs.",
    "Eq.",
    "Eqs.",
    "Sect.",
    "Sec.",
    "Tab.",
    "Ref.",
    "Refs.",
    "et al.",
    "e.g.",
    "i.e.",
    "vs.",
    "cf.",
    "approx.",
    "Dr.",
    "Prof.",
    "No.",
    "St.",
)

_CITE_CMD_RE = re.compile(
    r"\\(?:cite[tp]?|citealp|citealt|citeauthor|citeyear|citealias|citetalias|citepalias)\*?(?:\[[^\]]*\])*\{[^}]*\}"
)
_REF_CMD_RE = re.compile(r"\\(?:eq|fig|tab|sec|c|C)?ref\{[^}]*\}")
_INLINE_MATH_EQ_SIGN_RE = re.compile(
    r"[A-Za-z0-9\)\}]\s*(?:=|\\equiv|\\propto)\s*[A-Za-z0-9\\(\-\{\[]"
)
_ACRONYM_RE = re.compile(r"\b[A-Z]{3,6}\b")
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?(?![A-Za-z0-9_])", re.I)
_PASSIVE_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being)\s+(?:[a-z]+ed|shown|found|given|taken|made|built|seen|known|used|computed|measured|fitted|fit|derived|modeled|modelled|removed|solved|obtained|defined|observed|carried|performed)\b",
    re.I,
)
_SECTION_HDR_RE = re.compile(r"\\section\*?\{")
_MD_SECTION_HDR_RE = re.compile(r"^#{1,2}\s+(.+)$", re.M)


@dataclass(frozen=True)
class FlagItem:
    severity: Literal["HARD", "SOFT"]
    code: str
    message: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AbstractMetrics:
    present: bool
    score: float | None
    band: AxisBand | None
    passed: bool
    word_count: int
    sentence_count: int
    display_equation_count: int
    inline_equation_count: int
    inline_math_spans: int
    math_spans_per_100w: float
    symbol_soup_sentences: int
    citations_in_abstract: int
    violations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SectionMetrics:
    index: int
    title: str
    word_count: int
    sentence_count: int
    mean_words: float
    runon_frac_gt38: float
    symbol_soup_frac_ge4: float
    passed: bool
    failures: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ClassificationResult:
    source: str
    format: Literal["tex", "md", "pdf", "text"]
    tier: Tier
    composite_score: float
    percentile: float
    promotion_gate: PromotionGate
    prose_score: float
    abstract_score: float | None
    hygiene_score: float
    axis_bands: dict[str, AxisBand]
    word_count: int
    sentence_count: int
    mean_words: float
    runon_frac_gt38: float
    mega_sentence_count: int
    mega_sentence_frac: float
    symbol_soup_frac_ge4: float
    tex_prose_clutter: float
    wall_paragraph_frac: float
    passive_rate_pct: float
    display_eq_count: int
    eq_narration_median_words: float | None
    unique_math_tokens_per_1000w: float
    caption_count: int
    caption_mean_words: float | None
    acronym_definition_rate: float | None
    banned_hits: list[dict[str, str]]
    banned_per_10k_words: float
    unresolved_placeholders: list[str]
    entity_masked_median_ppl: float | None
    abstract: AbstractMetrics
    sections: list[SectionMetrics]
    failing_section_frac: float
    flags: list[FlagItem]
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "format": self.format,
            "tier": self.tier,
            "composite_score": self.composite_score,
            "percentile": self.percentile,
            "promotion_gate": self.promotion_gate,
            "subscores": {
                "prose_score": self.prose_score,
                "abstract_score": self.abstract_score,
                "hygiene_score": self.hygiene_score,
            },
            "axis_bands": self.axis_bands,
            "prose_craft": {
                "word_count": self.word_count,
                "sentence_count": self.sentence_count,
                "mean_words": self.mean_words,
                "runon_frac_gt38": self.runon_frac_gt38,
                "mega_sentence_count": self.mega_sentence_count,
                "mega_sentence_frac": self.mega_sentence_frac,
                "symbol_soup_frac_ge4": self.symbol_soup_frac_ge4,
                "tex_prose_clutter": self.tex_prose_clutter,
                "wall_paragraph_frac": self.wall_paragraph_frac,
                "passive_rate_pct": self.passive_rate_pct,
            },
            "scientific_metrics": {
                "display_eq_count": self.display_eq_count,
                "eq_narration_median_words": self.eq_narration_median_words,
                "unique_math_tokens_per_1000w": self.unique_math_tokens_per_1000w,
                "caption_count": self.caption_count,
                "caption_mean_words": self.caption_mean_words,
                "acronym_definition_rate": self.acronym_definition_rate,
                "banned_hits_count": len(self.banned_hits),
                "banned_hits": self.banned_hits,
                "banned_per_10k_words": self.banned_per_10k_words,
                "unresolved_placeholders": self.unresolved_placeholders,
                "entity_masked_median_ppl": self.entity_masked_median_ppl,
            },
            "abstract": self.abstract.to_dict(),
            "sections": [s.to_dict() for s in self.sections],
            "failing_section_frac": self.failing_section_frac,
            "flags": [f.to_dict() for f in self.flags],
            "notes": self.notes,
        }

    def format_report(self) -> str:
        abs_str = f"{self.abstract_score:.1f}" if self.abstract_score is not None else "n/a"
        eq_narr_str = (
            f"{self.eq_narration_median_words:.1f}w"
            if self.eq_narration_median_words is not None
            else "n/a"
        )
        cap_str = (
            f"{self.caption_mean_words:.1f}w ({self.caption_count})"
            if self.caption_mean_words is not None
            else "n/a"
        )
        acro_str = (
            f"{self.acronym_definition_rate * 100:.0f}%"
            if self.acronym_definition_rate is not None
            else "n/a"
        )
        lines = [
            f"Classification: {self.tier} | Composite={self.composite_score:.1f}/100 | "
            f"Percentile={self.percentile:.1f}th | Gate={self.promotion_gate}",
            f"Source: {self.source} ({self.format}, {self.word_count}w, {self.sentence_count} sentences)",
            f"Axes: Prose={self.prose_score:.1f} ({self.axis_bands['prose']}), "
            f"Abstract={abs_str} ({self.axis_bands.get('abstract', 'PASS')}), "
            f"Hygiene={self.hygiene_score:.1f} ({self.axis_bands['hygiene']})",
            f"Craft: mean_words={self.mean_words:.2f}w (cap 27.5), "
            f"runon>38w={self.runon_frac_gt38 * 100:.1f}% (cap 17.0%), "
            f"mega={self.mega_sentence_frac * 100:.1f}% ({self.mega_sentence_count}, cap 2.0%), "
            f"soup={self.symbol_soup_frac_ge4 * 100:.1f}% (cap 12.0%), "
            f"clutter={self.tex_prose_clutter:.2f}/sent",
            f"Science: eqs={self.display_eq_count}, eq_narr={eq_narr_str} (floor 60w), "
            f"math_tok/1k={self.unique_math_tokens_per_1000w:.2f} (cap 18.0), "
            f"cap_mean={cap_str} (cap 130w), acro_def={acro_str} (floor 65%), "
            f"banned/10k={self.banned_per_10k_words:.2f}",
        ]
        if self.entity_masked_median_ppl is not None:
            lines.append(f"Perplexity (entity-masked median): {self.entity_masked_median_ppl:.1f}")
        if self.abstract.present:
            lines.append(
                f"Abstract: {self.abstract.word_count}w, "
                f"eqs={self.abstract.display_equation_count}+{self.abstract.inline_equation_count}, "
                f"math/100w={self.abstract.math_spans_per_100w:.2f}, "
                f"cites={self.abstract.citations_in_abstract}, "
                f"soup={self.abstract.symbol_soup_sentences}/{self.abstract.sentence_count}"
            )
        if self.flags:
            lines.append(f"Flags ({len(self.flags)}):")
            for fl in self.flags:
                lines.append(f"  [{fl.severity}/{fl.code}] {fl.message}")
        return "\n".join(lines)


def _strip_tex_comments(text: str) -> str:
    """Remove TeX `%` comments outside escaped `\\%` sequences in linear time."""
    out_lines: list[str] = []
    for line in text.splitlines():
        i = 0
        n = len(line)
        cut = n
        while i < n:
            ch = line[i]
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "%":
                cut = i
                break
            i += 1
        out_lines.append(line[:cut])
    return "\n".join(out_lines)


def _read_balanced_braces(text: str, open_brace_idx: int) -> tuple[str, int]:
    """Read `{...}` starting at `open_brace_idx` in linear time. Returns (inner, end_idx_exclusive)."""
    if open_brace_idx >= len(text) or text[open_brace_idx] != "{":
        return "", open_brace_idx
    depth = 1
    j = open_brace_idx + 1
    n = len(text)
    while j < n and depth > 0:
        ch = text[j]
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        j += 1
    if depth != 0:
        return text[open_brace_idx + 1 :], n
    return text[open_brace_idx + 1 : j - 1], j


def _unwrap_macro_1arg(text: str, macro_name: str, *, drop: bool = False) -> str:
    """Replace `\\macro_name{arg}` with `arg` (or space if `drop=True`) in linear time."""
    needle = "\\" + macro_name + "{"
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        idx = text.find(needle, i)
        if idx == -1:
            out.append(text[i:])
            break
        out.append(text[i:idx])
        open_idx = idx + len(needle) - 1
        inner, next_idx = _read_balanced_braces(text, open_idx)
        out.append(" " if drop else inner)
        i = next_idx
    return "".join(out)


def _resolve_tex_inputs(
    text: str,
    base_dir: Path,
    *,
    _seen: set[Path] | None = None,
    _depth: int = 0,
) -> str:
    """Resolve `\\input{...}` and `\\include{...}` for local sibling `.tex` files."""
    if _depth > 5:
        return text
    seen = set() if _seen is None else _seen
    root_resolved = base_dir.resolve()
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        idx_inp = text.find("\\input{", i)
        idx_inc = text.find("\\include{", i)
        if idx_inp == -1 and idx_inc == -1:
            out.append(text[i:])
            break
        if idx_inp == -1 or (idx_inc != -1 and idx_inc < idx_inp):
            idx = idx_inc
            cmd_len = len("\\include")
        else:
            idx = idx_inp
            cmd_len = len("\\input")
        out.append(text[i:idx])
        target_name, next_idx = _read_balanced_braces(text, idx + cmd_len)
        rel = target_name.strip()
        if rel:
            cand = (base_dir / rel)
            if not cand.suffix:
                cand = cand.with_suffix(".tex")
            try:
                resolved = cand.resolve()
                inside_tree = resolved.is_relative_to(root_resolved)
            except Exception:
                inside_tree = False
            if inside_tree and resolved.is_file() and resolved not in seen:
                seen.add(resolved)
                child = resolved.read_text(encoding="utf-8", errors="replace")
                out.append(_resolve_tex_inputs(child, resolved.parent, _seen=seen, _depth=_depth + 1))
                i = next_idx
                continue
        out.append(text[idx:next_idx])
        i = next_idx
    return "".join(out)


def _expand_tex_macros(text: str) -> str:
    """Expand `\\defcitealias` and single-argument pass-through `\\newcommand{\\X}[1]{#1}` definitions."""
    # Find \defcitealias{key}{alias} using linear brace reading
    aliases: dict[str, str] = {}
    pos = 0
    while True:
        idx = text.find("\\defcitealias{", pos)
        if idx == -1:
            break
        key, after_k = _read_balanced_braces(text, idx + len("\\defcitealias"))
        if after_k < len(text) and text[after_k] == "{":
            alias, after_a = _read_balanced_braces(text, after_k)
            if key and alias:
                aliases[key] = alias
            pos = after_a
        else:
            pos = after_k

    # Find \newcommand{\NAME}[1]{#1} / \renewcommand{\NAME}[1]{#1}
    passthrough_macros: list[str] = []
    for m in re.finditer(r"\\(?:re)?newcommand\{\\([A-Za-z]+)\}\[1\]\{#1\}", text):
        passthrough_macros.append(m.group(1))

    expanded = text
    for key, alias in aliases.items():
        expanded = expanded.replace(f"\\citetalias{{{key}}}", alias)
        expanded = expanded.replace(f"\\citepalias{{{key}}}", f"({alias})")
    for macro_name in passthrough_macros:
        # Remove the definition line first so we don't match the definition itself
        expanded = re.sub(
            rf"\\(?:re)?newcommand\{{\\{re.escape(macro_name)}\}}\[1\]\{{#1\}}",
            "",
            expanded,
        )
        expanded = _unwrap_macro_1arg(expanded, macro_name)
    return expanded


def _extract_pdf_text(pdf_path: Path) -> str:
    """Extract text from a PDF using pypdfium2 or pdfplumber if installed."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        doc = pdfium.PdfDocument(str(pdf_path))
        chunks = [page.get_textpage().get_text_range() for page in doc]
        return "\n\n".join(chunks)
    except ImportError:
        pass

    try:
        import pdfplumber  # type: ignore[import-not-found]

        with pdfplumber.open(str(pdf_path)) as doc:
            chunks = [(page.extract_text() or "") for page in doc.pages]
        return "\n\n".join(chunks)
    except ImportError as exc:
        raise RuntimeError(
            "PDF classification requires optional 'pypdfium2' or 'pdfplumber'. "
            "Install with: pip install 'astro-orchestra[pdf]'"
        ) from exc


def _split_between_display_eqs(text: str) -> list[str]:
    """Split text on display equation environments in linear time."""
    envs = ("equation*", "equation", "align*", "align", "eqnarray*", "eqnarray", "gather*", "gather", "multline*", "multline")
    chunks: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        next_b = -1
        next_env = ""
        for env in envs:
            tok = f"\\begin{{{env}}}"
            pos = text.find(tok, i)
            if pos != -1 and (next_b == -1 or pos < next_b):
                next_b = pos
                next_env = env
        if next_b == -1:
            chunks.append(text[i:])
            break
        chunks.append(text[i:next_b])
        end_tok = f"\\end{{{next_env}}}"
        end_pos = text.find(end_tok, next_b)
        i = (end_pos + len(end_tok)) if end_pos != -1 else n
    return chunks


def _extract_tex_env(text: str, env_name: str) -> tuple[list[str], str]:
    """Extract all `\\begin{env_name}...\\end{env_name}` blocks and return (blocks, text_without_blocks)."""
    begin_tok = f"\\begin{{{env_name}}}"
    end_tok = f"\\end{{{env_name}}}"
    blocks: list[str] = []
    out: list[str] = []
    i = 0
    while True:
        b = text.find(begin_tok, i)
        if b == -1:
            out.append(text[i:])
            break
        out.append(text[i:b])
        e = text.find(end_tok, b + len(begin_tok))
        if e == -1:
            blocks.append(text[b + len(begin_tok) :])
            i = len(text)
            break
        blocks.append(text[b + len(begin_tok) : e])
        i = e + len(end_tok)
    return blocks, "".join(out)


def _extract_display_equations(text: str) -> tuple[list[str], str]:
    """Extract display equation environments (`equation`, `align`, `\\[...\\]`, `$$...$$`)."""
    eq_envs = ("equation*", "equation", "align*", "align", "eqnarray*", "eqnarray", "gather*", "gather", "multline*", "multline")
    equations: list[str] = []
    cur = text
    for env in eq_envs:
        blocks, cur = _extract_tex_env(cur, env)
        for blk in blocks:
            equations.append(blk)
            cur = cur  # already stripped
    # Replace remaining \[ ... \] in linear scan
    out: list[str] = []
    i = 0
    while i < len(cur):
        b = cur.find("\\[", i)
        if b == -1:
            out.append(cur[i:])
            break
        out.append(cur[i:b])
        e = cur.find("\\]", b + 2)
        if e == -1:
            out.append(cur[b:])
            break
        equations.append(cur[b + 2 : e])
        i = e + 2
    cur2 = "".join(out)

    # Replace $$ ... $$ in linear scan
    out2: list[str] = []
    i = 0
    while i < len(cur2):
        b = cur2.find("$$", i)
        if b == -1:
            out2.append(cur2[i:])
            break
        out2.append(cur2[i:b])
        e = cur2.find("$$", b + 2)
        if e == -1:
            out2.append(cur2[b:])
            break
        equations.append(cur2[b + 2 : e])
        i = e + 2
    return equations, "".join(out2)


def _extract_figures_and_captions(text: str) -> tuple[list[str], str]:
    """Extract figure/table captions and strip float environments from body prose."""
    captions: list[str] = []
    cur = text
    float_blocks: list[str] = []
    for env in ("figure*", "figure", "table*", "table", "deluxetable*", "deluxetable"):
        blks, cur = _extract_tex_env(cur, env)
        float_blocks.extend(blks)

    for blk in float_blocks:
        pos = 0
        while True:
            idx = blk.find("\\caption{", pos)
            if idx == -1:
                break
            cap, nxt = _read_balanced_braces(blk, idx + len("\\caption"))
            if cap.strip():
                captions.append(cap.strip())
            pos = nxt
    return captions, cur


def _split_inline_math_spans(text: str) -> tuple[str, list[str]]:
    """Replace inline `$...$` spans with `__MATH__` placeholders in linear time."""
    spans: list[str] = []
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            if text[i + 1] == "$":
                out.append("\\$")
                i += 2
                continue
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == "$":
            j = i + 1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == "$":
                    break
                j += 1
            if j < n and text[j] == "$":
                spans.append(text[i + 1 : j])
                out.append(" __MATH__ ")
                i = j + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out), spans


def _clean_tex_prose(raw: str) -> tuple[str, list[str], int]:
    """Return (clean_prose_with_MATH_tokens, inline_math_spans, citation_count)."""
    cite_count = len(_CITE_CMD_RE.findall(raw))
    masked, spans = _split_inline_math_spans(raw)
    txt = _CITE_CMD_RE.sub(" Ref ", masked)
    txt = _REF_CMD_RE.sub(" 1 ", txt)
    # Remove footnotes, labels, and sectioning headings so they don't fuse into neighboring sentences
    for drop_cmd in ("footnote", "label", "section", "section*", "subsection", "subsection*", "subsubsection", "subsubsection*", "paragraph"):
        txt = _unwrap_macro_1arg(txt, drop_cmd, drop=True)
    for fmt in ("textbf", "textit", "emph", "texttt", "textrm", "mathrm", "text", "url", "NEW"):
        txt = _unwrap_macro_1arg(txt, fmt)
    # Remove remaining simple TeX commands like \, \~ \vspace{...}
    txt = re.sub(r"\\(?:vspace|hspace|vskip|bibliographystyle|bibliography|facility|software)\*?(?:\{[^}]*\})?", " ", txt)
    txt = txt.replace("\\,", " ").replace("~", " ").replace("---", " — ").replace("--", "–")
    txt = re.sub(r"\\['`^\"~=.][A-Za-z]", lambda m: m.group(0)[-1], txt)
    txt = re.sub(r"\\[A-Za-z]+\*?", " ", txt)
    txt = txt.replace("{", " ").replace("}", " ")
    return txt, spans, cite_count


def _split_sentences(clean_text: str) -> list[str]:
    """Split normalized prose into sentences while protecting standard astro abbreviations."""
    protected = clean_text
    for abbr in _SIMPLE_ABBREVS:
        protected = protected.replace(abbr, abbr.replace(".", "__DOT__"))
    # Protect decimal numbers like 3.14 or 0.25
    protected = re.sub(r"(\d)\.(\d)", r"\1__DOT__\2", protected)
    raw_sents = re.split(r"(?:\n\s*\n|(?<=[.!?])\s+(?=[A-Z0-9_(\"'`]))", protected.strip())
    sents: list[str] = []
    for s in raw_sents:
        restored = s.replace("__DOT__", ".").strip()
        words = _WORD_RE.findall(restored)
        if len(words) >= 3:
            sents.append(restored)
    return sents


def _extract_math_tokens(spans: list[str], display_eqs: list[str]) -> set[str]:
    """Collect unique math variable / command tokens across inline and display equations."""
    tokens: set[str] = set()
    skip = {"mathrm", "mathbf", "mathcal", "boldsymbol", "left", "right", "frac", "cdot", "sim", "approx", "equiv", "leq", "geq", "times", "mathrm"}
    for expr in list(spans) + list(display_eqs):
        for cmd in re.findall(r"\\([A-Za-z]+)", expr):
            if cmd not in skip:
                tokens.add("\\" + cmd)
        cleaned = re.sub(r"\\[A-Za-z]+", " ", expr)
        for sym in re.findall(r"\b[A-Za-z](?:_[A-Za-z0-9]+)?\b", cleaned):
            tokens.add(sym)
    return tokens


def _count_prose_words(text: str) -> int:
    return len(_WORD_RE.findall(text))


def _evaluate_acronym_rate(clean_full_text: str) -> float | None:
    """Estimate fraction of uppercase acronyms defined (`Full Name (ACR)` or known)."""
    acronyms = [a for a in _ACRONYM_RE.findall(clean_full_text) if a not in {"II", "III", "IV", "DP2", "MAS", "GB", "RSS"}]
    unique = sorted(set(acronyms))
    if not unique:
        return None
    defined = 0
    for acr in unique:
        if acr in _KNOWN_COMMON_ACRONYMS:
            defined += 1
            continue
        if re.search(rf"\({re.escape(acr)}(?:[;,]\s*[^)]*)?\)", clean_full_text):
            defined += 1
    return defined / len(unique)


def _split_tex_sections(body_text: str) -> list[tuple[str, str]]:
    """Split TeX body into [(section_title, section_text)] in linear time."""
    matches = list(_SECTION_HDR_RE.finditer(body_text))
    if not matches:
        return [("Manuscript", body_text)]
    sections: list[tuple[str, str]] = []
    spans: list[tuple[str, int, int]] = []
    for m in matches:
        title, after = _read_balanced_braces(body_text, m.end() - 1)
        spans.append((title.strip() or "Untitled", after, m.start()))
    for idx, (title, content_start, _) in enumerate(spans):
        end = spans[idx + 1][2] if idx + 1 < len(spans) else len(body_text)
        sections.append((title, body_text[content_start:end]))
    return sections


def _split_md_sections(md_text: str) -> list[tuple[str, str]]:
    matches = list(_MD_SECTION_HDR_RE.finditer(md_text))
    if not matches:
        return [("Manuscript", md_text)]
    sections: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        title = m.group(1).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(md_text)
        sections.append((title, md_text[start:end]))
    return sections


def _load_banned_terms(repo: str | Path | None) -> list[tuple[str, str, bool]]:
    """Return list of (term, severity, case_sensitive) from builtins + optional paper_spec."""
    terms: dict[str, tuple[str, str, bool]] = {
        w: (w, "MINOR", False) for w in _BUILTIN_BANNED_PROSE
    }
    if repo is not None:
        spec_path = Path(repo).expanduser().resolve() / "paper_spec" / "banned_terms.yaml"
        if spec_path.is_file():
            data = yaml.safe_load(spec_path.read_text(encoding="utf-8")) or {}
            for entry in data.get("entries", []):
                if isinstance(entry, dict) and entry.get("term"):
                    t = str(entry["term"])
                    sev = str(entry.get("severity", "MAJOR"))
                    cs = bool(entry.get("case_sensitive", False))
                    terms[t] = (t, sev, cs)
    return list(terms.values())


def _scan_banned(clean_text: str, banned_list: list[tuple[str, str, bool]]) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    for term, severity, case_sensitive in banned_list:
        flags = 0 if case_sensitive else re.I
        if re.match(r"^[A-Za-z0-9_ -]+$", term):
            pat = re.compile(rf"\b{re.escape(term)}\b", flags)
        else:
            pat = re.compile(re.escape(term), flags)
        for m in pat.finditer(clean_text):
            hits.append({"term": term, "matched": m.group(0), "severity": severity})
    return hits


def _band_for_score(score: float) -> AxisBand:
    if score >= 80.0:
        return "PASS"
    if score >= 65.0:
        return "POLISH"
    return "REWRITE"


def _score_to_percentile(score: float) -> float:
    """Monotone piecewise-linear mapping from composite score (0-100) to 757-paper percentile."""
    clamped = max(0.0, min(100.0, score))
    for i in range(len(_PERCENTILE_ANCHORS) - 1):
        s0, p0 = _PERCENTILE_ANCHORS[i]
        s1, p1 = _PERCENTILE_ANCHORS[i + 1]
        if s0 <= clamped <= s1:
            t = (clamped - s0) / max(1e-9, (s1 - s0))
            return round(p0 + t * (p1 - p0), 1)
    return 99.9


def _compute_sentence_metrics(clean_text: str) -> tuple[list[str], float, float, int, float, float, float]:
    """Return (sentences, mean_words, runon_gt38, mega_cnt, soup_ge4, clutter, passive_pct)."""
    sents = _split_sentences(clean_text)
    if not sents:
        return [], 0.0, 0.0, 0, 0.0, 0.0, 0.0
    word_counts: list[int] = []
    math_counts: list[int] = []
    clutter_vals: list[float] = []
    passive_hits = 0
    mega_cnt = 0
    for s in sents:
        m_cnt = s.count("__MATH__")
        s_nomath = s.replace("__MATH__", " x ")
        wc = _count_prose_words(s_nomath)
        num_cnt = len(_NUMBER_RE.findall(s_nomath))
        word_counts.append(wc)
        math_counts.append(m_cnt)
        clutter_vals.append(float(m_cnt + num_cnt))
        if wc > 55 or m_cnt >= 8:
            mega_cnt += 1
        if _PASSIVE_RE.search(s_nomath):
            passive_hits += 1
    n = len(sents)
    mean_w = statistics.mean(word_counts)
    runon = sum(1 for w in word_counts if w > 38) / n
    soup = sum(1 for mc in math_counts if mc >= 4) / n
    clutter = statistics.mean(clutter_vals)
    passive_pct = 100.0 * passive_hits / n
    return sents, mean_w, runon, mega_cnt, soup, clutter, passive_pct


def classify_text(
    text: str,
    *,
    source: str = "<memory>",
    fmt: Literal["tex", "md", "pdf", "text"] = "tex",
    repo: str | Path | None = None,
    entity_masked_median_ppl: float | None = None,
    base_dir: Path | None = None,
) -> ClassificationResult:
    """Score and classify manuscript text against the 757-paper promotion rubric."""
    notes: list[str] = []
    if fmt == "pdf":
        notes.append(
            "PDF input omits raw LaTeX delimiters; inline math-span and caption metrics are approximated from extracted text."
        )

    working = text
    if fmt == "tex":
        if base_dir is not None:
            working = _resolve_tex_inputs(working, base_dir)
        working = _strip_tex_comments(working)
        working = _expand_tex_macros(working)
        # Drop preamble before \begin{document} if present
        doc_start = working.find("\\begin{document}")
        if doc_start != -1:
            working = working[doc_start + len("\\begin{document}") :]
        doc_end = working.find("\\end{document}")
        if doc_end != -1:
            working = working[:doc_end]

    # Check unresolved draft placeholders on non-comment manuscript
    placeholders = re.findall(r"\\(?:TODO|REF)\{[^}]*\}", working)

    # Extract abstract (if TeX or Markdown heading)
    abs_raw = ""
    if fmt == "tex":
        abs_blocks, working_no_abs = _extract_tex_env(working, "abstract")
        if abs_blocks:
            abs_raw = "\n".join(abs_blocks)
        # Drop backmatter from body prose scoring
        _, working_body = _extract_tex_env(working_no_abs, "acknowledgments")
        _, working_body = _extract_tex_env(working_body, "acknowledgements")
        _, working_body = _extract_tex_env(working_body, "thebibliography")
    else:
        working_body = working
        abs_match = re.search(r"(?:^|\n)#{1,2}\s+abstract\s*\n(.*?)(?=\n#{1,2}\s+|\Z)", working, re.I | re.S)
        if abs_match:
            abs_raw = abs_match.group(1)

    # Evaluate abstract metrics
    if abs_raw.strip():
        abs_disp_eqs, abs_nodisp = _extract_display_equations(abs_raw)
        abs_clean, abs_spans, abs_cites = _clean_tex_prose(abs_nodisp)
        abs_sents = _split_sentences(abs_clean)
        abs_words = _count_prose_words(abs_clean.replace("__MATH__", " x "))
        abs_inline_eqs = sum(1 for sp in abs_spans if _INLINE_MATH_EQ_SIGN_RE.search(sp))
        abs_math_per_100w = (100.0 * len(abs_spans) / abs_words) if abs_words > 0 else 0.0
        abs_soup_sents = sum(1 for s in abs_sents if s.count("__MATH__") >= 4)

        abs_violations: list[str] = []
        abs_penalty = 0.0
        if abs_words > 250:
            abs_violations.append(f"abstract_words={abs_words} (ApJ cap 250w, library p90=307w)")
            abs_penalty += min(16.0, 4.0 + 0.12 * (abs_words - 250))
        if len(abs_disp_eqs) > 0:
            abs_violations.append(f"display_equations_in_abstract={len(abs_disp_eqs)} (cap 0)")
            abs_penalty += 20.0 * len(abs_disp_eqs)
        if abs_inline_eqs > 1:
            abs_violations.append(f"inline_equations_in_abstract={abs_inline_eqs} (cap 1)")
            abs_penalty += 10.0 * (abs_inline_eqs - 1)
        if abs_math_per_100w > 6.0:
            abs_violations.append(f"math_spans_per_100w={abs_math_per_100w:.2f} > 6.0")
            abs_penalty += min(18.0, 3.0 * (abs_math_per_100w - 6.0))
        if abs_soup_sents > 1 or (abs_sents and (abs_soup_sents / len(abs_sents)) > 0.25):
            abs_violations.append(f"symbol_soup_sentences={abs_soup_sents}/{max(1, len(abs_sents))}")
            abs_penalty += 10.0
        if abs_cites > 0:
            abs_violations.append(f"citations_in_abstract={abs_cites} (cap 0)")
            abs_penalty += min(15.0, 6.0 * abs_cites)

        abs_score = max(0.0, min(100.0, 100.0 - abs_penalty))
        abs_band = _band_for_score(abs_score)
        abs_passed = (
            abs_score >= 80.0
            and len(abs_disp_eqs) == 0
            and abs_inline_eqs <= 1
            and abs_math_per_100w <= 6.0
            and abs_cites == 0
        )
        abstract_metrics = AbstractMetrics(
            present=True,
            score=round(abs_score, 1),
            band=abs_band,
            passed=abs_passed,
            word_count=abs_words,
            sentence_count=len(abs_sents),
            display_equation_count=len(abs_disp_eqs),
            inline_equation_count=abs_inline_eqs,
            inline_math_spans=len(abs_spans),
            math_spans_per_100w=round(abs_math_per_100w, 2),
            symbol_soup_sentences=abs_soup_sents,
            citations_in_abstract=abs_cites,
            violations=abs_violations,
        )
    else:
        abstract_metrics = AbstractMetrics(
            present=False,
            score=None,
            band=None,
            passed=True,
            word_count=0,
            sentence_count=0,
            display_equation_count=0,
            inline_equation_count=0,
            inline_math_spans=0,
            math_spans_per_100w=0.0,
            symbol_soup_sentences=0,
            citations_in_abstract=0,
            violations=[],
        )

    # Extract captions & display equations from body
    captions_raw, body_no_floats = _extract_figures_and_captions(working_body) if fmt == "tex" else ([], working_body)
    display_eqs, body_prose_raw = _extract_display_equations(body_no_floats)

    # Equation narration gaps (words between consecutive display equations)
    eq_narr_median: float | None = None
    if len(display_eqs) >= 2:
        eq_gaps = _split_between_display_eqs(body_no_floats)
        gap_words = [
            _count_prose_words(_clean_tex_prose(g)[0].replace("__MATH__", " x "))
            for g in eq_gaps[1:-1]
            if g.strip()
        ]
        if gap_words:
            eq_narr_median = round(statistics.median(gap_words), 1)

    # Caption length mean
    cap_words_list = [
        _count_prose_words(_clean_tex_prose(c)[0].replace("__MATH__", " x "))
        for c in captions_raw
    ]
    cap_mean = round(statistics.mean(cap_words_list), 1) if cap_words_list else None

    # Body prose metrics
    body_clean, body_inline_spans, _ = _clean_tex_prose(body_prose_raw)
    body_nomath = body_clean.replace("__MATH__", " x ")
    total_words = _count_prose_words(body_nomath)
    sents, mean_w, runon_gt38, mega_cnt, soup_ge4, tex_clutter, passive_pct = _compute_sentence_metrics(body_clean)
    n_sents = len(sents)
    mega_frac = (mega_cnt / n_sents) if n_sents > 0 else 0.0

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body_nomath) if _count_prose_words(p) >= 20]
    wall_frac = (
        sum(1 for p in paragraphs if _count_prose_words(p) > 180) / len(paragraphs)
        if paragraphs
        else 0.0
    )

    unique_math_tok = _extract_math_tokens(body_inline_spans, display_eqs)
    math_tok_per_1k = (1000.0 * len(unique_math_tok) / total_words) if total_words > 0 else 0.0
    # Guard density ceiling against small-sample denominator blowup on short <500w snippets
    math_tok_eval_per_1k = (1000.0 * len(unique_math_tok) / max(total_words, 500)) if total_words > 0 else 0.0
    acro_rate = _evaluate_acronym_rate(body_nomath)

    banned_rules = _load_banned_terms(repo)
    abs_scan_text = abs_clean.replace("__MATH__", " x ") if abs_raw.strip() else ""
    banned_hits = _scan_banned(body_nomath + " " + abs_scan_text, banned_rules)
    banned_per_10k = (10000.0 * len(banned_hits) / total_words) if total_words > 0 else 0.0

    # Per-section metrics
    raw_sections = _split_tex_sections(working_body) if fmt == "tex" else _split_md_sections(working_body)
    sec_metrics: list[SectionMetrics] = []
    failing_secs = 0
    for idx, (sec_title, sec_raw) in enumerate(raw_sections, start=1):
        _, sec_no_floats = _extract_figures_and_captions(sec_raw) if fmt == "tex" else ([], sec_raw)
        _, sec_prose_raw = _extract_display_equations(sec_no_floats)
        sec_clean, _, _ = _clean_tex_prose(sec_prose_raw)
        sec_sents, s_mean, s_runon, s_mega, s_soup, _, _ = _compute_sentence_metrics(sec_clean)
        sec_words = _count_prose_words(sec_clean.replace("__MATH__", " x "))
        is_conclusion = "conclu" in sec_title.lower()
        mean_cap = 30.0 if is_conclusion else 27.5
        failures: list[str] = []
        if sec_sents:
            if s_mean > mean_cap:
                failures.append(f"mean_words={s_mean:.1f} > {mean_cap}")
            if s_runon > 0.17:
                failures.append(f"runon_gt38={s_runon * 100:.1f}% > 17%")
            if s_soup > 0.12:
                failures.append(f"symbol_soup={s_soup * 100:.1f}% > 12%")
            if s_mega / len(sec_sents) > 0.08:
                failures.append(f"mega_sentences={s_mega}")
        passed_sec = len(failures) == 0
        if not passed_sec:
            failing_secs += 1
        sec_metrics.append(
            SectionMetrics(
                index=idx,
                title=sec_title,
                word_count=sec_words,
                sentence_count=len(sec_sents),
                mean_words=round(s_mean, 2),
                runon_frac_gt38=round(s_runon, 4),
                symbol_soup_frac_ge4=round(s_soup, 4),
                passed=passed_sec,
                failures=failures,
            )
        )
    failing_sec_frac = (failing_secs / len(sec_metrics)) if sec_metrics else 0.0

    # --- Compute Axis Scores (0-100) calibrated on 757-paper medians/caps ---
    prose_penalty = 0.0
    if mean_w > 24.1:
        prose_penalty += min(10.0, 0.9 * (mean_w - 24.1))
    if runon_gt38 > 0.098:
        prose_penalty += min(13.0, 50.0 * (runon_gt38 - 0.098))
    if mega_frac > 0.02:
        prose_penalty += min(10.0, 75.0 * (mega_frac - 0.02))
    if soup_ge4 > 0.044:
        prose_penalty += min(10.0, 70.0 * (soup_ge4 - 0.044))
    if tex_clutter > 2.2:
        prose_penalty += min(7.0, 5.0 * (tex_clutter - 2.2))
    if wall_frac > 0.18:
        prose_penalty += min(5.0, 15.0 * (wall_frac - 0.18))
    if entity_masked_median_ppl is not None and entity_masked_median_ppl > 66.7:
        prose_penalty += min(22.0, 0.35 * (entity_masked_median_ppl - 66.7))
    prose_score = round(max(0.0, min(100.0, 96.0 - prose_penalty)), 1)

    hygiene_penalty = 0.0
    if math_tok_eval_per_1k > 18.0:
        hygiene_penalty += min(20.0, 2.0 * (math_tok_eval_per_1k - 18.0))
    if eq_narr_median is not None and eq_narr_median < 60.0:
        hygiene_penalty += min(18.0, 0.5 * (60.0 - eq_narr_median))
    if cap_mean is not None and cap_mean > 130.0:
        hygiene_penalty += min(12.0, 0.3 * (cap_mean - 130.0))
    if acro_rate is not None and acro_rate < 0.65:
        hygiene_penalty += min(12.0, 25.0 * (0.65 - acro_rate))
    # Guardrail: allow <= 2.0 / 10k words on long >=5000w monographs
    banned_excess = banned_per_10k - (2.0 if total_words >= 5000 else 0.0)
    if banned_excess > 0:
        hygiene_penalty += min(25.0, 6.0 * banned_excess)
    if placeholders:
        hygiene_penalty += min(20.0, 8.0 * len(placeholders))
    hygiene_score = round(max(0.0, min(100.0, 98.0 - hygiene_penalty)), 1)

    if abstract_metrics.score is not None:
        composite = 0.55 * prose_score + 0.20 * abstract_metrics.score + 0.25 * hygiene_score
    else:
        composite = 0.70 * prose_score + 0.30 * hygiene_score
    composite = round(max(0.0, min(100.0, composite)), 1)

    # --- Flags ---
    flags: list[FlagItem] = []
    if mean_w > 27.5:
        flags.append(FlagItem("HARD", "mean_words_cap", f"mean_words={mean_w:.2f}w exceeds 27.5w ceiling", "Target <=24.1w ApJ median."))
    elif mean_w > 26.0:
        flags.append(FlagItem("SOFT", "mean_words_polish", f"mean_words={mean_w:.2f}w in polish band (>26.0w)"))

    if runon_gt38 > 0.17:
        flags.append(FlagItem("HARD", "runon_cap", f"runon_gt38={runon_gt38 * 100:.1f}% exceeds 17.0% ceiling", "Split long multi-clause sentences."))
    elif runon_gt38 > 0.14:
        flags.append(FlagItem("SOFT", "runon_polish", f"runon_gt38={runon_gt38 * 100:.1f}% in polish band (>14.0%)"))

    if mega_frac > 0.02:
        flags.append(FlagItem("HARD", "mega_sentences", f"mega_sentences={mega_frac * 100:.1f}% ({mega_cnt}) exceeds 2.0% ceiling"))

    if soup_ge4 > 0.12:
        flags.append(FlagItem("HARD", "symbol_soup_cap", f"symbol_soup={soup_ge4 * 100:.1f}% exceeds 12.0% ceiling"))

    if failing_sec_frac > 0.25 and len(sec_metrics) > 1:
        flags.append(
            FlagItem(
                "HARD",
                "failing_sections",
                f"{failing_secs}/{len(sec_metrics)} sections ({failing_sec_frac * 100:.0f}%) exceed prose caps (>25%)",
            )
        )

    if math_tok_eval_per_1k > 18.0:
        flags.append(FlagItem("HARD", "math_token_density", f"unique_math_tokens_per_1000w={math_tok_per_1k:.2f} > 18.0"))
    if eq_narr_median is not None and eq_narr_median < 60.0:
        flags.append(FlagItem("HARD", "eq_narration_floor", f"eq_narration_median_words={eq_narr_median:.1f}w < 60w"))
    if cap_mean is not None and cap_mean > 130.0:
        flags.append(FlagItem("SOFT", "caption_length", f"caption_mean_words={cap_mean:.1f}w > 130w"))
    if acro_rate is not None and acro_rate < 0.65:
        flags.append(FlagItem("SOFT", "acronym_definition_rate", f"acronym_definition_rate={acro_rate * 100:.0f}% < 65%"))

    if placeholders:
        flags.append(FlagItem("HARD", "unresolved_placeholders", f"{len(placeholders)} unresolved TODO/REF placeholder(s): {', '.join(placeholders[:3])}"))

    fatal_banned = [b for b in banned_hits if b["severity"] == "FATAL"]
    if fatal_banned:
        flags.append(FlagItem("HARD", "banned_fatal", f"{len(fatal_banned)} FATAL banned-term hit(s): {fatal_banned[0]['term']}"))
    elif banned_excess > 0:
        flags.append(FlagItem("SOFT", "banned_terms", f"{len(banned_hits)} banned/AI-slop hit(s) ({banned_per_10k:.2f}/10k w)"))

    if abstract_metrics.present and abstract_metrics.violations:
        sev: Literal["HARD", "SOFT"] = "HARD" if (abstract_metrics.display_equation_count > 0 or abstract_metrics.inline_equation_count > 1 or abstract_metrics.word_count > 250) else "SOFT"
        flags.append(FlagItem(sev, "abstract_gate", f"Abstract {abstract_metrics.score:.0f}/100: {'; '.join(abstract_metrics.violations)}"))

    severe_ppl_breaker = False
    if entity_masked_median_ppl is not None:
        if entity_masked_median_ppl > 110.0:
            severe_ppl_breaker = True
            composite = min(composite, 64.0)
            prose_score = min(prose_score, 64.0)
            flags.append(FlagItem("HARD", "perplexity_severe_breaker", f"entity_masked_median_ppl={entity_masked_median_ppl:.1f} > 110.0 caps manuscript at REWRITE (<=64)"))
        elif entity_masked_median_ppl > 95.0:
            flags.append(FlagItem("HARD", "perplexity_breaker", f"entity_masked_median_ppl={entity_masked_median_ppl:.1f} > 95.0"))

    hard_flags = [f for f in flags if f.severity == "HARD"]
    soft_flags = [f for f in flags if f.severity == "SOFT"]

    if severe_ppl_breaker or composite < 70.0:
        tier: Tier = "FLAG"
    elif composite >= 87.5 and not hard_flags:
        tier = "TOP_TIER"
    else:
        tier = "MIDDLE_TIER"

    if hard_flags or tier == "FLAG":
        promotion_gate: PromotionGate = "FLAG"
    elif soft_flags or prose_score < 80.0 or (abstract_metrics.score is not None and abstract_metrics.score < 80.0):
        promotion_gate = "POLISH"
    else:
        promotion_gate = "PASS"

    axis_bands: dict[str, AxisBand] = {
        "prose": _band_for_score(prose_score),
        "hygiene": _band_for_score(hygiene_score),
    }
    if abstract_metrics.score is not None:
        axis_bands["abstract"] = _band_for_score(abstract_metrics.score)

    return ClassificationResult(
        source=source,
        format=fmt,
        tier=tier,
        composite_score=composite,
        percentile=_score_to_percentile(composite),
        promotion_gate=promotion_gate,
        prose_score=prose_score,
        abstract_score=abstract_metrics.score,
        hygiene_score=hygiene_score,
        axis_bands=axis_bands,
        word_count=total_words,
        sentence_count=n_sents,
        mean_words=round(mean_w, 2),
        runon_frac_gt38=round(runon_gt38, 4),
        mega_sentence_count=mega_cnt,
        mega_sentence_frac=round(mega_frac, 4),
        symbol_soup_frac_ge4=round(soup_ge4, 4),
        tex_prose_clutter=round(tex_clutter, 2),
        wall_paragraph_frac=round(wall_frac, 4),
        passive_rate_pct=round(passive_pct, 1),
        display_eq_count=len(display_eqs),
        eq_narration_median_words=eq_narr_median,
        unique_math_tokens_per_1000w=round(math_tok_per_1k, 2),
        caption_count=len(captions_raw),
        caption_mean_words=cap_mean,
        acronym_definition_rate=round(acro_rate, 3) if acro_rate is not None else None,
        banned_hits=banned_hits,
        banned_per_10k_words=round(banned_per_10k, 2),
        unresolved_placeholders=placeholders,
        entity_masked_median_ppl=entity_masked_median_ppl,
        abstract=abstract_metrics,
        sections=sec_metrics,
        failing_section_frac=round(failing_sec_frac, 3),
        flags=flags,
        notes=notes,
    )


def classify_manuscript(
    target: str | Path,
    *,
    repo: str | Path | None = None,
    entity_masked_median_ppl: float | None = None,
) -> ClassificationResult:
    """Classify a manuscript file (`.tex`, `.md`, or `.pdf`) against the 757-paper rubric."""
    path = Path(target).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Manuscript file not found: {path}")
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        raw_text = _extract_pdf_text(path)
        return classify_text(
            raw_text,
            source=str(path),
            fmt="pdf",
            repo=repo,
            entity_masked_median_ppl=entity_masked_median_ppl,
        )
    fmt: Literal["tex", "md", "text"] = "tex" if suffix in {".tex", ".ltx"} else ("md" if suffix in {".md", ".markdown"} else "text")
    raw_text = path.read_text(encoding="utf-8", errors="replace")
    return classify_text(
        raw_text,
        source=str(path),
        fmt=fmt,
        repo=repo,
        entity_masked_median_ppl=entity_masked_median_ppl,
        base_dir=path.parent if fmt == "tex" else None,
    )
