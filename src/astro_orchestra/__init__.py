"""AstroOrchestra: Graph-first modular astrophysics manuscript engine."""

from .classifier import (
    AxisBand,
    ClassificationResult,
    PromotionGate,
    Tier,
    classify_manuscript,
    classify_text,
)

__all__ = [
    "__version__",
    "AxisBand",
    "ClassificationResult",
    "PromotionGate",
    "Tier",
    "classify_manuscript",
    "classify_text",
]

__version__ = "0.1.0"
