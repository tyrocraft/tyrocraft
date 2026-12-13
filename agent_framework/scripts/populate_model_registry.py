#!/usr/bin/env python3
"""
Model Registry Population Script

This script populates the model registry by:
1. Reading model cards (markdown files) from a directory
2. Reading deployment configurations (JSON files) from a directory
3. Using ModelMetadataCurator to process and enrich the metadata
4. Storing the curated metadata in the ModelRegistry

Usage:
    python populate_model_registry.py \
        --model-cards-dir ./data/model_cards \
        --deployment-configs-dir ./data/deployment_configs \
        --registry-db ./data/model_registry.db \
        --llm-client openai \
        --model MODEL_ID \
        --api-key YOUR_API_KEY

    --model is the model that curates the metadata (default: $OPENAI_MODEL);
    --base-url points the client at an OpenAI-compatible server such as
    vLLM or SGLang (default: $OPENAI_BASE_URL, else the OpenAI API).

Directory Structure Expected:
    model_cards/
        qwen-2.5-72b-instruct-q4.md
        llama-3-70b-chat-fp16.md
        ...
    deployment_configs/
        qwen-2.5-72b-instruct-q4.json
        llama-3-70b-chat-fp16.json
        ...

Model cards should be named: {model_id}.md
Deployment configs should be named: {model_id}.json
"""

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, TypedDict

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from agent_framework.components.model_metadata_curator import ModelMetadataCurator
from agent_framework.core.model_registry import ModelRegistry

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


class ModelPair(TypedDict):
    """A model card and its matching deployment config."""

    model_id: str
    card_path: Path
    config_path: Path


class ModelRegistryPopulator:
    """Populate model registry from model cards and deployment configs."""

    def __init__(
        self,
        model_cards_dir: Path,
        deployment_configs_dir: Path,
        registry_db_path: Path,
        llm_client: Any,
        dry_run: bool = False,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """
        Initialize the populator.

        Args:
            model_cards_dir: Directory containing model card markdown files
            deployment_configs_dir: Directory containing deployment config JSON files
            registry_db_path: Path to the model registry database
            llm_client: LLM client for ModelMetadataCurator
            dry_run: If True, don't actually write to registry
            llm_parameters: LLM parameters for ModelMetadataCurator, including the
                ``"model"`` that curates the metadata
        """
        self.model_cards_dir = model_cards_dir
        self.deployment_configs_dir = deployment_configs_dir
        self.registry_db_path = registry_db_path
        self.llm_client = llm_client
        self.dry_run = dry_run

        # Initialize components
        self.curator = ModelMetadataCurator(llm_client=llm_client, llm_parameters=llm_parameters)

        self.registry: Optional[ModelRegistry] = None
        if not dry_run:
            self.registry = ModelRegistry(db_path=str(registry_db_path))

    def find_model_pairs(self) -> List[ModelPair]:
        """
        Find matching pairs of model cards and deployment configs.

        Returns:
            List of dicts with 'model_id', 'card_path', and 'config_path'
        """
        pairs: List[ModelPair] = []

        # Find all model card files
        if not self.model_cards_dir.exists():
            logger.error(f"Model cards directory not found: {self.model_cards_dir}")
            return pairs

        model_cards = list(self.model_cards_dir.glob("*.md"))
        logger.info(f"Found {len(model_cards)} model card files")

        for card_path in model_cards:
            # Extract model_id from filename (remove .md extension)
            model_id = card_path.stem

            # Look for corresponding deployment config
            config_path = self.deployment_configs_dir / f"{model_id}.json"

            if config_path.exists():
                pairs.append(
                    ModelPair(
                        model_id=model_id,
                        card_path=card_path,
                        config_path=config_path,
                    )
                )
                logger.debug(f"Found pair for {model_id}")
            else:
                logger.warning(f"No deployment config found for {model_id} at {config_path}")

        logger.info(f"Found {len(pairs)} model pairs with both card and config")
        return pairs

    def load_model_card(self, path: Path) -> str:
        """
        Load model card content from markdown file.

        Args:
            path: Path to model card file

        Returns:
            Model card content as string
        """
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except Exception as e:
            logger.error(f"Error loading model card {path}: {e}")
            return ""

    def load_deployment_config(self, path: Path) -> Dict[str, Any]:
        """
        Load deployment configuration from JSON file.

        Args:
            path: Path to deployment config file

        Returns:
            Deployment config dictionary
        """
        try:
            with open(path, encoding="utf-8") as f:
                config: Dict[str, Any] = json.load(f)
                return config
        except Exception as e:
            logger.error(f"Error loading deployment config {path}: {e}")
            return {}

    def curate_model_metadata(
        self,
        model_id: str,
        model_card: str,
        deployment_config: Dict[str, Any],
        huggingface_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Curate model metadata using ModelMetadataCurator.

        Args:
            model_id: Unique model identifier
            model_card: Model card content
            deployment_config: Deployment configuration
            huggingface_id: Optional HuggingFace repository ID

        Returns:
            Curated metadata or None if curation failed
        """
        # Prepare input for curator
        curator_input = {
            "model_id": model_id,
            "raw_model_card": model_card,
            "deployment_config": deployment_config,
        }

        if huggingface_id:
            curator_input["huggingface_id"] = huggingface_id

        try:
            # Execute curator
            logger.info(f"Curating metadata for {model_id}...")
            curated_metadata = self.curator.execute(curator_input)

            # Get execution metadata for debugging
            exec_metadata = self.curator.get_execution_metadata()
            logger.info(
                f"Curation completed for {model_id}: "
                f"confidence={curated_metadata.get('metadata', {}).get('confidence_score', 0):.2f}, "
                f"attempts={exec_metadata.attempts}"
            )

            # Check if review is needed
            if curated_metadata.get("review_flags", {}).get("needs_review", False):
                logger.warning(
                    f"Model {model_id} flagged for review: "
                    f"{curated_metadata.get('review_flags', {}).get('recommendations', [])}"
                )

            return curated_metadata

        except Exception as e:
            logger.error(f"Error curating metadata for {model_id}: {e}", exc_info=True)
            return None

    def populate_registry(self) -> Dict[str, Any]:
        """
        Populate the registry with all models.

        Returns:
            Statistics about the population process
        """
        stats: Dict[str, Any] = {
            "total_pairs": 0,
            "successful": 0,
            "failed": 0,
            "skipped": 0,
            "models": [],
        }

        # Find all model pairs
        pairs = self.find_model_pairs()
        stats["total_pairs"] = len(pairs)

        if not pairs:
            logger.warning("No model pairs found to process")
            return stats

        # Process each pair
        for pair in pairs:
            model_id = pair["model_id"]
            logger.info(f"\nProcessing {model_id}...")

            # Load model card and deployment config
            model_card = self.load_model_card(pair["card_path"])
            deployment_config = self.load_deployment_config(pair["config_path"])

            if not deployment_config:
                logger.error(f"Failed to load deployment config for {model_id}, skipping")
                stats["skipped"] += 1
                continue

            # Extract huggingface_id if present in deployment config
            huggingface_id = deployment_config.get("huggingface_id")

            # Curate metadata
            curated_metadata = self.curate_model_metadata(
                model_id=model_id,
                model_card=model_card,
                deployment_config=deployment_config,
                huggingface_id=huggingface_id,
            )

            if not curated_metadata:
                logger.error(f"Failed to curate metadata for {model_id}")
                stats["failed"] += 1
                continue

            # Add deployment_config to curated metadata for registry
            curated_metadata["deployment_config"] = {
                "endpoint_url": deployment_config.get("endpoint_url", ""),
                "api_type": deployment_config.get("api_format", "openai"),
                "health_check": True,
            }

            # Add to registry
            if self.registry is not None:
                try:
                    self.registry.add_model(curated_metadata)
                    logger.info(f"Added {model_id} to registry")
                    stats["successful"] += 1
                    stats["models"].append(model_id)
                except Exception as e:
                    logger.error(f"Failed to add {model_id} to registry: {e}")
                    stats["failed"] += 1
            else:
                logger.info(f"[DRY RUN] Would add {model_id} to registry")
                stats["successful"] += 1
                stats["models"].append(model_id)

        return stats

    def print_summary(self, stats: Dict[str, Any]) -> None:
        """Print summary of population process."""
        print("\n" + "=" * 60)
        print("MODEL REGISTRY POPULATION SUMMARY")
        print("=" * 60)
        print(f"Total model pairs found: {stats['total_pairs']}")
        print(f"Successfully added: {stats['successful']}")
        print(f"Failed: {stats['failed']}")
        print(f"Skipped: {stats['skipped']}")
        print("\nModels added to registry:")
        for model_id in stats["models"]:
            print(f"  - {model_id}")
        print("=" * 60)

        if not self.dry_run and self.registry:
            total_in_registry = self.registry.count_models()
            print(f"\nTotal models now in registry: {total_in_registry}")


def create_llm_client(
    client_type: str, api_key: Optional[str] = None, base_url: Optional[str] = None
) -> Any:
    """
    Create LLM client based on type.

    Args:
        client_type: Type of client (openai, anthropic, etc.)
        api_key: API key for the client
        base_url: URL of an OpenAI-compatible server (None: $OPENAI_BASE_URL,
            else the OpenAI API)

    Returns:
        LLM client instance
    """
    if client_type == "openai":
        try:
            from openai import OpenAI

            return OpenAI(api_key=api_key, base_url=base_url)
        except ImportError:
            logger.error("OpenAI package not installed. Install with: pip install openai")
            sys.exit(1)
    else:
        logger.error(f"Unsupported client type: {client_type}")
        sys.exit(1)


def main() -> None:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Populate model registry from model cards and deployment configs"
    )
    parser.add_argument(
        "--model-cards-dir",
        type=Path,
        required=True,
        help="Directory containing model card markdown files",
    )
    parser.add_argument(
        "--deployment-configs-dir",
        type=Path,
        required=True,
        help="Directory containing deployment config JSON files",
    )
    parser.add_argument(
        "--registry-db",
        type=Path,
        default=Path("./data/model_registry.db"),
        help="Path to model registry database file",
    )
    parser.add_argument(
        "--llm-client",
        type=str,
        default="openai",
        choices=["openai"],
        help="LLM client to use for curation",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=os.environ.get("OPENAI_MODEL"),
        help="Model that curates the metadata (default: $OPENAI_MODEL)",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        help="URL of an OpenAI-compatible server, e.g. http://localhost:8000/v1 "
        "(default: $OPENAI_BASE_URL, else the OpenAI API)",
    )
    parser.add_argument(
        "--api-key", type=str, help="API key for LLM client (or set via environment variable)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Run without actually writing to registry"
    )
    parser.add_argument("--verbose", action="store_true", help="Enable verbose logging")

    args = parser.parse_args()
    if not args.model:
        parser.error("no model chosen: pass --model or set OPENAI_MODEL")

    # Configure logging level
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    # Validate directories
    if not args.model_cards_dir.exists():
        logger.error(f"Model cards directory not found: {args.model_cards_dir}")
        sys.exit(1)

    if not args.deployment_configs_dir.exists():
        logger.error(f"Deployment configs directory not found: {args.deployment_configs_dir}")
        sys.exit(1)

    # Create LLM client
    llm_client = create_llm_client(args.llm_client, args.api_key, args.base_url)

    # Create populator
    populator = ModelRegistryPopulator(
        model_cards_dir=args.model_cards_dir,
        deployment_configs_dir=args.deployment_configs_dir,
        registry_db_path=args.registry_db,
        llm_client=llm_client,
        dry_run=args.dry_run,
        llm_parameters={"model": args.model},
    )

    # Populate registry
    logger.info("Starting model registry population...")
    stats = populator.populate_registry()

    # Print summary
    populator.print_summary(stats)

    # Exit with appropriate code
    if stats["failed"] > 0:
        sys.exit(1)
    else:
        sys.exit(0)


if __name__ == "__main__":
    main()
