"""Pydantic v2 schemas for canonical paper_spec/*.yaml editorial contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


SectionId = Literal[
    "intro",
    "data_methods",
    "theory",
    "results",
    "discussion",
    "conclusions",
    "abstract",
    "appendix",
]

EntryStatus = Literal["draft", "verified", "approved"]

ALLOWED_ENTRY_STATUSES: frozenset[str] = frozenset({"draft", "verified", "approved"})

ALLOWED_CONCEPT_RELATIONS: frozenset[str] = frozenset(
    {
        "is_a",
        "part_of",
        "causes",
        "biases",
        "mitigates",
        "measures",
        "predicts",
        "calibrates",
        "correlates_with",
    }
)

ALLOWED_CLAIM_RELATIONS: frozenset[str] = frozenset(
    {"measures", "models", "calibrates", "quantifies", "forecasts"}
)

MENTOR_PAPER_RELATIONS: frozenset[str] = frozenset(
    {
        "USES_METHOD",
        "EXTENDS_MODEL",
        "VALIDATES_RESULT",
        "MOTIVATED_BY",
        "IDENTIFIES_LIMITATION",
        "CALIBRATES",
        "RELAXES_ASSUMPTION",
        "DISAGREES_WITH",
    }
)


class ManuscriptMeta(BaseModel):
    model_config = ConfigDict(extra="allow")
    title: str = Field(..., min_length=3)
    short_title: str = Field(..., min_length=3)
    journal: str = "ApJ"
    template: str = "aastex7"


class ConventionsSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    units: dict[str, str] = Field(default_factory=dict)
    crossover_scale: str = ""
    cosmology_note: str = ""


class ArgumentArc(BaseModel):
    model_config = ConfigDict(extra="allow")
    stasis: str
    instability: str
    physical_cost: str
    resolution: str


class SectionPlanItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: SectionId
    fn: str
    wave: int = Field(..., ge=0, le=5)
    word_budget: list[int] = Field(..., min_length=2, max_length=2)
    table_cap: int = Field(default=0, ge=0)
    locked_by_pi: bool = False


class StorylineSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = 1
    manuscript: ManuscriptMeta
    conventions: ConventionsSpec
    argument_arc: ArgumentArc
    sections: list[SectionPlanItem] = Field(..., min_length=1)


class AssumptionEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(..., pattern=r"^ASM-[A-Za-z0-9_-]+$")
    statement: str = Field(..., min_length=5)
    declared_in: SectionId
    tested_in: SectionId | None = None
    caveated_in: SectionId | None = None
    falsification_test: str = ""


class EvidenceRefs(BaseModel):
    model_config = ConfigDict(extra="allow")
    figures: list[str] = Field(default_factory=list)
    equations: list[str] = Field(default_factory=list)
    values_macros: list[str] = Field(default_factory=list)


class ClaimEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(..., pattern=r"^CL-[A-Za-z0-9_-]+$")
    owner_section: SectionId
    reference_only_sections: list[SectionId] = Field(default_factory=list)
    concept_ids: list[str] = Field(default_factory=list)
    statement: str = Field(..., min_length=5)
    physical_meaning: str = Field(..., min_length=5)
    evidence_refs: EvidenceRefs = Field(default_factory=EvidenceRefs)
    assumptions_required: list[str] = Field(default_factory=list)
    validity_regime: str = ""
    explicit_non_claims: str = ""


class ClaimsSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = 1
    assumptions: list[AssumptionEntry] = Field(default_factory=list)
    claims: list[ClaimEntry] = Field(default_factory=list)


class ReservedRule(BaseModel):
    model_config = ConfigDict(extra="allow")
    symbol: str
    rule: str


class SymbolEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(..., pattern=r"^SYM-[A-Za-z0-9_-]+$")
    concept_id: str = Field(..., min_length=2)
    concept: str = Field(..., min_length=2)
    latex: str = Field(..., min_length=1)
    macro: str = Field(..., pattern=r"^\\[A-Za-z][A-Za-z0-9]*$")
    units: str = "dimensionless"
    h_scaling: str = "h^0"
    owner_section: SectionId
    code_vars: list[str] = Field(default_factory=list)
    figure_label: str = ""
    physical_meaning: str = Field(..., min_length=3)
    field_alignment: Literal[
        "ALIGNED_WITH_FIELD",
        "VARIANT_OF_FIELD",
        "NEAR_COLLISION",
        "NOVEL_SYMBOL",
    ] = "ALIGNED_WITH_FIELD"
    superseded_aliases: list[str] = Field(default_factory=list)
    role: Literal["primitive", "derived", "parameter"] = "derived"
    depends_on: list[str] = Field(default_factory=list)
    defined_by_eq: str = ""


class NotationSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = 1
    reserved_global_rules: list[ReservedRule] = Field(default_factory=list)
    symbols: list[SymbolEntry] = Field(default_factory=list)


class InheritSources(BaseModel):
    model_config = ConfigDict(extra="allow")
    global_registry: str = "~/.config/astro-math-reviewer/banned_words.yaml"
    concept_avoid_phrases: bool = True
    sim_superseded_patterns: bool = True


class BannedTermEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    term: str = Field(..., min_length=1)
    kind: Literal[
        "prose_phrase",
        "symbol_rule",
        "code_tag",
        "figure_label",
        "heading_phrase",
    ] = "prose_phrase"
    scope: str = "paper_local"
    severity: Literal["FATAL", "MAJOR", "MINOR"] = "MAJOR"
    case_sensitive: bool = False
    regex_override: str | None = None
    target_concept_id: str | None = None
    replacement: str = ""
    reason: str = ""
    sync_to_global: bool = False


class BannedTermsSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = 1
    inherit_sources: InheritSources = Field(default_factory=InheritSources)
    entries: list[BannedTermEntry] = Field(default_factory=list)


class AxisSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    concept_id: str = ""
    label: str = ""


class FigureEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(..., pattern=r"^FIG-[A-Za-z0-9_-]+$")
    owner_section: SectionId = "results"
    layout: str = "1x2"
    shared_axis_exception: bool = False
    dataset_header: str = Field(..., min_length=2)
    x_axis: AxisSpec = Field(default_factory=AxisSpec)
    y_axis: AxisSpec = Field(default_factory=AxisSpec)
    sim_ids: list[str] = Field(default_factory=list)
    intended_takeaway: str = Field(..., min_length=5)
    script_path: str = ""
    artifact_path: str = ""
    phase1_grade_id: str | None = None
    phase2_status: Literal["PENDING", "PASS", "NEEDS_FIX"] = "PENDING"


class FiguresSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = 1
    figures: list[FigureEntry] = Field(default_factory=list)


class LiteratureEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    bibkey: str = Field(..., min_length=2)
    bibcode: str = ""
    priority: Literal["P0_MUST_CITE", "P1_GOOD_TO_CITE"] = "P0_MUST_CITE"
    section_slot: Literal[
        "intro_stasis",
        "intro_tension",
        "methods_dependency",
        "discussion_comparison",
    ] = "intro_tension"
    status: EntryStatus = "verified"
    verified_lines: str = ""
    what_they_established: str = Field(..., min_length=5)
    physical_boundary: str = Field(..., min_length=5)
    active_tension_link: list[str] = Field(default_factory=list)
    lit_claim_ids: list[str] = Field(default_factory=list)
    caution_note: str = ""
    notation_bridge: dict[str, str] = Field(default_factory=dict)


class LiteratureSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = 1
    papers: list[LiteratureEntry] = Field(default_factory=list)


SPEC_MODELS: dict[str, type[BaseModel]] = {
    "storyline": StorylineSpec,
    "claims": ClaimsSpec,
    "notation": NotationSpec,
    "banned_terms": BannedTermsSpec,
    "figures": FiguresSpec,
    "literature": LiteratureSpec,
}

SPEC_KEYS: tuple[str, ...] = tuple(SPEC_MODELS.keys())
