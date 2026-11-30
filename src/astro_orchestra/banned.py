"""Unified 4-source banned-terms compiler, scanner, regex sandbox, and global registry sync."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from .schemas import BannedTermEntry, BannedTermsSpec
from .store import atomic_write_text

DEFAULT_GLOBAL_BANNED_PATH = Path("~/.config/astro-math-reviewer/banned_words.yaml").expanduser()
DEFAULT_BANK_DIR = Path(
    os.environ.get(
        "ASTRO_ORCHESTRA_BANK_DIR",
        str(Path.home() / ".astro-orchestra/bank"),
    )
).expanduser()


@dataclass(frozen=True)
class CompiledBanRule:
    term: str
    kind: str
    scope: str
    severity: str
    source: str
    case_sensitive: bool
    pattern_str: str
    replacement: str
    reason: str
    target_concept_id: str | None
    regex: re.Pattern[str]

    def to_public_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("regex", None)
        return d


@dataclass(frozen=True)
class BanHit:
    file: str
    line: int
    term: str
    matched: str
    source: str
    severity: str
    replacement: str
    reason: str
    target_concept_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compile_pattern(
    term: str,
    regex_override: str | None,
    case_sensitive: bool,
    kind: str,
) -> tuple[str, re.Pattern[str]]:
    flags = 0 if case_sensitive else re.IGNORECASE
    if regex_override and regex_override.strip():
        pat_str = regex_override.strip()
        try:
            return pat_str, re.compile(pat_str, flags)
        except re.error:
            pass

    escaped = re.escape(term.strip())
    if kind == "symbol_rule" or re.search(r"[\\{}_^$]", term):
        pat_str = rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])"
    else:
        pat_str = rf"\b{escaped}\b"
    return pat_str, re.compile(pat_str, flags)


def load_global_banned_words(
    global_path: Path | None = None,
) -> list[dict[str, Any]]:
    path = (global_path or DEFAULT_GLOBAL_BANNED_PATH).expanduser()
    if not path.is_file():
        return []
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = loaded.get("banned_words", [])
    return items if isinstance(items, list) else []


def sync_global_banned_terms(
    entries: list[BannedTermEntry],
    global_path: Path | None = None,
) -> list[str]:
    """Upsert sync_to_global=True entries into global banned_words.yaml without dropping existing entries."""
    to_sync = [e for e in entries if e.sync_to_global]
    if not to_sync:
        return []

    path = (global_path or DEFAULT_GLOBAL_BANNED_PATH).expanduser()
    header = (
        "# Johnny's Persistent Banned Words & AI-Slop Registry (astro-math-reviewer)\n"
        "# Merged automatically with built-in AI-metaphor, AI-slop, and stats-jargon bans.\n"
        "# Add or edit entries here anytime, or via MCP `manage_banned_words` / `astro-math-review ban`.\n\n"
    )
    if path.is_file():
        raw = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw) or {}
    else:
        data = {"version": 1, "banned_words": []}

    existing: list[dict[str, Any]] = list(data.get("banned_words") or [])
    by_word: dict[tuple[str, bool], int] = {
        (str(item.get("word", "")), bool(item.get("case_sensitive", False))): idx
        for idx, item in enumerate(existing)
    }

    today = dt.date.today().isoformat()
    synced_terms: list[str] = []
    for entry in to_sync:
        category = (
            "symbol_rule"
            if entry.kind == "symbol_rule"
            else "ai_metaphor_and_jargon"
            if entry.kind in {"prose_phrase", "heading_phrase"}
            else "user_custom"
        )
        record: dict[str, Any] = {
            "word": entry.term,
            "replacement": entry.replacement or "(remove or replace with physical term)",
            "category": category,
            "severity": entry.severity,
            "reason": entry.reason or "Synced from AstroOrchestra paper_spec/banned_terms.yaml.",
            "case_sensitive": bool(entry.case_sensitive),
            "added_date": today,
        }
        if entry.regex_override:
            record["regex_override"] = entry.regex_override

        key = (entry.term, bool(entry.case_sensitive))
        if key in by_word:
            idx = by_word[key]
            record["added_date"] = existing[idx].get("added_date", today)
            existing[idx] = record
        else:
            by_word[key] = len(existing)
            existing.append(record)
        synced_terms.append(entry.term)

    data["version"] = data.get("version", 1)
    data["banned_words"] = existing
    dumped = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)
    atomic_write_text(path, f"{header}{dumped}")
    return synced_terms


def compile_ban_rules(
    spec: BannedTermsSpec,
    global_path: Path | None = None,
    bank_dir: Path | None = None,
) -> list[CompiledBanRule]:
    """Compile unified ban rules from all 4 configured sources."""
    rules: list[CompiledBanRule] = []
    seen: set[tuple[str, str, bool]] = set()
    resolved_bank = bank_dir or DEFAULT_BANK_DIR

    # 1. Paper-local entries (highest precedence)
    for entry in spec.entries:
        pat_str, regex = _compile_pattern(
            entry.term, entry.regex_override, entry.case_sensitive, entry.kind
        )
        dedup_key = (entry.term, pat_str, entry.case_sensitive)
        seen.add(dedup_key)
        rules.append(
            CompiledBanRule(
                term=entry.term,
                kind=entry.kind,
                scope=entry.scope,
                severity=entry.severity,
                source="paper_local",
                case_sensitive=entry.case_sensitive,
                pattern_str=pat_str,
                replacement=entry.replacement,
                reason=entry.reason,
                target_concept_id=entry.target_concept_id,
                regex=regex,
            )
        )

    # 2. Global registry (~/.config/astro-math-reviewer/banned_words.yaml)
    g_path = (
        Path(spec.inherit_sources.global_registry).expanduser()
        if global_path is None and spec.inherit_sources.global_registry
        else global_path
    )
    if g_path is not None:
        for item in load_global_banned_words(g_path):
            word = str(item.get("word", "")).strip()
            if not word:
                continue
            cs = bool(item.get("case_sensitive", False))
            kind = "symbol_rule" if item.get("category") == "symbol_rule" else "prose_phrase"
            # Global symbol_rule on single-letter M is handled by specialized math linter;
            # keep regex_override if supplied, otherwise avoid noisy plain-prose hits on 'M'.
            regex_override = item.get("regex_override")
            if word == "M" and not regex_override:
                regex_override = r"(?<![A-Za-z0-9_\\])M(?:\s*=\s*\\text|_\{?\\mathrm\{model\}\}?|_0\b|_\{0\})"
            pat_str, regex = _compile_pattern(word, regex_override, cs, kind)
            dedup_key = (word, pat_str, cs)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            rules.append(
                CompiledBanRule(
                    term=word,
                    kind=kind,
                    scope="global",
                    severity=str(item.get("severity", "MAJOR")),
                    source="global_registry",
                    case_sensitive=cs,
                    pattern_str=pat_str,
                    replacement=str(item.get("replacement", "")),
                    reason=str(item.get("reason", "")),
                    target_concept_id=None,
                    regex=regex,
                )
            )

    # 3. Concept Ontology avoid_phrases
    ontology_path = resolved_bank / "concept_ontology.json"
    if spec.inherit_sources.concept_avoid_phrases and ontology_path.is_file():
        concepts = json.loads(ontology_path.read_text(encoding="utf-8"))
        for c in concepts:
            cid = c.get("id", "")
            plain = c.get("plain_phrase", "")
            for phrase in c.get("avoid_phrases", []) or []:
                phrase = str(phrase).strip()
                if not phrase:
                    continue
                pat_str, regex = _compile_pattern(phrase, None, False, "prose_phrase")
                dedup_key = (phrase, pat_str, False)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                rules.append(
                    CompiledBanRule(
                        term=phrase,
                        kind="prose_phrase",
                        scope="ontology",
                        severity="MAJOR",
                        source="concept_ontology",
                        case_sensitive=False,
                        pattern_str=pat_str,
                        replacement=plain,
                        reason=f"Concept Ontology avoid-phrase for '{cid}'.",
                        target_concept_id=cid,
                        regex=regex,
                    )
                )

    # 4. Simulation Taxonomy superseded detect_patterns
    sim_path = resolved_bank / "simulation_taxonomy.json"
    if spec.inherit_sources.sim_superseded_patterns and sim_path.is_file():
        sims = json.loads(sim_path.read_text(encoding="utf-8"))
        for s in sims:
            if s.get("status") not in {"superseded", "deprecated"}:
                continue
            sid = s.get("id", "")
            rep = s.get("superseded_by", "") or "canonical Buzzard-GV / DES configuration"
            for pat in s.get("detect_patterns", []) or []:
                pat = str(pat).strip()
                if not pat:
                    continue
                pat_str, regex = _compile_pattern(pat, None, False, "code_tag")
                dedup_key = (pat, pat_str, False)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                rules.append(
                    CompiledBanRule(
                        term=pat,
                        kind="code_tag",
                        scope="sim_taxonomy",
                        severity="MAJOR",
                        source="simulation_taxonomy",
                        case_sensitive=False,
                        pattern_str=pat_str,
                        replacement=rep,
                        reason=f"Superseded/deprecated simulation or config pattern ({sid}).",
                        target_concept_id=None,
                        regex=regex,
                    )
                )

    return rules


def scan_text(
    text: str,
    rules: list[CompiledBanRule],
    file_label: str = "<text>",
    include_kinds: set[str] | None = None,
) -> list[BanHit]:
    """Scan text line-by-line against compiled ban rules (<5 ms)."""
    hits: list[BanHit] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("%"):
            continue
        for rule in rules:
            if include_kinds is not None and rule.kind not in include_kinds:
                continue
            for m in rule.regex.finditer(line):
                hits.append(
                    BanHit(
                        file=file_label,
                        line=lineno,
                        term=rule.term,
                        matched=m.group(0),
                        source=rule.source,
                        severity=rule.severity,
                        replacement=rule.replacement,
                        reason=rule.reason,
                        target_concept_id=rule.target_concept_id,
                    )
                )
    return hits


def scan_repo(
    repo_path: str | Path,
    rules: list[CompiledBanRule],
    include_briefs: bool = False,
) -> list[BanHit]:
    """Scan draft/**/*.tex, paper_spec/figures.yaml headers/takeaways, and optionally briefs/*.md."""
    root = Path(repo_path).expanduser().resolve()
    hits: list[BanHit] = []

    draft_dir = root / "draft"
    if draft_dir.is_dir():
        for tex_path in sorted(draft_dir.rglob("*.tex")):
            if tex_path.name == "notation_macros.tex":
                continue
            rel = str(tex_path.relative_to(root))
            hits.extend(scan_text(tex_path.read_text(encoding="utf-8", errors="ignore"), rules, rel))

    figs_yaml = root / "paper_spec" / "figures.yaml"
    if figs_yaml.is_file():
        data = yaml.safe_load(figs_yaml.read_text(encoding="utf-8")) or {}
        for idx, fig in enumerate(data.get("figures", []) or [], start=1):
            header = str(fig.get("dataset_header", ""))
            takeaway = str(fig.get("intended_takeaway", ""))
            fig_id = fig.get("id", f"FIG-{idx:02d}")
            hits.extend(scan_text(header, rules, f"paper_spec/figures.yaml:{fig_id}.dataset_header"))
            hits.extend(
                scan_text(takeaway, rules, f"paper_spec/figures.yaml:{fig_id}.intended_takeaway")
            )

    if include_briefs:
        briefs_dir = root / "briefs"
        if briefs_dir.is_dir():
            for md_path in sorted(briefs_dir.glob("*.md")):
                rel = str(md_path.relative_to(root))
                hits.extend(
                    scan_text(md_path.read_text(encoding="utf-8", errors="ignore"), rules, rel)
                )

    return hits


def test_regex(
    pattern: str,
    sample_text: str,
    case_sensitive: bool = False,
) -> dict[str, Any]:
    """Compile and evaluate a user regex against sample_text for the GUI Regex Sandbox."""
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        rx = re.compile(pattern, flags)
    except re.error as exc:
        return {"valid": False, "error": str(exc), "matches": []}

    matches: list[dict[str, Any]] = []
    for lineno, line in enumerate(sample_text.splitlines(), start=1):
        for m in rx.finditer(line):
            matches.append(
                {"line": lineno, "start": m.start(), "end": m.end(), "matched": m.group(0)}
            )
    return {"valid": True, "error": None, "matches": matches}
