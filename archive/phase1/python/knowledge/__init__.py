"""
Knowledge Network - Sprint 8-16
Scientific knowledge infrastructure with translation layer.
"""

from .api import ScientificKnowledgeAPI
from .claim_registry import (
    ClaimRegistry,
    ClaimStatus,
    EvidenceRegistry,
    HypothesisRegistry,
)
from .contracts import (
    GENEFORGE_CONSUMER,
    MEDICALIA_CONSUMER,
    NEURODIAGNOSES_CONSUMER,
    VADEMECUM_CONSUMER,
    DSLRegistry,
    KnowledgeConsumerContract,
    KnowledgeExchangeFormat,
    KnowledgeProducerContract,
)
from .contradiction_registry import (
    ContradictionRegistry,
)
from .evidence_combiner import (
    DiagnosticModelBuilder,
    EvidenceCombiner,
)
from .finding_registry import (
    FindingRegistry,
    KnowledgeDistillationEngine,
)
from .interop_layer import (
    FrameworkRegistry,
    MeasurementRegistry,
    SemanticUnitRegistry,
)
from .ontology import (
    CONCEPT_DEFINITIONS,
    CSO_VERSION,
    CSOConcept,
    OntologyManager,
    format_citation,
    format_hypothesis_citation,
    get_concept_definition,
    get_concept_uri,
    list_concepts,
    validate_claim_structure,
    validate_hypothesis_structure,
)
from .ontology_plan_engine import (
    AxiomType,
    OntologicalAxiom,
    OntologyBlastRadiusReport,
    OntologyPlanEngine,
    OntologyState,
    OntologyTransaction,
    PlanSafetyVerdict,
)
from .question_registry import (
    QuestionRegistry,
)
from .researcher_registry import (
    ConsensusEngine,
    InstitutionRegistry,
    ResearcherRegistry,
)
from .translation_layer import (
    ConceptRegistry,
    ConversionRegistry,
    ScientificTranslationEngine,
)
from .trust_framework import (
    ClaimTrustFramework,
    KnowledgeHierarchy,
    TrustScore,
)

__all__ = [
    # Knowledge Assets (Universal)
    "ClaimRegistry",
    "ClaimStatus",
    "HypothesisRegistry",
    "EvidenceRegistry",
    "FindingRegistry",
    "QuestionRegistry",
    "ContradictionRegistry",

    # Ontology
    "CSOConcept",
    "CSO_VERSION",
    "CONCEPT_DEFINITIONS",
    "get_concept_uri",
    "get_concept_definition",
    "list_concepts",
    "validate_claim_structure",
    "validate_hypothesis_structure",
    "format_citation",
    "format_hypothesis_citation",
    "OntologyManager",

    # Trust Framework
    "TrustScore",
    "ClaimTrustFramework",
    "KnowledgeHierarchy",

    # Researcher Identity
    "ResearcherRegistry",
    "InstitutionRegistry",
    "ConsensusEngine",

    # API
    "ScientificKnowledgeAPI",

    # Interoperability Layer
    "MeasurementRegistry",
    "FrameworkRegistry",
    "SemanticUnitRegistry",

    # Translation Layer
    "ConceptRegistry",
    "ConversionRegistry",
    "ScientificTranslationEngine",

    # Knowledge Distillation
    "KnowledgeDistillationEngine",

    # Knowledge Contracts (Sprint 16)
    "KnowledgeProducerContract",
    "KnowledgeConsumerContract",
    "KnowledgeExchangeFormat",
    "DSLRegistry",
    "NEURODIAGNOSES_CONSUMER",
    "MEDICALIA_CONSUMER",
    "GENEFORGE_CONSUMER",
    "VADEMECUM_CONSUMER",

    # Scientific Reasoning (Sprint 17)
    "EvidenceCombiner",
    "DiagnosticModelBuilder",

    # Ontology Infrastructure-as-Code (ADR-ONTOLOGY-035)
    "AxiomType",
    "PlanSafetyVerdict",
    "OntologicalAxiom",
    "OntologyBlastRadiusReport",
    "OntologyTransaction",
    "OntologyState",
    "OntologyPlanEngine",
]
