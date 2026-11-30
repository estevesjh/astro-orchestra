"""4-Layer Unified Semantic Graph compiler, invariant auditor, subgraph slicer, and Cytoscape exporter."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
from collections import deque
from pathlib import Path
from typing import Any, Literal

import yaml

from .banned import (
    DEFAULT_BANK_DIR,
    DEFAULT_GLOBAL_BANNED_PATH,
    CompiledBanRule,
    compile_ban_rules,
    scan_repo,
    sync_global_banned_terms,
)
from .schemas import (
    ALLOWED_CLAIM_RELATIONS,
    ALLOWED_CONCEPT_RELATIONS,
    ALLOWED_ENTRY_STATUSES,
    MENTOR_PAPER_RELATIONS,
    BannedTermsSpec,
    ClaimsSpec,
    FiguresSpec,
    LiteratureSpec,
    NotationSpec,
    StorylineSpec,
)
from .store import atomic_write_text, load_all_specs

DEFAULT_MENTOR_FTS_DB = Path(
    os.environ.get(
        "ASTRO_ORCHESTRA_MENTOR_FTS_DB",
        str(Path.home() / ".astro-orchestra/mentor_fts.db"),
    )
).expanduser()
DEFAULT_PAPER_CARDS_DIR = Path(
    os.environ.get(
        "ASTRO_ORCHESTRA_PAPER_CARDS_DIR",
        str(Path.home() / ".astro-orchestra/paper_cards"),
    )
).expanduser()
LINE_RANGE_VERIFIED_RE = re.compile(r"^(?:(?P<prefix>[^:]+):)?L?(?P<start>\d+)-L?(?P<end>\d+)$")
PLACEHOLDER_BIB_RE = re.compile(r"00000")

DISPLAY_EQ_RE = re.compile(
    r"\\begin\{(equation|align|eqnarray|gather|multline)\*?\}(.*?)\\end\{\1\*?\}"
    r"|\\\[(.*?)\\\]"
    r"|\$\$(.*?)\$\$",
    re.S,
)
LABEL_RE = re.compile(r"\\label\{([^}]+)\}")
EQREF_RE = re.compile(r"\\(?:eq)?ref\{([^}]+)\}")

CORE_MACROS = {
    "frac", "dfrac", "tfrac", "sqrt", "sum", "prod", "int", "exp", "ln", "log",
    "mathrm", "mathbf", "mathcal", "boldsymbol", "left", "right", "bar", "hat",
    "tilde", "widehat", "widetilde", "langle", "rangle", "mid", "cdot", "times",
    "approx", "equiv", "leq", "geq", "partial", "nabla", "infty", "begin", "end",
    "label", "ref", "eqref", "text", "mbox",
    "rm", "bm", "mathbb", "mathsf", "emph", "textit", "textbf", "mathrm",
    "quad", "qquad", "hspace", "vspace", "nonumber", "notag", "tag",
    "aligned", "split", "cases", "bigl", "bigr", "Bigl", "Bigr", "big", "Big",
    "pi", "propto", "sim", "simeq", "le", "ge", "pm", "mp", "to", "rightarrow",
    "leftarrow", "leftrightarrow", "sin", "cos", "tan", "erf",
}

_NOTATION_NESTED = r"(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|\\[A-Za-z]+|[A-Za-z0-9])"
_NOTATION_SYM_RE = re.compile(
    rf"(?:\\Delta\s*)?"
    rf"(?:\\(?:lambda|Lambda|Sigma|sigma|xi|mu|delta|rho|tau|kappa|eta|beta|alpha|gamma|theta|phi|pi|omega|Omega|chi|mathcal\{{[A-Za-z]\}}|mathrm\{{[A-Za-z0-9]+\}})|(?<![\\A-Za-z])[A-Za-z](?![A-Za-z]))"
    rf"(?:_{_NOTATION_NESTED}|\^{_NOTATION_NESTED}){{0,2}}"
)
_NOTATION_ACCENT_RE = re.compile(
    r"\\(?:widehat|widetilde|hat|tilde|bar|overline|vec|dot|ddot|boldsymbol|mathbf|mathsf)\s*\{([^{}]+)\}"
)
_NOTATION_NOISE_CMD_RE = re.compile(
    r"\\(?:lvert|rvert|lVert|rVert|langle|rangle|left|right|bigl|bigr|Bigl|Bigr|big|Big|bigg|Bigg|"
    r"quad|qquad|text|textbf|textit|emph|mbox|exp|ln|log|sin|cos|tan|max|min|erf|"
    r"equiv|approx|simeq|sim|propto|le|ge|leq|geq|neq|ne|pm|mp|times|cdot|ast|to|rightarrow|leftarrow|leftrightarrow|"
    r"mid|int|iint|sum|prod|dfrac|tfrac|frac|sqrt|partial|nabla|infty|nonumber|notag|customtag|hline)\b"
)
_NOTATION_NON_VAR_NORMS: frozenset[str] = frozenset(
    {"d", "e", "i", "j", "k", r"\pi", r"\infty", "Mpc", "kpc", "Gpc", "pc", "dex"}
)


def _norm_notation_sym(sym: str) -> str:
    """Normalize LaTeX symbol (`\\rm`/`\\mathrm`, args, whitespace, pure numeric exponents)."""
    s = (sym or "").strip().strip("$").strip()
    if not s:
        return ""
    s = re.sub(r"\([^)]*\)\s*$", "", s).strip()
    s = re.sub(r"\\rm\s*([A-Za-z0-9]+)", r"\\mathrm{\1}", s)
    s = re.sub(r"\\text\{([A-Za-z0-9]+)\}", r"\\mathrm{\1}", s)
    s = re.sub(r"_\{\\mathrm\{([^}]+)\}\}", r"_{\1}", s)
    s = re.sub(r"\^\{\\mathrm\{([^}]+)\}\}", r"^{\1}", s)
    s = re.sub(r"\\mathrm\{([^}]+)\}", r"\1", s)
    s = re.sub(r"\^(?:\{-?\d+(?:\.\d+)?\}|-?\d+)$", "", s)
    return re.sub(r"\s+", "", s)


def _extract_raw_equation_symbols(
    expr: str, registered_macros: set[str] | None = None
) -> dict[str, str]:
    """Extract {norm_sym: raw_sym} tokens from LaTeX math after stripping known macros."""
    s = re.sub(r"\\(?:label|customtag|ref|eqref|cite\w*)\{[^{}]*\}", " ", expr or "")
    s = re.sub(r"\\(?:begin|end)\{[^}]*\}", " ", s)
    if registered_macros:
        # Remove registered paper macros first so their macro letters are not re-parsed as raw variables
        for macro in sorted(registered_macros, key=len, reverse=True):
            s = re.sub(re.escape(macro) + r"(?![A-Za-z0-9])", " ", s)
    for _ in range(2):
        s = _NOTATION_ACCENT_RE.sub(r"\1", s)
    s = re.sub(r"\\(?:mathrm\{d\}|rm\s+d)\s*", " ", s)
    s = _NOTATION_NOISE_CMD_RE.sub(" ", s)
    s = re.sub(r"\\text\s*\{[^{}]*\}", " ", s)
    s = re.sub(
        r"\\mathrm\{(?:Mpc|kpc|Gpc|pMpc|dex|dof|SNR|RMSE|MAE|Cov|Var|max|min|erf|const|diag|if|for|and|or)\}",
        " ",
        s,
    )
    out: dict[str, str] = {}
    for m in _NOTATION_SYM_RE.finditer(s):
        raw = m.group(0).strip()
        if not raw or raw in {r"\Delta", r"\mathrm", r"\mathcal", r"\pi"} or raw.startswith(r"\mathrm{"):
            continue
        norm = _norm_notation_sym(raw)
        if not norm or norm.isdigit() or norm in _NOTATION_NON_VAR_NORMS:
            continue
        out.setdefault(norm, raw)
    return out


def _split_equation_lhs_rhs(body: str) -> list[tuple[str, str]]:
    """Split display equation body into (lhs_head_plus_args, rhs) segments."""
    clean = re.sub(r"\\(?:label|tag|customtag)\{[^{}]*\}", " ", body or "")
    clean = re.sub(r"\\(?:begin|end)\{(?:aligned|split|cases|array)\}", " ", clean)
    clean = re.sub(r"\\(?:nonumber|notag)", " ", clean)
    clean = clean.replace("&", " ")
    segments: list[tuple[str, str]] = []
    # Treat `\\` line breaks with their own `=` / `\equiv` as aligned sub-equations when LHS is present
    parts = [p.strip() for p in re.split(r"\\\\", clean) if p.strip()]
    for part in parts:
        m_eq = re.search(r"(\\equiv|(?<![<>!])=(?![<>]))", part)
        if m_eq:
            lhs = part[: m_eq.start()].strip()
            rhs = part[m_eq.end() :].strip()
            segments.append((lhs, rhs))
        elif segments:
            prev_lhs, prev_rhs = segments[-1]
            segments[-1] = (prev_lhs, f"{prev_rhs} {part}")
        else:
            segments.append(("", part))
    return segments


def _db_path(repo_path: Path) -> Path:
    return repo_path / ".astro-orchestra" / "paper_graph.db"


def _connect(db_file: Path) -> sqlite3.Connection:
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS nodes (
            node_id      TEXT PRIMARY KEY,
            layer        INTEGER NOT NULL,
            kind         TEXT NOT NULL,
            label        TEXT NOT NULL,
            owner_sec    TEXT,
            source_file  TEXT,
            payload_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS edges (
            edge_id    TEXT PRIMARY KEY,
            src_id     TEXT NOT NULL REFERENCES nodes(node_id),
            dst_id     TEXT NOT NULL REFERENCES nodes(node_id),
            rel_type   TEXT NOT NULL,
            weight     REAL DEFAULT 1.0,
            attrs_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS section_slices (
            section_id    TEXT PRIMARY KEY,
            spec_hash     TEXT NOT NULL,
            subgraph_json TEXT NOT NULL,
            updated_at    TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_findings (
            finding_id TEXT PRIMARY KEY,
            node_id    TEXT,
            section_id TEXT,
            gate_name  TEXT NOT NULL,
            severity   TEXT NOT NULL,
            message    TEXT NOT NULL,
            location   TEXT
        );

        DELETE FROM audit_findings;
        DELETE FROM section_slices;
        DELETE FROM edges;
        DELETE FROM nodes;

        CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id);
        CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_id);
        CREATE INDEX IF NOT EXISTS idx_nodes_kind ON nodes(kind);
        """
    )


def _load_bank_json(bank_dir: Path, filename: str) -> list[dict[str, Any]]:
    path = bank_dir / filename
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else []


def _parse_layout_panels(layout: str) -> int:
    m = re.match(r"^\s*(\d+)\s*[xX×]\s*(\d+)\s*$", layout or "")
    if not m:
        return 1
    return int(m.group(1)) * int(m.group(2))


def export_derived_artifacts(
    repo_path: str | Path,
    notation: NotationSpec,
    banned: BannedTermsSpec,
) -> dict[str, str]:
    """Deterministically compile draft/notation_macros.tex and .terminology.yaml from notation.yaml."""
    root = Path(repo_path).expanduser().resolve()

    macro_lines = [
        "% Auto-generated by AstroOrchestra from paper_spec/notation.yaml. Do not hand-edit.",
        "\\makeatletter",
    ]
    for sym in notation.symbols:
        macro = sym.macro.strip()
        latex = sym.latex.strip()
        if not macro.startswith("\\"):
            continue
        macro_lines.append(
            f"\\providecommand{{{macro}}}{{\\ensuremath{{{latex}}}}} % {sym.id}: {sym.concept}"
        )
    macro_lines.append("\\makeatother\n")
    macros_path = root / "draft" / "notation_macros.tex"
    atomic_write_text(macros_path, "\n".join(macro_lines))

    term_doc = {
        "schema_version": 1,
        "generated_by": "astro-orchestra",
        "reserved_rules": [r.model_dump() for r in notation.reserved_global_rules],
        "terms": [
            {
                "id": sym.id,
                "concept_id": sym.concept_id,
                "canonical_term": sym.concept,
                "canonical_latex": sym.latex,
                "macro": sym.macro,
                "units": sym.units,
                "h_scaling": sym.h_scaling,
                "owner_section": sym.owner_section,
                "superseded_aliases": sym.superseded_aliases,
                "code_vars": sym.code_vars,
            }
            for sym in notation.symbols
        ],
        "paper_local_bans": [e.model_dump() for e in banned.entries],
    }
    term_path = root / ".terminology.yaml"
    atomic_write_text(
        term_path,
        "# Auto-generated by AstroOrchestra from paper_spec/notation.yaml. Do not hand-edit.\n"
        + yaml.safe_dump(term_doc, sort_keys=False, allow_unicode=True, width=110),
    )

    return {
        "notation_macros_tex": str(macros_path),
        "terminology_yaml": str(term_path),
    }


def _extract_layer1_equations(repo_path: Path) -> list[dict[str, Any]]:
    """Extract live Equation nodes and \\eqref dependencies from draft/sections/*.tex or draft/main.tex."""
    eqs: list[dict[str, Any]] = []
    sec_dir = repo_path / "draft" / "sections"
    tex_files: list[tuple[str, Path]] = []
    if sec_dir.is_dir():
        for p in sorted(sec_dir.glob("sec_*.tex")):
            sec_id = p.stem.replace("sec_", "")
            tex_files.append((sec_id, p))
    main_tex = repo_path / "draft" / "main.tex"
    if not tex_files and main_tex.is_file():
        tex_files.append(("main", main_tex))

    eq_counter = 0
    for sec_id, fpath in tex_files:
        text = fpath.read_text(encoding="utf-8", errors="ignore")
        rel_file = str(fpath.relative_to(repo_path))
        for m in DISPLAY_EQ_RE.finditer(text):
            body = m.group(2) or m.group(3) or m.group(4) or ""
            eq_counter += 1
            lbl_m = LABEL_RE.search(body)
            eq_label = lbl_m.group(1) if lbl_m else f"{sec_id}_eq_{eq_counter}"
            macros = [
                f"\\{cm}"
                for cm in set(re.findall(r"\\([A-Za-z][A-Za-z0-9]*)", body))
                if cm not in CORE_MACROS
            ]
            refs = EQREF_RE.findall(body)
            segments = _split_equation_lhs_rhs(body)
            lhs_parts: list[str] = []
            lhs_arg_parts: list[str] = []
            rhs_parts: list[str] = []
            for lhs_txt, rhs_txt in segments:
                rhs_parts.append(rhs_txt)
                if lhs_txt:
                    m_arg = re.search(r"\(([^)]*)\)\s*$", lhs_txt)
                    if m_arg:
                        lhs_arg_parts.append(m_arg.group(1))
                        lhs_parts.append(lhs_txt[: m_arg.start()].strip())
                    else:
                        lhs_parts.append(lhs_txt)
            lhs_blob = " ".join(lhs_parts)
            rhs_blob = " ".join(lhs_arg_parts + rhs_parts)
            lhs_macros = [
                f"\\{cm}"
                for cm in set(re.findall(r"\\([A-Za-z][A-Za-z0-9]*)", lhs_blob))
                if cm not in CORE_MACROS
            ]
            rhs_macros = [
                f"\\{cm}"
                for cm in set(re.findall(r"\\([A-Za-z][A-Za-z0-9]*)", rhs_blob))
                if cm not in CORE_MACROS
            ]
            eqs.append(
                {
                    "node_id": f"EQ-{eq_label}",
                    "label": eq_label,
                    "section_id": sec_id,
                    "source_file": rel_file,
                    "latex": body.strip(),
                    "macros_used": sorted(macros),
                    "lhs_macros": sorted(lhs_macros),
                    "rhs_macros": sorted(rhs_macros),
                    "lhs_blob": lhs_blob,
                    "rhs_blob": rhs_blob,
                    "refs": sorted(set(refs)),
                }
            )
    return eqs


def _verify_layer4_citations(
    literature: LiteratureSpec,
    lit_claim_map: dict[str, dict[str, Any]],
    slot_to_sec: dict[str, str],
    add_finding: Any,
    mentor_fts_db: Path,
    paper_cards_dir: Path,
) -> None:
    """Tier-0 verification of PriorPaper and referenced external LitClaim citations against mentor_fts.db."""
    con_m: sqlite3.Connection | None = None
    if mentor_fts_db.is_file():
        con_m = sqlite3.connect(f"file:{mentor_fts_db}?mode=ro", uri=True)

    def _card_exists(bib: str) -> bool:
        if not paper_cards_dir.is_dir():
            return False
        return (
            (paper_cards_dir / f"{bib}.yaml").is_file()
            or (paper_cards_dir / f"{bib.replace('&', '_')}.yaml").is_file()
        )

    def _check_entry(
        bibcode: str,
        lines_str: str,
        label_ctx: str,
        node_id: str,
        section_id: str | None,
        location: str,
        allow_local: bool = False,
    ) -> None:
        bib = (bibcode or "").strip()
        if allow_local and bib.startswith("local:"):
            return
        if not bib or PLACEHOLDER_BIB_RE.search(bib):
            add_finding(
                "layer4_citation",
                "FATAL",
                f"{label_ctx} uses missing or placeholder bibcode '{bib}'.",
                node_id=node_id,
                section_id=section_id,
                location=location,
            )
            return

        lstr = (lines_str or "").strip()
        m = LINE_RANGE_VERIFIED_RE.match(lstr)
        if not m:
            add_finding(
                "layer4_citation",
                "MAJOR",
                f"{label_ctx} has missing or malformed line range '{lstr}' (expected 'L<start>-L<end>' or '<bibcode>:L<start>-L<end>').",
                node_id=node_id,
                section_id=section_id,
                location=location,
            )
            return

        prefix = (m.group("prefix") or "").strip()
        start = int(m.group("start"))
        end = int(m.group("end"))
        if start > end:
            add_finding(
                "layer4_citation",
                "MAJOR",
                f"{label_ctx} has inverted line range '{lstr}' ({start} > {end}).",
                node_id=node_id,
                section_id=section_id,
                location=location,
            )
            return
        if prefix and prefix != bib:
            add_finding(
                "layer4_citation",
                "MAJOR",
                f"{label_ctx} line prefix '{prefix}' mismatches bibcode '{bib}'.",
                node_id=node_id,
                section_id=section_id,
                location=location,
            )
            return
        if start == 1 and end <= 45:
            add_finding(
                "layer4_citation",
                "MAJOR",
                f"{label_ctx} uses placeholder header line range '{lstr}'; cite verified body/equation lines.",
                node_id=node_id,
                section_id=section_id,
                location=location,
            )
            return

        if con_m is not None:
            row = con_m.execute("SELECT 1 FROM papers WHERE bibcode = ?", (bib,)).fetchone()
            if not row and not _card_exists(bib):
                add_finding(
                    "layer4_citation",
                    "MAJOR",
                    f"{label_ctx} bibcode '{bib}' was not found in mentor_fts.db or paper_cards.",
                    node_id=node_id,
                    section_id=section_id,
                    location=location,
                )
                return
            if row:
                max_row = con_m.execute(
                    "SELECT MAX(line_end) FROM passages WHERE bibcode = ?",
                    (bib,),
                ).fetchone()
                max_line = int(max_row[0]) if max_row and max_row[0] is not None else 0
                if max_line > 0 and end > max_line:
                    add_finding(
                        "layer4_citation",
                        "MAJOR",
                        f"{label_ctx} line range end L{end} exceeds max indexed line L{max_line} in mentor_fts.db for '{bib}'.",
                        node_id=node_id,
                        section_id=section_id,
                        location=location,
                    )

    try:
        checked_claims: set[str] = set()
        for paper in literature.papers:
            owner_sec = slot_to_sec[paper.section_slot]
            _check_entry(
                bibcode=paper.bibcode,
                lines_str=paper.verified_lines,
                label_ctx=f"PriorPaper '{paper.bibkey}'",
                node_id=f"LIT-{paper.bibkey}",
                section_id=owner_sec,
                location="paper_spec/literature.yaml",
                allow_local=False,
            )
            for lcid in paper.lit_claim_ids:
                if lcid in checked_claims or lcid not in lit_claim_map:
                    continue
                checked_claims.add(lcid)
                lc = lit_claim_map[lcid]
                _check_entry(
                    bibcode=str(lc.get("bibcode", "")),
                    lines_str=str(lc.get("source_lines", "")),
                    label_ctx=f"LitClaim '{lcid}'",
                    node_id=f"LCL-{lcid}",
                    section_id=owner_sec,
                    location="bank/claim_graph.json",
                    allow_local=True,
                )
    finally:
        if con_m is not None:
            con_m.close()


def compile_paper_graph(
    repo_path: str | Path,
    bank_dir: Path | None = None,
    global_banned_path: Path | None = None,
    sync_global: bool = False,
    export_artifacts: bool = True,
    mentor_fts_db: Path | None = None,
    paper_cards_dir: Path | None = None,
) -> dict[str, Any]:
    """Compile the 4-layer Unified Semantic Graph into .astro-orchestra/paper_graph.db and audit invariants."""
    root = Path(repo_path).expanduser().resolve()
    resolved_bank = bank_dir or DEFAULT_BANK_DIR
    resolved_global = global_banned_path or DEFAULT_GLOBAL_BANNED_PATH
    resolved_mentor_db = mentor_fts_db if mentor_fts_db is not None else DEFAULT_MENTOR_FTS_DB
    resolved_cards_dir = paper_cards_dir if paper_cards_dir is not None else DEFAULT_PAPER_CARDS_DIR

    specs, raws, etags = load_all_specs(root)
    storyline: StorylineSpec = specs["storyline"]  # type: ignore[assignment]
    claims: ClaimsSpec = specs["claims"]  # type: ignore[assignment]
    notation: NotationSpec = specs["notation"]  # type: ignore[assignment]
    banned_spec: BannedTermsSpec = specs["banned_terms"]  # type: ignore[assignment]
    figures: FiguresSpec = specs["figures"]  # type: ignore[assignment]
    literature: LiteratureSpec = specs["literature"]  # type: ignore[assignment]

    if sync_global:
        sync_global_banned_terms(banned_spec.entries, resolved_global)

    ban_rules = compile_ban_rules(
        banned_spec,
        global_path=resolved_global,
        bank_dir=resolved_bank,
    )

    if export_artifacts:
        derived = export_derived_artifacts(root, notation, banned_spec)
    else:
        derived = {}

    concepts_raw = _load_bank_json(resolved_bank, "concept_ontology.json")
    sims_raw = _load_bank_json(resolved_bank, "simulation_taxonomy.json")
    claim_graph_raw = _load_bank_json(resolved_bank, "claim_graph.json")
    claim_links_raw = _load_bank_json(resolved_bank, "claim_links.json")

    nodes: dict[str, tuple[int, str, str, str | None, str, dict[str, Any]]] = {}
    edges: dict[str, tuple[str, str, str, float, dict[str, Any]]] = {}
    findings: list[tuple[str, str | None, str | None, str, str, str, str]] = []

    def add_node(
        node_id: str,
        layer: int,
        kind: str,
        label: str,
        owner_sec: str | None,
        source_file: str,
        payload: dict[str, Any],
    ) -> None:
        nodes[node_id] = (layer, kind, label, owner_sec, source_file, payload)

    def add_edge(
        src_id: str,
        dst_id: str,
        rel_type: str,
        attrs: dict[str, Any] | None = None,
        weight: float = 1.0,
    ) -> None:
        if src_id not in nodes or dst_id not in nodes:
            return
        eid = "E-" + hashlib.sha1(
            f"{src_id}|{rel_type}|{dst_id}|{json.dumps(attrs or {}, sort_keys=True)}".encode()
        ).hexdigest()[:16]
        edges[eid] = (src_id, dst_id, rel_type, weight, attrs or {})

    def add_finding(
        gate_name: str,
        severity: str,
        message: str,
        node_id: str | None = None,
        section_id: str | None = None,
        location: str = "",
    ) -> None:
        fid = hashlib.sha1(
            f"{gate_name}|{severity}|{node_id}|{section_id}|{message}|{location}".encode()
        ).hexdigest()[:14]
        findings.append((f"F-{fid}", node_id, section_id, gate_name, severity, message, location))

    # --- Layer 3: Shared Domain Graph (Concept Ontology, Sim Taxonomy, Claim Graph) ---
    concept_map: dict[str, dict[str, Any]] = {}
    for c in concepts_raw:
        cid = c["id"]
        c_status = str(c.get("status", "approved")).strip()
        if c_status not in ALLOWED_ENTRY_STATUSES:
            add_finding(
                "invalid_status",
                "FATAL",
                f"Concept '{cid}' has invalid status '{c_status}' (allowed: {sorted(ALLOWED_ENTRY_STATUSES)}).",
                node_id=cid,
                location="bank/concept_ontology.json",
            )
        concept_map[cid] = c
        add_node(cid, 3, "Concept", c.get("plain_phrase", cid), None, "bank/concept_ontology.json", c)

    for c in concepts_raw:
        cid = c["id"]
        for d_id in c.get("disjoint_from", []) or []:
            add_edge(cid, d_id, "DISJOINT_FROM")
        for rel in c.get("relations", []) or []:
            tgt = rel.get("target")
            raw_rel = str(rel.get("rel", "")).strip()
            rtype = raw_rel.lower()
            if rtype not in ALLOWED_CONCEPT_RELATIONS:
                add_finding(
                    "invalid_relation_type",
                    "FATAL",
                    f"Concept '{cid}' uses disallowed relation '{raw_rel}' (allowed: {sorted(ALLOWED_CONCEPT_RELATIONS)}).",
                    node_id=cid,
                    location="bank/concept_ontology.json",
                )
                continue
            if tgt:
                add_edge(cid, tgt, rtype.upper())

    sim_map: dict[str, dict[str, Any]] = {}
    for s in sims_raw:
        sid = s["id"]
        sim_map[sid] = s
        add_node(sid, 3, "SimNode", sid, None, "bank/simulation_taxonomy.json", s)
        sup = s.get("superseded_by")
        if sup:
            add_edge(sid, sup, "SUPERSEDED_BY")

    lit_claim_map: dict[str, dict[str, Any]] = {}
    for lc in claim_graph_raw:
        lcid = lc["claim_id"]
        lit_claim_map[lcid] = lc
        nid = f"LCL-{lcid}"
        lc_status = str(lc.get("status", "approved")).strip()
        if lc_status not in ALLOWED_ENTRY_STATUSES:
            add_finding(
                "invalid_status",
                "FATAL",
                f"LitClaim '{lcid}' has invalid status '{lc_status}' (allowed: {sorted(ALLOWED_ENTRY_STATUSES)}).",
                node_id=nid,
                location="bank/claim_graph.json",
            )
        add_node(nid, 3, "LitClaim", lc.get("paper_key", lcid), None, "bank/claim_graph.json", lc)
        raw_rel = str(lc.get("rel_type", "")).strip()
        rtype = raw_rel.lower()
        if rtype not in ALLOWED_CLAIM_RELATIONS:
            add_finding(
                "invalid_relation_type",
                "FATAL",
                f"LitClaim '{lcid}' uses disallowed rel_type '{raw_rel}' (allowed: {sorted(ALLOWED_CLAIM_RELATIONS)}).",
                node_id=nid,
                location="bank/claim_graph.json",
            )
        elif lc.get("concept_id") in nodes:
            add_edge(nid, lc["concept_id"], rtype.upper())
        if lc.get("dataset_id") in nodes:
            add_edge(nid, lc["dataset_id"], "IN_REGIME", {"regime": lc.get("regime", "")})

    # --- Layer 2: Sections (from storyline.yaml) ---
    for sec in storyline.sections:
        add_node(
            f"SEC-{sec.id}",
            2,
            "Section",
            sec.id,
            sec.id,
            "paper_spec/storyline.yaml",
            sec.model_dump(),
        )

    # --- Layer 2: Symbols (from notation.yaml) ---
    macro_to_sym: dict[str, str] = {}
    latex_to_sym: dict[str, str] = {}
    sym_id_set: set[str] = set()
    concept_to_syms: dict[str, list[str]] = {}
    for sym in notation.symbols:
        if sym.latex.strip() in {"M", "M_0", "\\mathbf{M}", "\\mathcal{M}"}:
            add_finding(
                "reserved_symbol",
                "FATAL",
                f"Symbol {sym.id} uses '{sym.latex}', which violates the strict halo-mass reservation of M.",
                node_id=sym.id,
                section_id=sym.owner_section,
                location="paper_spec/notation.yaml",
            )
        add_node(
            sym.id,
            2,
            "Symbol",
            f"{sym.concept} ({sym.macro})",
            sym.owner_section,
            "paper_spec/notation.yaml",
            sym.model_dump(),
        )
        sym_id_set.add(sym.id)
        macro_to_sym[sym.macro] = sym.id
        norm_ltx = _norm_notation_sym(sym.latex)
        if norm_ltx:
            latex_to_sym.setdefault(norm_ltx, sym.id)
        norm_mac = _norm_notation_sym(sym.macro)
        if norm_mac:
            latex_to_sym.setdefault(norm_mac, sym.id)
        add_edge(sym.id, f"SEC-{sym.owner_section}", "OWNED_BY")
        if sym.concept_id in nodes:
            add_edge(sym.id, sym.concept_id, "REPRESENTS")
            concept_to_syms.setdefault(sym.concept_id, []).append(sym.id)
        else:
            # Create paper-local Concept node if not in shared ontology
            add_node(
                sym.concept_id,
                2,
                "Concept",
                sym.concept,
                sym.owner_section,
                "paper_spec/notation.yaml",
                {
                    "id": sym.concept_id,
                    "plain_phrase": sym.concept.lower(),
                    "plain_definition": sym.physical_meaning,
                    "axis_label": sym.figure_label,
                    "h_scaling": sym.h_scaling,
                    "code_name": sym.code_vars[0] if sym.code_vars else "",
                    "avoid_phrases": [],
                    "disjoint_from": [],
                    "relations": [],
                },
            )
            add_edge(sym.id, sym.concept_id, "REPRESENTS")
            concept_to_syms.setdefault(sym.concept_id, []).append(sym.id)

    # --- Layer 2: Assumptions & Claims (from claims.yaml) ---
    seen_claim_ids: set[str] = set()
    for asm in claims.assumptions:
        add_node(
            asm.id,
            2,
            "Assumption",
            asm.id,
            asm.declared_in,
            "paper_spec/claims.yaml",
            asm.model_dump(),
        )
        add_edge(asm.id, f"SEC-{asm.declared_in}", "DECLARED_IN")
        if asm.tested_in:
            add_edge(asm.id, f"SEC-{asm.tested_in}", "TESTED_IN")
        if asm.caveated_in:
            add_edge(asm.id, f"SEC-{asm.caveated_in}", "CAVEATED_IN")

        # Invariant 2: Assumption Conservation
        if not asm.tested_in and not asm.caveated_in:
            add_finding(
                "assumption_conservation",
                "FATAL",
                f"{asm.id} is declared in '{asm.declared_in}' but has neither tested_in nor caveated_in.",
                node_id=asm.id,
                section_id=asm.declared_in,
                location="paper_spec/claims.yaml",
            )

    for cl in claims.claims:
        if cl.id in seen_claim_ids:
            add_finding(
                "exclusive_ownership",
                "FATAL",
                f"Duplicate claim ID '{cl.id}' in paper_spec/claims.yaml.",
                node_id=cl.id,
                section_id=cl.owner_section,
                location="paper_spec/claims.yaml",
            )
        seen_claim_ids.add(cl.id)
        if cl.owner_section in cl.reference_only_sections:
            add_finding(
                "exclusive_ownership",
                "MAJOR",
                f"Claim {cl.id} lists its owner_section '{cl.owner_section}' inside reference_only_sections.",
                node_id=cl.id,
                section_id=cl.owner_section,
                location="paper_spec/claims.yaml",
            )
        add_node(
            cl.id,
            2,
            "Claim",
            f"{cl.id}: {cl.statement[:60]}",
            cl.owner_section,
            "paper_spec/claims.yaml",
            cl.model_dump(),
        )
        add_edge(cl.id, f"SEC-{cl.owner_section}", "OWNED_BY")
        for rsec in cl.reference_only_sections:
            add_edge(cl.id, f"SEC-{rsec}", "REFERENCED_BY")
        for cid in cl.concept_ids:
            if cid in nodes:
                add_edge(cl.id, cid, "EXPLAINS")
            else:
                add_finding(
                    "broken_reference",
                    "MAJOR",
                    f"Claim {cl.id} references unknown concept_id '{cid}'.",
                    node_id=cl.id,
                    section_id=cl.owner_section,
                    location="paper_spec/claims.yaml",
                )
        for asm_id in cl.assumptions_required:
            if asm_id in nodes:
                add_edge(cl.id, asm_id, "REQUIRES")
            else:
                add_finding(
                    "broken_reference",
                    "FATAL",
                    f"Claim {cl.id} requires missing assumption '{asm_id}'.",
                    node_id=cl.id,
                    section_id=cl.owner_section,
                    location="paper_spec/claims.yaml",
                )

    # --- Layer 2: Figures (from figures.yaml) ---
    seen_fig_ids: set[str] = set()
    for fig in figures.figures:
        if fig.id in seen_fig_ids:
            add_finding(
                "exclusive_ownership",
                "FATAL",
                f"Duplicate figure ID '{fig.id}' in paper_spec/figures.yaml.",
                node_id=fig.id,
                section_id=fig.owner_section,
                location="paper_spec/figures.yaml",
            )
        seen_fig_ids.add(fig.id)
        add_node(
            fig.id,
            2,
            "Figure",
            f"{fig.id} ({fig.layout})",
            fig.owner_section,
            "paper_spec/figures.yaml",
            fig.model_dump(),
        )
        add_edge(fig.id, f"SEC-{fig.owner_section}", "OWNED_BY")
        for sid in fig.sim_ids:
            if sid in nodes:
                add_edge(fig.id, sid, "PLOTTED_ON")
                if sim_map.get(sid, {}).get("status") in {"superseded", "deprecated"}:
                    add_finding(
                        "sim_taxonomy",
                        "MAJOR",
                        f"Figure {fig.id} references superseded/deprecated catalog '{sid}'.",
                        node_id=fig.id,
                        section_id=fig.owner_section,
                        location="paper_spec/figures.yaml",
                    )
        for ax in (fig.x_axis, fig.y_axis):
            if ax.concept_id and ax.concept_id in nodes:
                add_edge(fig.id, ax.concept_id, "VISUALIZES")

        panels = _parse_layout_panels(fig.layout)
        if panels > 2 and not fig.shared_axis_exception:
            add_finding(
                "figure_restraint",
                "MAJOR",
                f"Figure {fig.id} has layout '{fig.layout}' ({panels} panels > max 2 without shared_axis_exception).",
                node_id=fig.id,
                section_id=fig.owner_section,
                location="paper_spec/figures.yaml",
            )

    # Link claims -> figures
    for cl in claims.claims:
        for fid in cl.evidence_refs.figures:
            if fid in nodes:
                add_edge(cl.id, fid, "SUPPORTED_BY")
            else:
                add_finding(
                    "broken_reference",
                    "MAJOR",
                    f"Claim {cl.id} cites missing figure '{fid}'.",
                    node_id=cl.id,
                    section_id=cl.owner_section,
                    location="paper_spec/claims.yaml",
                )

    # --- Layer 4/2: Literature (from literature.yaml) ---
    slot_to_sec = {
        "intro_stasis": "intro",
        "intro_tension": "intro",
        "methods_dependency": "data_methods",
        "discussion_comparison": "discussion",
    }
    seen_bibkeys: set[str] = set()
    for paper in literature.papers:
        if paper.bibkey in seen_bibkeys:
            add_finding(
                "exclusive_ownership",
                "MAJOR",
                f"Duplicate bibkey '{paper.bibkey}' in paper_spec/literature.yaml.",
                node_id=f"LIT-{paper.bibkey}",
                location="paper_spec/literature.yaml",
            )
        seen_bibkeys.add(paper.bibkey)
        nid = f"LIT-{paper.bibkey}"
        owner_sec = slot_to_sec[paper.section_slot]
        add_node(
            nid,
            4,
            "PriorPaper",
            paper.bibkey,
            owner_sec,
            "paper_spec/literature.yaml",
            paper.model_dump(),
        )
        add_edge(nid, f"SEC-{owner_sec}", "OWNED_BY")
        for cl_id in paper.active_tension_link:
            if cl_id in nodes:
                add_edge(cl_id, nid, "ENGAGES_BOUNDARY")
            else:
                add_finding(
                    "broken_reference",
                    "MAJOR",
                    f"Literature entry '{paper.bibkey}' links to unknown claim '{cl_id}'.",
                    node_id=nid,
                    section_id=owner_sec,
                    location="paper_spec/literature.yaml",
                )
        for lcid in paper.lit_claim_ids:
            lnode = f"LCL-{lcid}"
            if lnode in nodes:
                add_edge(nid, lnode, "EVIDENCED_BY")

        if not paper.active_tension_link and paper.section_slot != "methods_dependency":
            add_finding(
                "unlinked_lit",
                "MINOR",
                f"Paper '{paper.bibkey}' has no active_tension_link to any CL-xx claim (check for padding).",
                node_id=nid,
                section_id=owner_sec,
                location="paper_spec/literature.yaml",
            )

    _verify_layer4_citations(
        literature=literature,
        lit_claim_map=lit_claim_map,
        slot_to_sec=slot_to_sec,
        add_finding=add_finding,
        mentor_fts_db=resolved_mentor_db,
        paper_cards_dir=resolved_cards_dir,
    )

    # --- Layer 3/4: Cross-Paper Claim Links (from claim_links.json; never merge claims) ---
    bib_to_node: dict[str, str] = {}
    for lc in claim_graph_raw:
        bib = str(lc.get("bibcode") or "").strip()
        if bib and bib not in bib_to_node:
            bib_to_node[bib] = f"LCL-{lc['claim_id']}"
    for paper in literature.papers:
        if paper.bibcode:
            bib_to_node[paper.bibcode] = f"LIT-{paper.bibkey}"

    for lk in claim_links_raw:
        lid = str(lk.get("link_id") or "")
        lk_status = str(lk.get("status", "draft")).strip()
        if lk_status not in ALLOWED_ENTRY_STATUSES:
            add_finding(
                "invalid_status",
                "FATAL",
                f"ClaimLink '{lid}' has invalid status '{lk_status}' (allowed: {sorted(ALLOWED_ENTRY_STATUSES)}).",
                node_id=lid,
                location="bank/claim_links.json",
            )
            continue
        rel = str(lk.get("relation") or "").strip().upper()
        if rel not in MENTOR_PAPER_RELATIONS:
            add_finding(
                "invalid_relation_type",
                "FATAL",
                f"ClaimLink '{lid}' uses disallowed relation '{lk.get('relation')}' (allowed: {sorted(MENTOR_PAPER_RELATIONS)}).",
                node_id=lid,
                location="bank/claim_links.json",
            )
            continue
        src_nid = bib_to_node.get(str(lk.get("src_bibcode") or "").strip())
        dst_nid = bib_to_node.get(str(lk.get("dst_bibcode") or "").strip())
        if src_nid and dst_nid:
            add_edge(
                src_nid,
                dst_nid,
                rel,
                {
                    "note": lk.get("note", ""),
                    "source_lines": lk.get("source_lines", ""),
                    "status": lk_status,
                },
            )

    # --- Layer 2: Banned Terms (unified 4-source redirect nodes) ---
    for idx, rule in enumerate(ban_rules, start=1):
        bid = f"BAN-{idx:03d}"
        add_node(
            bid,
            2,
            "BannedTerm",
            rule.term,
            None,
            rule.source,
            rule.to_public_dict(),
        )
        if rule.target_concept_id and rule.target_concept_id in nodes:
            rel = "AVOID_PHRASE_OF" if rule.source == "concept_ontology" else "BANNED_FOR"
            add_edge(bid, rule.target_concept_id, rel)

    # --- Explicit (:Symbol)-[:DEPENDS_ON]->(:Symbol) edges ---
    sym_dep_adj: dict[str, list[str]] = {sid: [] for sid in sym_id_set}

    def _add_sym_dep(child_sid: str, parent_sid: str, attrs: dict[str, Any] | None = None) -> None:
        if child_sid == parent_sid or child_sid not in sym_id_set or parent_sid not in sym_id_set:
            return
        add_edge(child_sid, parent_sid, "DEPENDS_ON", attrs)
        if parent_sid not in sym_dep_adj[child_sid]:
            sym_dep_adj[child_sid].append(parent_sid)

    def _resolve_sym_ref(ref: str) -> str | None:
        r = (ref or "").strip()
        if not r:
            return None
        if r in sym_id_set:
            return r
        if r in macro_to_sym:
            return macro_to_sym[r]
        return latex_to_sym.get(_norm_notation_sym(r))

    for sym in notation.symbols:
        for dep_ref in sym.depends_on:
            parent_sid = _resolve_sym_ref(dep_ref)
            if parent_sid:
                _add_sym_dep(sym.id, parent_sid, {"source": "notation_yaml"})

    # --- Layer 1: Live Equations from draft/*.tex ---
    registered_macros_set = set(macro_to_sym.keys())
    layer1_eqs = _extract_layer1_equations(root)
    eq_defined_syms: set[str] = set()
    for eq in layer1_eqs:
        lhs_sids: set[str] = set()
        rhs_sids: set[str] = set()
        missing_syms: list[str] = []

        for macro in eq.get("lhs_macros", []):
            if macro in macro_to_sym:
                lhs_sids.add(macro_to_sym[macro])
        for macro in eq.get("rhs_macros", []):
            if macro in macro_to_sym:
                rhs_sids.add(macro_to_sym[macro])

        lhs_raw = _extract_raw_equation_symbols(eq.get("lhs_blob", ""), registered_macros=registered_macros_set)
        rhs_raw = _extract_raw_equation_symbols(eq.get("rhs_blob", ""), registered_macros=registered_macros_set)
        for norm_tok, raw_tok in lhs_raw.items():
            sid = latex_to_sym.get(norm_tok)
            if sid:
                lhs_sids.add(sid)
            elif raw_tok not in missing_syms:
                missing_syms.append(raw_tok)
        for norm_tok, raw_tok in rhs_raw.items():
            sid = latex_to_sym.get(norm_tok)
            if sid:
                rhs_sids.add(sid)
            elif raw_tok not in missing_syms:
                missing_syms.append(raw_tok)

        # Fallback for expressions without '=' (only uses)
        if not lhs_raw and not rhs_raw:
            all_raw = _extract_raw_equation_symbols(eq["latex"], registered_macros=registered_macros_set)
            for norm_tok, raw_tok in all_raw.items():
                sid = latex_to_sym.get(norm_tok)
                if sid:
                    rhs_sids.add(sid)
                elif raw_tok not in missing_syms:
                    missing_syms.append(raw_tok)

        eq_payload = dict(eq)
        eq_payload["defines_symbols"] = sorted(lhs_sids)
        eq_payload["uses_symbols"] = sorted(rhs_sids)
        eq_payload["missing_symbols"] = missing_syms

        add_node(
            eq["node_id"],
            1,
            "Equation",
            eq["label"],
            eq["section_id"],
            eq["source_file"],
            eq_payload,
        )
        if f"SEC-{eq['section_id']}" in nodes:
            add_edge(eq["node_id"], f"SEC-{eq['section_id']}", "OWNED_BY")
        for sid in sorted(lhs_sids):
            add_edge(eq["node_id"], sid, "DEFINES")
            eq_defined_syms.add(sid)
        for sid in sorted(rhs_sids):
            add_edge(eq["node_id"], sid, "USES")
        for lhs_sid in sorted(lhs_sids):
            for rhs_sid in sorted(rhs_sids):
                _add_sym_dep(lhs_sid, rhs_sid, {"inferred_from": eq["node_id"]})
        for macro in eq["macros_used"]:
            if macro in macro_to_sym and macro_to_sym[macro] not in lhs_sids:
                add_edge(eq["node_id"], macro_to_sym[macro], "USES")
        for ref_lbl in eq["refs"]:
            if f"EQ-{ref_lbl}" in nodes:
                add_edge(eq["node_id"], f"EQ-{ref_lbl}", "DEPENDS_ON")

        for missing in missing_syms:
            add_finding(
                "missing_symbol",
                "MAJOR",
                f"Equation '{eq['label']}' uses symbol '{missing}' which is missing from paper_spec/notation.yaml.",
                node_id=eq["node_id"],
                section_id=eq["section_id"],
                location=eq["source_file"],
            )

    # Emit DEFINES from explicit Symbol.defined_by_eq if matching EQ node exists
    for sym in notation.symbols:
        if sym.defined_by_eq:
            eq_nid = sym.defined_by_eq if sym.defined_by_eq.startswith("EQ-") else f"EQ-{sym.defined_by_eq}"
            if eq_nid in nodes:
                add_edge(eq_nid, sym.id, "DEFINES")
                eq_defined_syms.add(sym.id)

    # --- Notation Invariant B: Dangling derived symbols (only enforced when draft equations exist) ---
    if layer1_eqs:
        for sym in notation.symbols:
            if sym.role == "derived" and not sym.defined_by_eq and sym.id not in eq_defined_syms:
                add_finding(
                    "dangling_derived_symbol",
                    "MAJOR",
                    f"Derived symbol {sym.id} ('{sym.latex}') has no defining equation (not on any Equation LHS and defined_by_eq is empty).",
                    node_id=sym.id,
                    section_id=sym.owner_section,
                    location="paper_spec/notation.yaml",
                )

    # --- Notation Invariant C: Circular notation dependencies ---
    color: dict[str, int] = {}  # 0/absent=unvisited, 1=visiting, 2=done
    reported_cycles: set[tuple[str, ...]] = set()

    def _dfs_cycle(u: str, path: list[str]) -> None:
        color[u] = 1
        for v in sym_dep_adj.get(u, []):
            st = color.get(v, 0)
            if st == 1:
                idx = path.index(v)
                cyc = tuple(path[idx:] + [v])
                canon = tuple(sorted(set(cyc[:-1])))
                if canon not in reported_cycles:
                    reported_cycles.add(canon)
                    add_finding(
                        "circular_notation",
                        "FATAL",
                        f"Circular symbol dependency detected: {' -> '.join(cyc)}",
                        node_id=v,
                        section_id=nodes[v][3] if v in nodes else None,
                        location="paper_spec/notation.yaml",
                    )
            elif st == 0:
                _dfs_cycle(v, path + [v])
        color[u] = 2

    for sid in sorted(sym_id_set):
        if color.get(sid, 0) == 0:
            _dfs_cycle(sid, [sid])

    # --- Invariant 1: Concept Disjointness across symbols ---
    for cid, cdata in concept_map.items():
        syms_a = concept_to_syms.get(cid, [])
        if not syms_a:
            continue
        for dis_id in cdata.get("disjoint_from", []) or []:
            syms_b = concept_to_syms.get(dis_id, [])
            if not syms_b:
                continue
            for sa in syms_a:
                for sb in syms_b:
                    na = nodes[sa][5]
                    nb = nodes[sb][5]
                    if na["latex"].strip() == nb["latex"].strip() or na["macro"] == nb["macro"]:
                        add_finding(
                            "disjointness",
                            "FATAL",
                            f"Disjoint concepts '{cid}' and '{dis_id}' share symbol '{na['latex']}' / macro '{na['macro']}'.",
                            node_id=sa,
                            section_id=na["owner_section"],
                            location="paper_spec/notation.yaml",
                        )

    # --- Invariant 4: Scan repo against unified 4-source banned rules ---
    ban_hits = scan_repo(root, ban_rules, include_briefs=False)
    for hit in ban_hits:
        add_finding(
            "banned_term",
            hit.severity,
            f"Banned term '{hit.matched}' (rule '{hit.term}', source={hit.source}) -> replace with: {hit.replacement}",
            node_id=hit.target_concept_id,
            section_id=None,
            location=f"{hit.file}:{hit.line}",
        )

    # --- Write nodes, edges, findings to SQLite ---
    db_file = _db_path(root)
    conn = _connect(db_file)
    try:
        _init_schema(conn)
        conn.executemany(
            "INSERT OR REPLACE INTO nodes (node_id, layer, kind, label, owner_sec, source_file, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (nid, layer, kind, label, owner, src, json.dumps(payload, ensure_ascii=False))
                for nid, (layer, kind, label, owner, src, payload) in nodes.items()
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO edges (edge_id, src_id, dst_id, rel_type, weight, attrs_json) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (eid, s, d, rel, w, json.dumps(attrs, ensure_ascii=False))
                for eid, (s, d, rel, w, attrs) in edges.items()
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO audit_findings (finding_id, node_id, section_id, gate_name, severity, message, location) VALUES (?, ?, ?, ?, ?, ?, ?)",
            findings,
        )
        conn.commit()

        # Materialize k-hop subgraph slices for all declared sections
        combined_hash = hashlib.sha256(
            "|".join(etags[k] for k in sorted(etags)).encode("utf-8")
        ).hexdigest()
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        for sec in storyline.sections:
            pkt = _build_section_packet(conn, sec.id, specs, ban_rules, hops=2, view="writing")
            conn.execute(
                "INSERT OR REPLACE INTO section_slices (section_id, spec_hash, subgraph_json, updated_at) VALUES (?, ?, ?, ?)",
                (sec.id, combined_hash, json.dumps(pkt, ensure_ascii=False), now_iso),
            )
        conn.commit()
    finally:
        conn.close()

    fatal_count = sum(1 for f in findings if f[4] == "FATAL")
    major_count = sum(1 for f in findings if f[4] == "MAJOR")
    minor_count = sum(1 for f in findings if f[4] == "MINOR")
    return {
        "repo": str(root),
        "db_path": str(db_file),
        "spec_hash": combined_hash,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "findings_summary": {
            "FATAL": fatal_count,
            "MAJOR": major_count,
            "MINOR": minor_count,
            "total": len(findings),
        },
        "findings": [
            {
                "id": f[0],
                "node_id": f[1],
                "section_id": f[2],
                "gate_name": f[3],
                "severity": f[4],
                "message": f[5],
                "location": f[6],
            }
            for f in findings
        ],
        "derived_artifacts": derived,
    }


def _bfs_neighborhood(
    conn: sqlite3.Connection,
    seed_ids: list[str],
    hops: int,
) -> tuple[set[str], list[dict[str, Any]]]:
    visited: set[str] = set(seed_ids)
    frontier: deque[tuple[str, int]] = deque((nid, 0) for nid in seed_ids)
    all_edges: list[dict[str, Any]] = []
    seen_edges: set[str] = set()

    while frontier:
        cur, depth = frontier.popleft()
        if depth >= hops:
            continue
        rows = conn.execute(
            "SELECT * FROM edges WHERE src_id = ? OR dst_id = ?",
            (cur, cur),
        ).fetchall()
        for r in rows:
            eid = r["edge_id"]
            if eid not in seen_edges:
                seen_edges.add(eid)
                all_edges.append(
                    {
                        "edge_id": eid,
                        "src_id": r["src_id"],
                        "dst_id": r["dst_id"],
                        "rel_type": r["rel_type"],
                        "attrs": json.loads(r["attrs_json"]),
                    }
                )
            nxt = r["dst_id"] if r["src_id"] == cur else r["src_id"]
            if nxt not in visited:
                visited.add(nxt)
                frontier.append((nxt, depth + 1))
    return visited, all_edges


def _build_section_packet(
    conn: sqlite3.Connection,
    section_id: str,
    specs: dict[str, Any],
    ban_rules: list[CompiledBanRule],
    hops: int = 2,
    view: Literal["writing", "plotting", "code"] = "writing",
) -> dict[str, Any]:
    storyline: StorylineSpec = specs["storyline"]
    claims: ClaimsSpec = specs["claims"]
    notation: NotationSpec = specs["notation"]
    figures: FiguresSpec = specs["figures"]
    literature: LiteratureSpec = specs["literature"]

    sec_node_id = f"SEC-{section_id}"
    seed_ids = [sec_node_id]

    owned_claims = [c for c in claims.claims if c.owner_section == section_id]
    ref_claims = [c for c in claims.claims if section_id in c.reference_only_sections]
    for c in owned_claims:
        seed_ids.append(c.id)

    owned_assumptions = [
        a
        for a in claims.assumptions
        if section_id in {a.declared_in, a.tested_in, a.caveated_in}
    ]
    for a in owned_assumptions:
        seed_ids.append(a.id)

    owned_figs = [f for f in figures.figures if f.owner_section == section_id]
    for f in owned_figs:
        seed_ids.append(f.id)

    slot_map = {
        "intro": {"intro_stasis", "intro_tension"},
        "data_methods": {"methods_dependency"},
        "discussion": {"discussion_comparison"},
    }
    allowed_slots = slot_map.get(section_id, set())
    scoped_lit = [p for p in literature.papers if p.section_slot in allowed_slots]
    for p in scoped_lit:
        seed_ids.append(f"LIT-{p.bibkey}")

    neighborhood_ids, neighborhood_edges = _bfs_neighborhood(conn, seed_ids, hops=hops)

    # Pull Concept & SimNode & LitClaim details from graph
    concepts_out: list[dict[str, Any]] = []
    sims_out: list[dict[str, Any]] = []
    lit_cautions: list[dict[str, Any]] = []
    banned_redirects: list[dict[str, Any]] = []

    if neighborhood_ids:
        placeholders = ",".join("?" for _ in neighborhood_ids)
        rows = conn.execute(
            f"SELECT * FROM nodes WHERE node_id IN ({placeholders})",
            tuple(neighborhood_ids),
        ).fetchall()
        for r in rows:
            payload = json.loads(r["payload_json"])
            kind = r["kind"]
            if kind == "Concept":
                if payload.get("status", "approved") not in {"verified", "approved"}:
                    continue
                entry = {
                    "id": payload.get("id", r["node_id"]),
                    "plain_phrase": payload.get("plain_phrase", r["label"]),
                    "plain_definition": payload.get("plain_definition", ""),
                    "disjoint_from": payload.get("disjoint_from", []),
                    "avoid_phrases": payload.get("avoid_phrases", []),
                }
                if view == "plotting":
                    entry["axis_label"] = payload.get("axis_label", "")
                    entry["plot_scale"] = payload.get("plot_scale", "")
                elif view == "code":
                    entry["code_name"] = payload.get("code_name", "")
                    entry["h_scaling"] = payload.get("h_scaling", "")
                concepts_out.append(entry)
            elif kind == "SimNode":
                sims_out.append(
                    {
                        "id": payload.get("id", r["node_id"]),
                        "status": payload.get("status", ""),
                        "superseded_by": payload.get("superseded_by", ""),
                        "valid_regimes": payload.get("valid_regimes", []),
                        "known_artifacts": payload.get("known_artifacts", []),
                    }
                )
            elif kind == "LitClaim":
                if payload.get("status", "approved") not in {"verified", "approved"}:
                    continue
                lit_cautions.append(
                    {
                        "claim_id": payload.get("claim_id"),
                        "paper_key": payload.get("paper_key"),
                        "regime": payload.get("regime"),
                        "caution_note": payload.get("caution_note"),
                    }
                )

    concept_id_set = {c["id"] for c in concepts_out}
    for rule in ban_rules:
        if rule.source == "paper_local" or (
            rule.target_concept_id and rule.target_concept_id in concept_id_set
        ):
            banned_redirects.append(
                {
                    "term": rule.term,
                    "severity": rule.severity,
                    "source": rule.source,
                    "replacement": rule.replacement,
                    "target_concept_id": rule.target_concept_id,
                }
            )

    code_to_tex = {
        cv: sym.latex
        for sym in notation.symbols
        for cv in sym.code_vars
    }
    sec_meta = next((s.model_dump() for s in storyline.sections if s.id == section_id), {})

    return {
        "section_id": section_id,
        "view": view,
        "hops": hops,
        "section_meta": sec_meta,
        "conventions": storyline.conventions.model_dump(),
        "argument_arc": storyline.argument_arc.model_dump(),
        "owned_claims": [c.model_dump() for c in owned_claims],
        "reference_only_claim_pointers": [
            {"id": c.id, "owner_section": c.owner_section, "pointer": c.physical_meaning}
            for c in ref_claims
        ],
        "assumptions_in_scope": [a.model_dump() for a in owned_assumptions],
        "active_symbols": [s.model_dump() for s in notation.symbols],
        "code_var_to_latex": code_to_tex,
        "concepts": concepts_out,
        "simulations": sims_out,
        "owned_figures": [f.model_dump() for f in owned_figs],
        "scoped_literature": [p.model_dump() for p in scoped_lit],
        "regime_cautions": lit_cautions,
        "banned_redirects": banned_redirects,
        "subgraph_node_ids": sorted(neighborhood_ids),
        "subgraph_edge_ids": [e["edge_id"] for e in neighborhood_edges],
    }


def subgraph_for_section(
    repo_path: str | Path,
    section_id: str,
    hops: int = 2,
    view: Literal["writing", "plotting", "code"] = "writing",
    bank_dir: Path | None = None,
    global_banned_path: Path | None = None,
) -> dict[str, Any]:
    """Return the strictly scoped k-hop subgraph packet for a single section function."""
    root = Path(repo_path).expanduser().resolve()
    db_file = _db_path(root)
    if not db_file.is_file():
        compile_paper_graph(
            root,
            bank_dir=bank_dir,
            global_banned_path=global_banned_path,
            sync_global=False,
            export_artifacts=False,
        )
    specs, _, _ = load_all_specs(root)
    banned_spec: BannedTermsSpec = specs["banned_terms"]  # type: ignore[assignment]
    ban_rules = compile_ban_rules(
        banned_spec,
        global_path=global_banned_path or DEFAULT_GLOBAL_BANNED_PATH,
        bank_dir=bank_dir or DEFAULT_BANK_DIR,
    )
    conn = _connect(db_file)
    try:
        return _build_section_packet(conn, section_id, specs, ban_rules, hops=hops, view=view)
    finally:
        conn.close()


def audit_paper_graph(
    repo_path: str | Path,
    bank_dir: Path | None = None,
    global_banned_path: Path | None = None,
    mentor_fts_db: Path | None = None,
    paper_cards_dir: Path | None = None,
) -> dict[str, Any]:
    """Recompile and return deterministic invariant audit findings."""
    res = compile_paper_graph(
        repo_path,
        bank_dir=bank_dir,
        global_banned_path=global_banned_path,
        sync_global=False,
        export_artifacts=False,
        mentor_fts_db=mentor_fts_db,
        paper_cards_dir=paper_cards_dir,
    )
    return {
        "repo": res["repo"],
        "spec_hash": res["spec_hash"],
        "node_count": res["node_count"],
        "edge_count": res["edge_count"],
        "findings_summary": res["findings_summary"],
        "findings": res["findings"],
    }


def to_cytoscape_json(repo_path: str | Path) -> dict[str, Any]:
    """Return Cytoscape.js nodes, edges, stats, and audit findings from paper_graph.db."""
    root = Path(repo_path).expanduser().resolve()
    db_file = _db_path(root)
    if not db_file.is_file():
        compile_paper_graph(root, export_artifacts=False)

    conn = _connect(db_file)
    try:
        node_rows = conn.execute("SELECT * FROM nodes").fetchall()
        edge_rows = conn.execute("SELECT * FROM edges").fetchall()
        finding_rows = conn.execute("SELECT * FROM audit_findings").fetchall()

        # Filter graph canvas to active paper nodes + directly connected Layer 3/4 nodes
        # so the GUI isn't cluttered by unconnected bank entries or 50+ global ban nodes.
        active_ids: set[str] = {
            r["node_id"]
            for r in node_rows
            if r["layer"] in {1, 2, 4}
        }
        all_edges = [
            {
                "edge_id": r["edge_id"],
                "source": r["src_id"],
                "target": r["dst_id"],
                "rel_type": r["rel_type"],
                "attrs": json.loads(r["attrs_json"]),
            }
            for r in edge_rows
        ]
        # Pull in Layer-3 Concepts, SimNodes, LitClaims connected to active Layer 1/2/4 nodes
        paper_core_ids = {
            r["node_id"]
            for r in node_rows
            if r["kind"] in {"Claim", "Assumption", "Symbol", "Figure", "PriorPaper", "Equation", "Section"}
        }
        for e in all_edges:
            if e["source"] in paper_core_ids:
                active_ids.add(e["target"])
            if e["target"] in paper_core_ids:
                active_ids.add(e["source"])

        # Keep paper-local banned nodes + ontology/sim banned nodes connected to active concepts
        cy_nodes: list[dict[str, Any]] = []
        kept_ids: set[str] = set()
        for r in node_rows:
            nid = r["node_id"]
            payload = json.loads(r["payload_json"])
            if r["kind"] == "BannedTerm" and payload.get("source") != "paper_local":
                if not any(
                    e["source"] == nid and e["target"] in active_ids
                    for e in all_edges
                ):
                    continue
            if nid not in active_ids and r["kind"] != "BannedTerm":
                continue
            kept_ids.add(nid)
            cy_nodes.append(
                {
                    "data": {
                        "id": nid,
                        "label": r["label"],
                        "kind": r["kind"],
                        "layer": r["layer"],
                        "owner_sec": r["owner_sec"],
                        "source_file": r["source_file"],
                        "payload": payload,
                    }
                }
            )

        cy_edges = [
            {
                "data": {
                    "id": e["edge_id"],
                    "source": e["source"],
                    "target": e["target"],
                    "rel_type": e["rel_type"],
                    "attrs": e["attrs"],
                }
            }
            for e in all_edges
            if e["source"] in kept_ids and e["target"] in kept_ids
        ]

        findings = [
            {
                "id": f["finding_id"],
                "node_id": f["node_id"],
                "section_id": f["section_id"],
                "gate_name": f["gate_name"],
                "severity": f["severity"],
                "message": f["message"],
                "location": f["location"],
            }
            for f in finding_rows
        ]
        return {
            "nodes": cy_nodes,
            "edges": cy_edges,
            "findings": findings,
            "stats": {
                "total_db_nodes": len(node_rows),
                "total_db_edges": len(edge_rows),
                "canvas_nodes": len(cy_nodes),
                "canvas_edges": len(cy_edges),
            },
        }
    finally:
        conn.close()


def render_notation_table_markdown(
    repo_path: str | Path,
    *,
    section_id: str | None = None,
    auto_compile: bool = True,
) -> str:
    """Render a 4-column Markdown `### Notation` table directly from `paper_graph.db`."""
    root = Path(repo_path).expanduser().resolve()
    db_file = _db_path(root)
    if auto_compile and not db_file.is_file():
        compile_paper_graph(root, export_artifacts=False)
    if not db_file.is_file():
        raise FileNotFoundError(f"Compiled graph DB not found at {db_file}")

    conn = _connect(db_file)
    try:
        sym_rows = conn.execute(
            "SELECT node_id, label, owner_sec, payload_json FROM nodes WHERE kind='Symbol' ORDER BY rowid"
        ).fetchall()
        eq_rows = conn.execute(
            "SELECT node_id, label, owner_sec FROM nodes WHERE kind='Equation'"
        ).fetchall()
        edge_rows = conn.execute(
            "SELECT src_id, dst_id, rel_type FROM edges WHERE rel_type IN ('DEFINES', 'USES', 'DEPENDS_ON')"
        ).fetchall()
    finally:
        conn.close()

    sym_by_id: dict[str, dict[str, Any]] = {}
    for r in sym_rows:
        p = json.loads(r["payload_json"])
        p["node_id"] = r["node_id"]
        p["owner_sec"] = r["owner_sec"]
        sym_by_id[r["node_id"]] = p

    eq_label_by_id = {r["node_id"]: r["label"] for r in eq_rows}
    defines_by_sym: dict[str, list[str]] = {}
    deps_by_sym: dict[str, list[str]] = {}
    sec_eq_ids = {
        r["node_id"] for r in eq_rows if section_id is None or r["owner_sec"] == section_id
    }
    sec_sym_ids: set[str] = set()

    for e in edge_rows:
        src, dst, rel = e["src_id"], e["dst_id"], e["rel_type"]
        if rel == "DEFINES" and src in eq_label_by_id and dst in sym_by_id:
            defines_by_sym.setdefault(dst, [])
            if eq_label_by_id[src] not in defines_by_sym[dst]:
                defines_by_sym[dst].append(eq_label_by_id[src])
            if src in sec_eq_ids:
                sec_sym_ids.add(dst)
        elif rel == "USES" and src in sec_eq_ids and dst in sym_by_id:
            sec_sym_ids.add(dst)
        elif rel == "DEPENDS_ON" and src in sym_by_id and dst in sym_by_id:
            deps_by_sym.setdefault(src, [])
            if dst not in deps_by_sym[src]:
                deps_by_sym[src].append(dst)

    if section_id is None:
        ordered_sids = list(sym_by_id.keys())
    else:
        # Include section-owned/referenced symbols plus their direct dependencies
        expanded = set(sec_sym_ids)
        for sid, payload in sym_by_id.items():
            if payload.get("owner_sec") == section_id:
                expanded.add(sid)
        for sid in list(expanded):
            expanded.update(deps_by_sym.get(sid, []))
        ordered_sids = [sid for sid in sym_by_id if sid in expanded]

    lines = [
        "### Notation",
        "",
        "| Symbol | Description | Defining Equation / Units | Depends On |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for sid in ordered_sids:
        p = sym_by_id[sid]
        latex = str(p.get("latex", "")).strip()
        sym_cell = latex if (latex.startswith("$") and latex.endswith("$")) else f"${latex}$"
        desc = str(p.get("physical_meaning") or p.get("concept") or "").strip().replace("|", "\\|")
        units = str(p.get("units") or "dimensionless").strip()
        def_eqs = defines_by_sym.get(sid, [])
        if p.get("defined_by_eq") and p["defined_by_eq"] not in def_eqs:
            def_eqs.append(str(p["defined_by_eq"]))
        role = str(p.get("role") or "derived")
        if def_eqs:
            eq_part = f"Eq. ({', '.join(def_eqs)}); {units}"
        elif role == "primitive":
            eq_part = f"Primitive input; {units}"
        elif role == "parameter":
            eq_part = f"Model parameter; {units}"
        else:
            eq_part = units
        dep_sids = deps_by_sym.get(sid, [])
        dep_cells = []
        for dsid in dep_sids:
            dltx = str(sym_by_id[dsid].get("latex", "")).strip()
            if dltx:
                dep_cells.append(dltx if (dltx.startswith("$") and dltx.endswith("$")) else f"${dltx}$")
        dep_col = ", ".join(dep_cells) if dep_cells else "—"
        lines.append(f"| {sym_cell} | {desc} | {eq_part} | {dep_col} |")
    return "\n".join(lines) + "\n"
