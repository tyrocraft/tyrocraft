"""
ModelRegistry: model metadata and capability-based model selection.

This module provides a registry for storing and querying model metadata,
enabling intelligent model selection based on capabilities and requirements.

The registry stores models in the format produced by the ModelMetadataCurator
and supports querying based on model requirements from orchestration hints.

Example:
    >>> from agent_framework.core.model_registry import ModelRegistry
    >>> registry = ModelRegistry(db_path="./data/models.db")
    >>>
    >>> # Add a model to the registry
    >>> registry.add_model(curated_model_metadata)
    >>>
    >>> # Query models based on requirements
    >>> requirements = {
    ...     "required_capabilities": ["reasoning", "json_output"],
    ...     "reasoning_depth": "advanced",
    ...     "min_context_window": 8192
    ... }
    >>> top_models = registry.query_models(requirements, top_n=5)
"""

import logging
from datetime import UTC, datetime
from typing import Any, Dict, List, Literal, Optional, cast

from agent_framework.core.nosql_engine import open_store


def _utc_now_iso() -> str:
    """Current UTC time as a naive ISO string (the format stored so far).

    Replaces the deprecated datetime.utcnow() without changing stored values.
    """
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


logger = logging.getLogger(__name__)


class ModelRegistry:
    """
    Registry for storing and querying model metadata.

    The registry uses TinyDB for persistence and provides intelligent
    model matching based on capabilities and requirements.

    Args:
        db_path: Path to the TinyDB database file
        collection_name: Name of the collection to store models (default: "models")
        auto_create_dir: Automatically create parent directories if needed

    Example:
        >>> registry = ModelRegistry(db_path="./data/models.db")
        >>> registry.add_model(model_metadata)
        >>> models = registry.query_models(requirements, top_n=5)
    """

    COLLECTION_NAME = "models"

    # Capability score thresholds for matching
    CAPABILITY_THRESHOLD_REQUIRED = 0.6  # Required capabilities must meet this
    CAPABILITY_THRESHOLD_OPTIONAL = 0.5  # Optional capabilities bonus if met

    # Reasoning depth to score mapping
    REASONING_DEPTH_SCORES = {"basic": 0.4, "intermediate": 0.6, "advanced": 0.75, "expert": 0.9}

    # Capabilities the curator records as a performance characteristic, not as a score
    CAPABILITY_FLAGS = {
        "function_calling": "supports_function_calling",
        "tool_use": "supports_function_calling",
        "streaming": "supports_streaming",
    }

    def __init__(
        self,
        db_path: str = "./data/model_registry.db",
        collection_name: str = COLLECTION_NAME,
        auto_create_dir: bool = True,
    ):
        if not isinstance(db_path, str) or (isinstance(db_path, str) and len(db_path.strip()) == 0):
            raise AssertionError(f"Invalid db_path: {type(db_path)}. Must be non-empty str-type.")
        if not isinstance(collection_name, str) or (
            isinstance(collection_name, str) and len(collection_name.strip()) == 0
        ):
            raise AssertionError(
                f"Invalid collection_name: {type(collection_name)}. Must be non-empty str-type."
            )
        if not isinstance(auto_create_dir, bool):
            raise AssertionError(
                f"Invalid auto_create_dir: {type(auto_create_dir)}. Must be bool-type."
            )

        """Initialize the model registry."""
        self.db_path = db_path
        self.collection_name = collection_name
        self.engine = open_store(db_path, auto_create_dir=auto_create_dir)
        logger.info(f"Model registry initialized at {db_path}")

    def add_model(self, model_metadata: Dict[str, Any]) -> str:
        """
        Add a model to the registry.

        Args:
            model_metadata: Model metadata in the format from ModelMetadataCurator

        Returns:
            The document ID of the inserted model

        Raises:
            ValueError: If the model metadata is invalid or missing required fields
        """
        # Validate required fields
        required_fields = [
            "model_id",
            "basic_info",
            "capability_scores",
            "domain_tags",
            "performance_characteristics",
            "constraints",
        ]

        for field in required_fields:
            if field not in model_metadata:
                raise ValueError(f"Missing required field: {field}")

        # Check if model already exists
        existing = self.get_model(model_metadata["model_id"])
        if existing:
            logger.warning(f"Model {model_metadata['model_id']} already exists. Updating.")
            self.update_model(model_metadata["model_id"], model_metadata)
            return cast("str", model_metadata["model_id"])

        # Insert the model
        doc_id = self.engine.insert(self.collection_name, model_metadata)
        logger.info(f"Added model {model_metadata['model_id']} to registry")
        return doc_id

    def add_models(self, models: List[Dict[str, Any]]) -> List[str]:
        """
        Add multiple models to the registry.

        Args:
            models: List of model metadata dictionaries

        Returns:
            List of document IDs for the inserted models
        """
        doc_ids = []
        for model in models:
            doc_id = self.add_model(model)
            doc_ids.append(doc_id)
        return doc_ids

    def get_model(self, model_id: str) -> Optional[Dict[str, Any]]:
        """
        Get a model by its ID.

        Args:
            model_id: The unique model identifier

        Returns:
            The model metadata, or None if not found
        """
        return self.engine.find_one(self.collection_name, {"model_id": model_id})

    def update_model(self, model_id: str, update_data: Dict[str, Any]) -> bool:
        """
        Update a model in the registry.

        Args:
            model_id: The unique model identifier
            update_data: Fields to update

        Returns:
            True if the model was updated, False if not found
        """
        return self.engine.update_one(self.collection_name, {"model_id": model_id}, update_data)

    def delete_model(self, model_id: str) -> bool:
        """
        Delete a model from the registry.

        Args:
            model_id: The unique model identifier

        Returns:
            True if the model was deleted, False if not found
        """
        return self.engine.delete_one(self.collection_name, {"model_id": model_id})

    def list_all_models(self) -> List[Dict[str, Any]]:
        """
        List all models in the registry.

        Returns:
            List of all model metadata
        """
        return self.engine.find(self.collection_name)

    def list_models_for_recommender(self) -> List[Dict[str, Any]]:
        """List every model in the registry in the ModelRecommender format.

        Returns:
            The models as ``available_models`` entries for ModelRecommender
        """
        return [self._format_for_recommender(model) for model in self.list_all_models()]

    def count_models(self) -> int:
        """
        Count the total number of models in the registry.

        Returns:
            Number of models
        """
        return self.engine.count(self.collection_name)

    def query_models(
        self, requirements: Dict[str, Any], top_n: int = 5, min_score: float = 0.5
    ) -> List[Dict[str, Any]]:
        """
        Query models based on requirements and return top matches.

        This method matches models based on:
        - Required capabilities (must meet threshold)
        - Optional capabilities (bonus if met)
        - Reasoning depth
        - Context window requirements
        - Structured output support
        - Domain tags

        Args:
            requirements: Model requirements from orchestration hints
                Should contain:
                - required_capabilities: List of required capability names
                - optional_capabilities: List of optional capability names (optional)
                - reasoning_depth: Required reasoning level (basic/intermediate/advanced/expert)
                - min_context_window: Minimum context window size (optional)
                - structured_output: Required structured output type (optional)
                - domain_tags: Relevant domain tags (optional)
            top_n: Number of top models to return (default: 5)
            min_score: Minimum matching score (0-1) to include model (default: 0.5)

        Returns:
            List of models in the format expected by ModelRecommender (available_models)
            Each model includes:
            - model_id
            - model_name (same as model_id)
            - provider (extracted from model_id or "unknown")
            - capabilities (list of capability names with score > threshold)
            - context_window
            - max_tokens_limit
            - structured_output_support
            - temperature_range
            - performance_characteristics
            - deployment_config (if available)
            - metadata
            - _match_score (internal scoring for ranking)
        """
        # Get all models from registry
        all_models = self.list_all_models()

        if not all_models:
            logger.warning("No models in registry")
            return []

        # Score and rank models
        scored_models: List[Dict[str, Any]] = []
        for model in all_models:
            score = self._calculate_match_score(model, requirements)
            if score >= min_score:
                scored_models.append({"model": model, "score": score})

        # Sort by score (descending)
        scored_models.sort(key=lambda x: x["score"], reverse=True)

        # Take top N
        top_models = scored_models[:top_n]

        # Transform to ModelRecommender input format
        result = []
        for item in top_models:
            model = item["model"]
            formatted = self._format_for_recommender(model)
            formatted["_match_score"] = item["score"]
            result.append(formatted)

        logger.info(
            f"Query returned {len(result)} models out of {len(all_models)} (min_score: {min_score})"
        )

        return result

    @classmethod
    def capability_score(cls, model: Dict[str, Any], capability: str) -> Optional[float]:
        """How well a model supports a capability.

        Args:
            model: Model metadata from registry
            capability: Capability name

        Returns:
            Its score in ``capability_scores``; without one, 1.0 or 0.0 by the matching
            ``supports_*`` flag; None if the entry records neither (support unknown)
        """
        score = model.get("capability_scores", {}).get(capability)
        if score is None and capability in cls.CAPABILITY_FLAGS:
            flags = model.get("performance_characteristics", {})
            score = flags.get(cls.CAPABILITY_FLAGS[capability])
        return None if score is None else float(score)

    @classmethod
    def meets_capability(cls, model: Dict[str, Any], capability: str) -> bool:
        """Whether a model may be selected for a required capability; logs why not.

        Unknown support counts as not supported. The warning names the model, so
        that its entry can be completed.
        """
        score = cls.capability_score(model, capability)
        if score is None:
            logger.warning(
                f"Model {model.get('model_id')} rejected: its registry entry does not say "
                f"whether it supports the required capability {capability}"
            )
            return False
        if score < cls.CAPABILITY_THRESHOLD_REQUIRED:
            logger.debug(
                f"Model {model.get('model_id')} rejected: "
                f"capability {capability} score {score} < {cls.CAPABILITY_THRESHOLD_REQUIRED}"
            )
            return False
        return True

    def _calculate_match_score(self, model: Dict[str, Any], requirements: Dict[str, Any]) -> float:
        """
        Calculate matching score between a model and requirements.

        Scoring components:
        - Required capabilities: 40% weight (all must meet threshold)
        - Optional capabilities: 15% weight (bonus for each met)
        - Reasoning depth: 20% weight
        - Context window: 15% weight
        - Domain tags: 10% weight

        Args:
            model: Model metadata from registry
            requirements: Requirements dictionary

        Returns:
            Match score (0-1), or 0 if model doesn't meet hard requirements
        """
        score = 0.0

        # Extract requirements
        required_caps = requirements.get("required_capabilities", [])
        optional_caps = requirements.get("optional_capabilities", [])
        reasoning_depth = requirements.get("reasoning_depth", "basic")
        min_context = requirements.get("min_context_window", 0)
        # Note: requirements["structured_output"] is not part of the score yet.
        domain_tags = requirements.get("domain_tags", [])

        # Get model data
        capability_scores = model.get("capability_scores", {})
        model_context = model.get("basic_info", {}).get("context_window", 0)
        model_domains = model.get("domain_tags", [])

        # 1. Required capabilities (40% weight) - HARD REQUIREMENT
        if required_caps:
            required_score = 0.0
            for cap in required_caps:
                if not self.meets_capability(model, cap):
                    return 0.0  # Reject model
                required_score += self.capability_score(model, cap) or 0.0
            # Normalize by number of required capabilities
            required_score = (required_score / len(required_caps)) * 0.4
            score += required_score
        else:
            score += 0.4  # Full score if no required capabilities

        # 2. Optional capabilities (15% weight)
        if optional_caps:
            optional_score = 0.0
            for cap in optional_caps:
                cap_score = self.capability_score(model, cap) or 0.0
                if cap_score >= self.CAPABILITY_THRESHOLD_OPTIONAL:
                    optional_score += cap_score
            # Normalize by number of optional capabilities
            optional_score = (optional_score / len(optional_caps)) * 0.15
            score += optional_score
        else:
            score += 0.075  # Half score if no optional capabilities specified

        # 3. Reasoning depth (20% weight)
        required_reasoning_score = self.REASONING_DEPTH_SCORES.get(reasoning_depth, 0.5)
        actual_reasoning_score = capability_scores.get("reasoning", 0.0)

        if actual_reasoning_score >= required_reasoning_score:
            # Model meets or exceeds reasoning requirement
            reasoning_match = min(actual_reasoning_score / required_reasoning_score, 1.0)
            score += reasoning_match * 0.2
        else:
            # Model doesn't meet reasoning requirement - penalize
            score += (actual_reasoning_score / required_reasoning_score) * 0.1

        # 4. Context window (15% weight)
        if min_context > 0:
            if model_context >= min_context:
                # Model meets context requirement
                # Extra bonus for larger context
                context_ratio = min(model_context / min_context, 2.0)
                score += min(context_ratio * 0.15, 0.15)
            else:
                # Model doesn't meet context requirement - reject or penalize heavily
                logger.debug(
                    f"Model {model.get('model_id')} rejected: "
                    f"context {model_context} < {min_context}"
                )
                return 0.0  # Reject model
        else:
            score += 0.15  # Full score if no context requirement

        # 5. Domain tags (10% weight)
        if domain_tags:
            matching_domains = set(domain_tags) & set(model_domains)
            domain_score = len(matching_domains) / len(domain_tags)
            score += domain_score * 0.1
        else:
            score += 0.05  # Half score if no domain tags specified

        # Ensure score is in [0, 1]
        score = max(0.0, min(1.0, score))

        return cast("float", score)

    def _format_for_recommender(self, model: Dict[str, Any]) -> Dict[str, Any]:
        """
        Format model metadata for ModelRecommender input.

        Transforms from ModelMetadataCurator output format to the
        available_models format expected by ModelRecommender.

        Args:
            model: Model metadata from registry

        Returns:
            Formatted model for ModelRecommender
        """
        model_id = model.get("model_id", "unknown")
        basic_info = model.get("basic_info", {})
        capability_scores = model.get("capability_scores", {})
        performance = model.get("performance_characteristics", {})
        constraints = model.get("constraints", {})
        default_params = model.get("default_parameters", {})

        # Extract provider from model_id (e.g., "openai/gpt-4" -> "openai")
        provider = "unknown"
        if "/" in model_id:
            provider = model_id.split("/")[0]
        elif "gpt" in model_id.lower():
            provider = "openai"
        elif "claude" in model_id.lower():
            provider = "anthropic"
        elif "llama" in model_id.lower():
            provider = "meta"

        # Get capabilities with score above threshold
        capabilities = [
            cap
            for cap in dict.fromkeys([*capability_scores, *self.CAPABILITY_FLAGS])
            if (self.capability_score(model, cap) or 0.0) >= self.CAPABILITY_THRESHOLD_REQUIRED
        ]

        # Determine structured output support
        json_output_score = capability_scores.get("json_output", 0.0)
        structured_output_support = {
            "json_schema": json_output_score >= 0.8,
            "json_mode": json_output_score >= 0.6,
        }

        # Get temperature range (the curator gives a number: the default)
        temp_config = default_params.get("temperature", {})
        if isinstance(temp_config, (int, float)):
            temp_config = {"balanced": temp_config}
        temperature_range = {
            "recommended_min": temp_config.get("deterministic", 0.0),
            "recommended_max": temp_config.get("creative", 1.0),
            "default": temp_config.get("balanced", 0.7),
        }

        # Build result
        result = {
            "model_id": model_id,
            "model_name": model_id,  # Use model_id as name
            "provider": provider,
            "capabilities": capabilities,
            "context_window": basic_info.get("context_window", 4096),
            "max_tokens_limit": constraints.get("max_tokens_limit", 4096),
            "structured_output_support": structured_output_support,
            "temperature_range": temperature_range,
            "performance_characteristics": {
                "inference_speed": performance.get("inference_speed", "medium"),
                "reasoning_quality": performance.get("reasoning_quality", "good"),
                "schema_adherence": performance.get("schema_adherence", "good"),
            },
            "metadata": {
                "release_date": model.get("metadata", {}).get("curator_timestamp", _utc_now_iso()),
                "parameter_count": basic_info.get("parameter_count", "unknown"),
                "specializations": model.get("domain_tags", []),
            },
        }

        # Add deployment config if available in model metadata
        if "deployment_config" in model:
            result["deployment_config"] = model["deployment_config"]

        return result

    def clear_registry(self) -> bool:
        """
        Clear all models from the registry.

        Returns:
            True if the collection was dropped successfully
        """
        return self.engine.drop_collection(self.collection_name)

    def close(self) -> None:
        """Close the database connection."""
        self.engine.close()

    def __enter__(self) -> "ModelRegistry":
        """Context manager support."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Literal[False]:
        """Context manager cleanup."""
        self.close()
        return False
