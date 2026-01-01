"""Tests for ResultAggregator class."""

import pytest

from agent_framework.core.result_aggregator import ResultAggregator

from agent_framework.core.workflow_exceptions import AggregationError


class TestResultAggregatorMerge:
    """Test suite for merge aggregation strategy."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_merge_simple(self, aggregator):
        """Test simple merge of results."""

        results = [

            {"field_a": "value_a"},

            {"field_b": "value_b"},

            {"field_c": "value_c"}

        ]

        merged = aggregator.aggregate(results, "merge")

        assert merged["field_a"] == "value_a"

        assert merged["field_b"] == "value_b"

        assert merged["field_c"] == "value_c"

    def test_merge_override(self, aggregator):
        """Test that later values override earlier ones."""

        results = [

            {"status": "pending"},

            {"status": "processing"},

            {"status": "complete"}

        ]

        merged = aggregator.aggregate(results, "merge")

        assert merged["status"] == "complete"

    def test_merge_deep(self, aggregator):
        """Test deep merge of nested objects."""

        results = [

            {"config": {"a": 1, "b": 2}},

            {"config": {"c": 3}},

        ]

        merged = aggregator.aggregate(results, "merge")

        # All keys should be present (deep merge)

        assert merged["config"]["a"] == 1

        assert merged["config"]["b"] == 2

        assert merged["config"]["c"] == 3

    def test_merge_lists_concatenate(self, aggregator):
        """Test that lists are concatenated."""

        results = [

            {"items": [1, 2]},

            {"items": [3, 4]}

        ]

        merged = aggregator.aggregate(results, "merge")

        assert merged["items"] == [1, 2, 3, 4]

    def test_merge_specific_fields(self, aggregator):
        """Test merge with specific fields."""

        results = [

            {"keep": "a", "ignore": "x"},

            {"keep": "b", "ignore": "y"}

        ]

        config = {"merge_fields": ["keep"]}

        merged = aggregator.aggregate(results, "merge", config)

        assert merged["keep"] == "b"

        assert "ignore" not in merged

    def test_merge_empty(self, aggregator):
        """Test merging empty results list."""

        merged = aggregator.aggregate([], "merge")

        assert merged == {}


class TestResultAggregatorFirstSuccess:
    """Test suite for first_success aggregation strategy."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_first_success_simple(self, aggregator):
        """Test getting first successful result."""

        results = [

            {"error": "failed"},

            {"result": "success", "data": [1, 2, 3]},

            {"result": "also success"}

        ]

        selected = aggregator.aggregate(results, "first_success")

        assert selected["result"] == "success"

        assert selected["data"] == [1, 2, 3]

    def test_first_success_all_errors(self, aggregator):
        """Test error when all results failed."""

        results = [

            {"error": "fail 1"},

            {"error": "fail 2"}

        ]

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate(results, "first_success")

        assert "No successful result" in str(exc_info.value)

    def test_first_success_empty(self, aggregator):
        """Test error on empty results."""

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate([], "first_success")

        assert "No results" in str(exc_info.value)

    def test_first_success_custom_field(self, aggregator):
        """Test first_success with custom success field."""

        results = [

            {"complete": False, "data": "pending"},

            {"complete": True, "data": "done"}

        ]

        config = {"success_field": "complete"}

        selected = aggregator.aggregate(results, "first_success", config)

        assert selected["data"] == "done"


class TestResultAggregatorAllRequired:
    """Test suite for all_required aggregation strategy."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_all_required_success(self, aggregator):
        """Test all_required when all succeed."""

        results = [

            {"result_1": "ok"},

            {"result_2": "ok"},

            {"result_3": "ok"}

        ]

        merged = aggregator.aggregate(results, "all_required")

        assert merged["result_1"] == "ok"

        assert merged["result_2"] == "ok"

        assert merged["result_3"] == "ok"

    def test_all_required_one_failure(self, aggregator):
        """Test all_required when one fails."""

        results = [

            {"result": "ok"},

            {"error": "something failed"},

            {"result": "ok"}

        ]

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate(results, "all_required")

        assert "failed" in str(exc_info.value)

    def test_all_required_empty(self, aggregator):
        """Test all_required with empty results."""

        with pytest.raises(AggregationError):
            aggregator.aggregate([], "all_required")


class TestResultAggregatorBestScore:
    """Test suite for best_score aggregation strategy."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_best_score_simple(self, aggregator):
        """Test selecting result with best score."""

        results = [

            {"data": "low", "confidence": 0.3},

            {"data": "high", "confidence": 0.9},

            {"data": "medium", "confidence": 0.6}

        ]

        config = {"score_field": "confidence"}

        best = aggregator.aggregate(results, "best_score", config)

        assert best["data"] == "high"

        assert best["confidence"] == 0.9

    def test_best_score_nested_field(self, aggregator):
        """Test best_score with nested score field."""

        results = [

            {"data": "a", "metadata": {"score": 0.5}},

            {"data": "b", "metadata": {"score": 0.8}}

        ]

        config = {"score_field": "metadata.score"}

        best = aggregator.aggregate(results, "best_score", config)

        assert best["data"] == "b"

    def test_best_score_no_field_config(self, aggregator):
        """Test error when score_field not specified."""

        results = [{"score": 0.5}]

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate(results, "best_score", {})

        assert "score_field" in str(exc_info.value)

    def test_best_score_missing_field(self, aggregator):
        """Test error when no results have score field."""

        results = [

            {"data": "a"},

            {"data": "b"}

        ]

        config = {"score_field": "nonexistent"}

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate(results, "best_score", config)

        assert "score field" in str(exc_info.value)


class TestResultAggregatorConcat:
    """Test suite for concat aggregation strategy."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_concat_arrays(self, aggregator):
        """Test concatenating arrays."""

        results = [

            {"items": [1, 2], "name": "first"},

            {"items": [3, 4], "name": "second"},

            {"items": [5], "name": "third"}

        ]

        concatenated = aggregator.aggregate(results, "concat")

        assert concatenated["items"] == [1, 2, 3, 4, 5]

    def test_concat_specific_fields(self, aggregator):
        """Test concatenating specific fields."""

        results = [

            {"keep": [1], "ignore": [10]},

            {"keep": [2], "ignore": [20]}

        ]

        config = {"concat_fields": ["keep"]}

        concatenated = aggregator.aggregate(results, "concat", config)

        assert concatenated["keep"] == [1, 2]

    def test_concat_preserves_non_arrays(self, aggregator):
        """Test that non-array fields from first result are preserved."""

        results = [

            {"items": [1], "status": "original"},

            {"items": [2], "status": "should_not_appear"}

        ]

        concatenated = aggregator.aggregate(results, "concat")

        assert concatenated["items"] == [1, 2]

        assert concatenated["status"] == "original"

    def test_concat_empty(self, aggregator):
        """Test concat with empty results."""

        result = aggregator.aggregate([], "concat")

        assert result == {}


class TestResultAggregatorCustom:
    """Test suite for custom aggregation strategy."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_custom_aggregator(self, aggregator):
        """Test using custom aggregator function."""

        def sum_values(results):
            total = sum(r.get("value", 0) for r in results)

            return {"total": total, "count": len(results)}

        aggregator.register_custom_aggregator("sum_values", sum_values)

        results = [

            {"value": 10},

            {"value": 20},

            {"value": 30}

        ]

        config = {"custom_aggregator": "sum_values"}

        aggregated = aggregator.aggregate(results, "custom", config)

        assert aggregated["total"] == 60

        assert aggregated["count"] == 3

    def test_custom_aggregator_not_registered(self, aggregator):
        """Test error when custom aggregator not registered."""

        config = {"custom_aggregator": "nonexistent"}

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate([{}], "custom", config)

        assert "nonexistent" in str(exc_info.value)

    def test_custom_aggregator_no_name(self, aggregator):
        """Test error when custom_aggregator not specified."""

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate([{}], "custom", {})

        assert "custom_aggregator" in str(exc_info.value)


class TestResultAggregatorMetadata:
    """Test suite for aggregation with metadata."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_aggregate_with_metadata(self, aggregator):
        """Test aggregation includes metadata."""

        results = [

            {"data": "a"},

            {"data": "b"}

        ]

        config = {"source_nodes": ["node_1", "node_2"]}

        aggregated = aggregator.aggregate_with_metadata(results, "merge", config)

        assert "_aggregation_metadata" in aggregated

        assert aggregated["_aggregation_metadata"]["strategy"] == "merge"

        assert aggregated["_aggregation_metadata"]["source_count"] == 2

        assert aggregated["_aggregation_metadata"]["source_nodes"] == ["node_1", "node_2"]


class TestResultAggregatorUnknownStrategy:
    """Test suite for unknown strategy handling."""

    @pytest.fixture
    def aggregator(self):
        """Create ResultAggregator instance."""

        return ResultAggregator(workflow_id="test")

    def test_unknown_strategy(self, aggregator):
        """Test error on unknown strategy."""

        with pytest.raises(AggregationError) as exc_info:
            aggregator.aggregate([{}], "nonexistent_strategy")

        assert "Unknown aggregation strategy" in str(exc_info.value)

