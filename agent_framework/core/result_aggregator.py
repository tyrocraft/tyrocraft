"""Result Aggregator for Workflow Engine.



This module provides result aggregation functionality for workflow nodes.

"""

import copy

from typing import Any, Callable, Dict, List, Optional

from .workflow_exceptions import AggregationError


class ResultAggregator:
    """Aggregates results from multiple nodes according to aggregation strategies.



    This class is responsible for:

    - Merging results from parallel node executions

    - Selecting best results based on scoring criteria

    - Concatenating array results

    - Applying custom aggregation functions

    - Handling success/failure conditions



    Supported aggregation strategies:

    - merge: Deep merge all results into one object

    - first_success: Return the first successful result

    - all_required: All must succeed, combine all results

    - best_score: Select result with highest score

    - concat: Concatenate array fields from all results

    - custom: Apply a custom aggregation function



    Example:

        >>> aggregator = ResultAggregator()

        >>> results = [{"score": 0.9, "data": [1]}, {"score": 0.8, "data": [2]}]

        >>> aggregated = aggregator.aggregate(results, "best_score", score_field="score")

    """

    def __init__(self, workflow_id: Optional[str] = None):

        """Initialize the ResultAggregator.



        Args:

            workflow_id: Optional workflow ID for error messages

        """

        self._workflow_id = workflow_id

        self._custom_aggregators: Dict[str, Callable] = {}

    def register_custom_aggregator(

            self,

            name: str,

            aggregator: Callable[[List[Dict[str, Any]]], Dict[str, Any]]

    ) -> None:

        """Register a custom aggregation function.



        Args:

            name: Name identifier for the aggregator

            aggregator: Function that takes list of results and returns aggregated result

        """

        self._custom_aggregators[name] = aggregator

    def aggregate(

            self,

            results: List[Dict[str, Any]],

            strategy: str,

            aggregation_config: Optional[Dict[str, Any]] = None

    ) -> Dict[str, Any]:

        """Aggregate results using the specified strategy.



        Args:

            results: List of result dictionaries from source nodes

            strategy: Aggregation strategy name

            aggregation_config: Optional configuration for the strategy



        Returns:

            Aggregated result dictionary



        Raises:

            AggregationError: If aggregation fails



        Example:

            >>> config = {"score_field": "confidence", "merge_fields": ["items"]}

            >>> aggregated = aggregator.aggregate(results, "best_score", config)

        """

        config = aggregation_config or {}

        source_nodes = config.get("source_nodes", [])

        try:

            if strategy == "merge":

                return self.merge(results, config)

            elif strategy == "first_success":

                return self.first_success(results, config)

            elif strategy == "all_required":

                return self.all_required(results, config)

            elif strategy == "best_score":

                return self.best_score(results, config)

            elif strategy == "concat":

                return self.concat(results, config)

            elif strategy == "custom":

                return self.custom(results, config)

            else:

                raise AggregationError(

                    strategy=strategy,

                    source_nodes=source_nodes,

                    reason=f"Unknown aggregation strategy: {strategy}",

                    workflow_id=self._workflow_id

                )

        except AggregationError:

            raise

        except Exception as e:

            raise AggregationError(

                strategy=strategy,

                source_nodes=source_nodes,

                reason=str(e),

                workflow_id=self._workflow_id

            )

    def merge(

            self,

            results: List[Dict[str, Any]],

            config: Dict[str, Any]

    ) -> Dict[str, Any]:

        """Merge all results into a single object.



        Later results override earlier ones for duplicate keys.

        Nested dictionaries are merged recursively.



        Args:

            results: List of result dictionaries

            config: Aggregation configuration



        Returns:

            Merged result dictionary

        """

        if not results:
            return {}

        merged: Dict[str, Any] = {}

        merge_fields = config.get("merge_fields")

        for result in results:

            if merge_fields:

                # Only merge specified fields

                for field in merge_fields:

                    if field in result:
                        self._deep_merge(merged, {field: result[field]})

            else:

                # Merge all fields

                self._deep_merge(merged, result)

        return merged

    def _deep_merge(self, base: Dict[str, Any], overlay: Dict[str, Any]) -> None:

        """Deep merge overlay into base dictionary.



        Args:

            base: Base dictionary (modified in place)

            overlay: Overlay dictionary to merge in

        """

        for key, value in overlay.items():

            if key in base and isinstance(base[key], dict) and isinstance(value, dict):

                self._deep_merge(base[key], value)

            elif key in base and isinstance(base[key], list) and isinstance(value, list):

                # Concatenate lists

                base[key] = base[key] + value

            else:

                base[key] = copy.deepcopy(value)

    def first_success(

            self,

            results: List[Dict[str, Any]],

            config: Dict[str, Any]

    ) -> Dict[str, Any]:

        """Return the first successful result.



        A result is considered successful if it doesn't have an error field

        or if the error field is None/empty.



        Args:

            results: List of result dictionaries

            config: Aggregation configuration (can specify success_field)



        Returns:

            First successful result



        Raises:

            AggregationError: If no successful result is found

        """

        if not results:
            raise AggregationError(

                strategy="first_success",

                source_nodes=config.get("source_nodes", []),

                reason="No results to aggregate",

                workflow_id=self._workflow_id

            )

        success_field = config.get("success_field", "error")

        invert = success_field != "error"

        for result in results:

            if success_field == "error":

                # Success if error is missing or falsy

                if not result.get("error"):
                    return result

            else:

                # Success if success_field is truthy

                if result.get(success_field):
                    return result

        # No success found

        raise AggregationError(

            strategy="first_success",

            source_nodes=config.get("source_nodes", []),

            reason="No successful result found",

            workflow_id=self._workflow_id

        )

    def all_required(

            self,

            results: List[Dict[str, Any]],

            config: Dict[str, Any]

    ) -> Dict[str, Any]:

        """Require all results to be successful and merge them.



        Args:

            results: List of result dictionaries

            config: Aggregation configuration



        Returns:

            Merged result of all successful results



        Raises:

            AggregationError: If any result has failed

        """

        if not results:
            raise AggregationError(

                strategy="all_required",

                source_nodes=config.get("source_nodes", []),

                reason="No results to aggregate",

                workflow_id=self._workflow_id

            )

        # Check all results are successful

        for i, result in enumerate(results):

            if result.get("error"):
                raise AggregationError(

                    strategy="all_required",

                    source_nodes=config.get("source_nodes", []),

                    reason=f"Result {i} failed: {result.get('error')}",

                    workflow_id=self._workflow_id

                )

        # All successful, merge them

        return self.merge(results, config)

    def best_score(

            self,

            results: List[Dict[str, Any]],

            config: Dict[str, Any]

    ) -> Dict[str, Any]:

        """Select the result with the highest score.



        Args:

            results: List of result dictionaries

            config: Aggregation configuration with score_field



        Returns:

            Result with highest score



        Raises:

            AggregationError: If score_field is missing or no results

        """

        if not results:
            raise AggregationError(

                strategy="best_score",

                source_nodes=config.get("source_nodes", []),

                reason="No results to aggregate",

                workflow_id=self._workflow_id

            )

        score_field = config.get("score_field")

        if not score_field:
            raise AggregationError(

                strategy="best_score",

                source_nodes=config.get("source_nodes", []),

                reason="score_field not specified in configuration",

                workflow_id=self._workflow_id

            )

        # Find result with highest score

        best_result = None

        best_score = float("-inf")

        for result in results:

            score = self._get_nested_value(result, score_field)

            if score is not None and score > best_score:
                best_score = score

                best_result = result

        if best_result is None:
            raise AggregationError(

                strategy="best_score",

                source_nodes=config.get("source_nodes", []),

                reason=f"No results have score field '{score_field}'",

                workflow_id=self._workflow_id

            )

        return best_result

    def concat(

            self,

            results: List[Dict[str, Any]],

            config: Dict[str, Any]

    ) -> Dict[str, Any]:

        """Concatenate array fields from all results.



        Args:

            results: List of result dictionaries

            config: Aggregation configuration with optional concat_fields



        Returns:

            Result with concatenated arrays



        Example:

            >>> results = [{"items": [1, 2]}, {"items": [3, 4]}]

            >>> concat(results, {"concat_fields": ["items"]})

            {"items": [1, 2, 3, 4]}

        """

        if not results:
            return {}

        concat_fields = config.get("concat_fields")

        concatenated: Dict[str, Any] = {}

        # If no specific fields, find all array fields

        if not concat_fields:

            concat_fields = set()

            for result in results:

                for key, value in result.items():

                    if isinstance(value, list):
                        concat_fields.add(key)

            concat_fields = list(concat_fields)

        # Initialize arrays

        for field in concat_fields:
            concatenated[field] = []

        # Concatenate arrays

        for result in results:

            for field in concat_fields:

                if field in result and isinstance(result[field], list):
                    concatenated[field].extend(result[field])

        # Add non-array fields from the first result

        for key, value in results[0].items():

            if key not in concatenated:
                concatenated[key] = copy.deepcopy(value)

        return concatenated

    def custom(

            self,

            results: List[Dict[str, Any]],

            config: Dict[str, Any]

    ) -> Dict[str, Any]:

        """Apply a custom aggregation function.



        Args:

            results: List of result dictionaries

            config: Aggregation configuration with custom_aggregator name



        Returns:

            Result from custom aggregation



        Raises:

            AggregationError: If custom_aggregator is not registered

        """

        aggregator_name = config.get("custom_aggregator")

        if not aggregator_name:
            raise AggregationError(

                strategy="custom",

                source_nodes=config.get("source_nodes", []),

                reason="custom_aggregator not specified in configuration",

                workflow_id=self._workflow_id

            )

        if aggregator_name not in self._custom_aggregators:
            raise AggregationError(

                strategy="custom",

                source_nodes=config.get("source_nodes", []),

                reason=f"Custom aggregator '{aggregator_name}' not registered",

                workflow_id=self._workflow_id

            )

        aggregator = self._custom_aggregators[aggregator_name]

        return aggregator(results)

    def _get_nested_value(self, data: Dict[str, Any], path: str) -> Any:

        """Get a nested value from a dictionary using dot notation.



        Args:

            data: The dictionary to search

            path: Dot-separated path (e.g., "metadata.confidence")



        Returns:

            The value at the path, or None if not found

        """

        parts = path.split(".")

        current = data

        for part in parts:

            if isinstance(current, dict) and part in current:

                current = current[part]

            else:

                return None

        return current

    def aggregate_with_metadata(

            self,

            results: List[Dict[str, Any]],

            strategy: str,

            aggregation_config: Optional[Dict[str, Any]] = None

    ) -> Dict[str, Any]:

        """Aggregate results and include aggregation metadata.



        Args:

            results: List of result dictionaries

            strategy: Aggregation strategy name

            aggregation_config: Optional configuration



        Returns:

            Aggregated result with _aggregation_metadata field

        """

        aggregated = self.aggregate(results, strategy, aggregation_config)

        # Add metadata

        aggregated["_aggregation_metadata"] = {

            "strategy": strategy,

            "source_count": len(results),

            "source_nodes": (aggregation_config or {}).get("source_nodes", [])

        }

        return aggregated

