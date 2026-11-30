# AstroOrchestra (Lite v0.1.0)

Graph-first modular astrophysics manuscript engine and **757-paper empirical manuscript classifier**.

AstroOrchestra treats a scientific paper like a typed, compiled dependency graph (`paper_spec/*.yaml` -> SQLite `paper_graph.db`) and evaluates compiled or draft manuscripts (`.tex`, `.md`, or `.pdf`) against empirical promotion ceilings calibrated across **757 published astrophysics papers**.

## Features

- **4-Layer Semantic Paper Graph (`compile`, `audit`, `slice`):**
  - Validates typed Pydantic v2 specs (`storyline`, `claims`, `notation`, `banned_terms`, `figures`, `literature`).
  - Enforces **4 hard invariants**: Concept Disjointness, 100% Assumption Conservation (`declared_in` -> `tested_in` / `caveated_in`), Exclusive Claim/Figure/Citation Ownership, and 4-Source Banned-Term Compliance.
  - Exports derived `draft/notation_macros.tex`, `.terminology.yaml`, Markdown Notation Tables, and per-section `k`-hop context packets.
- **757-Paper Empirical Manuscript Classifier (`classify`):**
  - Classifies manuscripts into **`TOP_TIER`**, **`MIDDLE_TIER`**, or **`FLAG`** with an empirical **`0–99.9` percentile**, per-axis bands (`PASS` / `POLISH` / `REWRITE`), and actionable promotion flags.
  - Zero external LLM API tokens required; runs deterministically on `.tex`, `.md`, or `.pdf` (optional `[pdf]` extra) and accepts optional external perplexity scores via `--ppl`.

### 757-Paper Rubric Thresholds

| Tier / Gate | Threshold / Rule | Notes |
| :--- | :--- | :--- |
| **`TOP_TIER`** | Composite `>= 87.5` (`p75+`), `0` hard flags | Publication-ready prose, abstract, and notation hygiene |
| **`MIDDLE_TIER`** | Composite `70.0–87.0` (`p15–p75`) | Solid core; may carry hard flags (`Gate=FLAG`) or polish items |
| **`FLAG`** | Composite `< 70.0` (`< p15`) or severe PPL `> 110` | Requires prose/structural revision before promotion |
| **Hard Ceilings** | `mean_words <= 27.5` · `runon>38w <= 17%` · `mega>55w <= 2%` · `symbol_soup >=4 <= 12%` · `math_tok/1k <= 18` · `eq_narr >= 60w` · `Abstract <= 250w, 0 eqs, 0 cites` | Plus unresolved `\TODO`/`\REF` and banned-term checks |

## Quickstart

```bash
pip install -e .
# Optional PDF support:
pip install -e ".[pdf]"

# 1. Compile and audit the bundled minimal paper example
astro-orchestra compile --repo examples/minimal_paper
astro-orchestra audit --repo examples/minimal_paper
astro-orchestra slice --repo examples/minimal_paper --section results --hops 2 --view writing

# 2. Classify a manuscript against the 757-paper rubric
astro-orchestra classify --file examples/minimal_paper/draft/main.tex --repo examples/minimal_paper
astro-orchestra classify --file path/to/paper.tex --json
```

Example output on `examples/minimal_paper/draft/main.tex`:

```text
Classification: TOP_TIER | Composite=97.3/100 | Percentile=99.1th | Gate=PASS
Axes: Prose=96.0 (PASS), Abstract=100.0 (PASS), Hygiene=98.0 (PASS)
Craft: mean_words=17.94w (cap 27.5), runon>38w=0.0% (cap 17.0%), mega=0.0% (0, cap 2.0%), soup=0.0% (cap 12.0%)
```

## Running Tests

```bash
python -m unittest discover -s tests -v
```

## Roadmap

This **Lite v0.1.0** release ships the pure-Python core engine and 757-paper classifier with zero Node/UI or external database dependencies. The interactive Studio GUI and MCP server integration will follow in the full release.

## License

MIT — see [LICENSE](LICENSE).
