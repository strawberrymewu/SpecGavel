"""Optional SpecGavel extension plugins (e.g., OpenAPI contract fuzzing)."""

from specgavel.plugins.fuzz_plugin import FuzzFinding, OpenApiFuzzPlugin

__all__ = ["FuzzFinding", "OpenApiFuzzPlugin"]
