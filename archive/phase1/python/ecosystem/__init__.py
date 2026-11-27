"""
Ecosystem Architecture Layer - CoResearcher OS Sprint 6

This module provides the ecosystem infrastructure:
- Domain Pack Registry
- Capability Registry  
- Cross-Pack Dependency Engine
- Provenance Dashboard
- Research Project Container
"""

# Security tier: COMMUNITY — DO NOT MODIFY
# See python/_tiers.py for classification
SECURITY_TIER = "COMMUNITY"

from .capability_registry import (
    Capability,
    CapabilityRegistry,
)
from .dependency_engine import (
    PACK_DEPENDENCIES,
    DependencyEngine,
)
from .domain_pack_registry import (
    CLINICAL_EVIDENCE_PACK,
    GENE_FORGE_PACK,
    GENOMICS_PACK,
    MEDICALIA_PACK,
    NEURODIAGNOSES_PACK,
    DomainPackRegistry,
)
from .project_container import (
    PLASMA_PTAU217_PROJECT,
    ProjectManager,
    ResearchProject,
)
from .provenance_dashboard import (
    ProvenanceDashboard,
    ProvenanceStep,
    ProvenanceTree,
)

__all__ = [
    # Domain Pack Registry
    "DomainPackRegistry",
    "NEURODIAGNOSES_PACK",
    "GENOMICS_PACK",
    "CLINICAL_EVIDENCE_PACK",
    "GENE_FORGE_PACK",
    "MEDICALIA_PACK",

    # Capability Registry
    "CapabilityRegistry",
    "Capability",

    # Dependency Engine
    "DependencyEngine",
    "PACK_DEPENDENCIES",

    # Provenance Dashboard
    "ProvenanceDashboard",
    "ProvenanceStep",
    "ProvenanceTree",

    # Project Container
    "ResearchProject",
    "ProjectManager",
    "PLASMA_PTAU217_PROJECT",
]
