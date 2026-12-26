"""Tests for the basic tools MCP server (calculations, dates, units, counting)."""

import asyncio
import time
from datetime import datetime
from typing import Any, Dict
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("mcp")

from agent_framework.basic_tools_server import build_server  # noqa: E402
from agent_framework.core.mcp_tools import MCPToolManager, load_mcp_config  # noqa: E402

TOOLS = {
    "calculate",
    "aggregate",
    "current_time",
    "date_calculate",
    "convert_time",
    "convert_units",
    "text_stats",
    "compare_lists",
}


@pytest.fixture(scope="module")
def manager() -> Any:
    with MCPToolManager(load_mcp_config({"basic-tools": build_server()})) as manager:
        yield manager


@pytest.fixture
def call(manager: MCPToolManager) -> Any:
    def call(tool: str, **arguments: Any) -> Dict[str, Any]:
        (spec,) = manager.resolve([{"server": "basic-tools", "tool": tool}])
        result = manager.call(spec, arguments)
        assert not result.is_error, result.text
        return result.output()

    return call


@pytest.fixture
def error(manager: MCPToolManager) -> Any:
    def error(tool: str, **arguments: Any) -> str:
        (spec,) = manager.resolve([{"server": "basic-tools", "tool": tool}])
        result = manager.call(spec, arguments)
        assert result.is_error, result.text
        return result.text

    return error


def test_every_tool_describes_itself_and_its_output() -> None:
    tools = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}
    assert set(tools) == TOOLS
    for tool in tools.values():
        assert tool.description and tool.output_schema and tool.output_schema["properties"]


class TestCalculate:
    @pytest.mark.parametrize(
        "expression, text",
        [
            ("0.1 + 0.2", "0.3"),
            ("10 + 34 × 341 ÷ 23", "514.086956521739130434782608696"),
            ("123456789012345678901234567890 * 987654321", None),
            ("2^200", str(2**200)),
            ("2 * 3 ^ 2", "18"),
            ("-2 ** 2", "-4"),
            ("200 * 15%", "30"),
            ("10% - 3", "-2.9"),
            ("1_000 + 1e3", "2000"),
            ("1/3 * 3", "1"),
            ("1/3", "0." + "3" * 30),
            ("sqrt(2)", "1.41421356237309504880168872421"),
            ("round(2.5) + round(-2.5) + round(1.005, 2)", "1.01"),
            ("round(1234, -2)", "1200"),
            ("floor(-1.5) + ceil(1.2)", "0"),
            ("floor(log(8, 2)) + floor(8 ** (1/3))", "5"),
            ("floor(2**200 / 3)", str(2**200 // 3)),
            ("1/3 + round(2.2)", "2." + "3" * 29),
            ("mod(-7, 3)", "2"),
            ("mod(7.5, 2)", "1.5"),
            ("factorial(25)", "15511210043330985984000000"),
            ("max(1, 2, 3) - min(4, 5) + sum(1, 2) + abs(-1)", "3"),
            ("ln(exp(2)) + log10(1000)", "5"),
            ("round(pi * 2 ** 2, 4)", "12.5664"),
        ],
    )
    def test_expressions(self, call: Any, expression: str, text: Any) -> None:
        (result,) = call("calculate", expressions=[expression])["results"]
        if text is None:
            text = str(eval(expression))
        assert result["text"] == text
        assert result["value"] == pytest.approx(float(text))

    @pytest.mark.parametrize(
        "expression, problem",
        [
            ("1 / 0", "division by zero"),
            ("0 / 0", "division by zero"),
            ("mod(1, 0)", "division by zero"),
            ("9**9**9", "too large"),
            ("factorial(1000)", "0 to 166"),
            ("0.1 ** 9999", "too close to zero"),
            ("sqrt(-1)", "no real value"),
            ("1,000 + 1", "thousands separators"),
            ("10 % 3", "mod(a, b)"),
            ("7 // 2", "floor(a / b)"),
            ("2 +", "valid arithmetic"),
            ("(" * 400, "valid arithmetic"),
            ("", "valid arithmetic"),
            ("1" * 1001, "at most 1000 characters"),
            ("round()", "takes 1 to 2"),
            ("__import__('os').getcwd()", "not supported"),
            ("(1).__class__", "not supported"),
            ("open('x')", "not supported"),
            ("[1 for _ in range(9)]", "not supported"),
            ("True + 1", "not supported"),
            ("5 €", "use digits"),
        ],
    )
    def test_what_it_refuses(self, error: Any, expression: str, problem: str) -> None:
        assert problem in error("calculate", expressions=[expression])

    def test_costly_expressions_end_quickly(self, manager: MCPToolManager) -> None:
        (spec,) = manager.resolve([{"server": "basic-tools", "tool": "calculate"}])
        started = time.monotonic()
        for expression in ("9**9**9", "1.0000001**(10**8 + 0.1)", "-" * 999 + "1", "exp(" * 90):
            manager.call(spec, {"expressions": [expression] * 100})
        assert time.monotonic() - started < 10


class TestAggregate:
    def test_statistics(self, call: Any) -> None:
        result = call("aggregate", numbers=[0.1, 0.2, 0.3, 4], percentiles=[0, 25, 100])
        assert (result["count"], result["sum"], result["mean"]) == (4, 4.6, 1.15)
        assert (result["median"], result["minimum"], result["maximum"]) == (0.25, 0.1, 4)
        assert result["range"] == 3.9
        assert result["standard_deviation_sample"] == pytest.approx(1.901753, abs=1e-6)
        assert result["standard_deviation_population"] == pytest.approx(1.646967, abs=1e-6)
        assert [p["value"] for p in result["percentiles"]] == [0.1, 0.175, 4]

    def test_one_number_has_no_sample_deviation(self, call: Any) -> None:
        result = call("aggregate", numbers=[5])
        assert result["standard_deviation_sample"] is None and result["median"] == 5

    def test_what_it_refuses(self, error: Any) -> None:
        assert "1 to 10000 numbers" in error("aggregate", numbers=[])
        assert "0 to 100" in error("aggregate", numbers=[1], percentiles=[101])
        assert "below 10**300" in error("aggregate", numbers=[10**400])


class TestCurrentTime:
    def test_in_a_time_zone(self, call: Any) -> None:
        before = datetime.now(ZoneInfo("Asia/Tokyo")).replace(microsecond=0)
        now = call("current_time", timezone="Asia/Tokyo")
        moment = datetime.fromisoformat(now["datetime"])
        assert 0 <= (moment - before).total_seconds() < 30
        assert (now["timezone"], now["utc_offset"]) == ("Asia/Tokyo", "+09:00")
        assert now["weekday"] == moment.strftime("%A")
        assert now["iso_week"] == moment.strftime("%G-W%V")

    def test_the_default_is_the_computers_and_named(
        self, call: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        now = call("current_time")
        assert (now["timezone"], now["utc_offset"]) == ("Asia/Kolkata", "+05:30")

    def test_an_unknown_zone_gets_suggestions(self, error: Any) -> None:
        assert "America/New_York" in error("current_time", timezone="new york")
        assert "Europe/Berlin" in error("current_time", timezone="Atlantis")
        assert "Unknown time zone" in error("current_time", timezone="../etc/passwd")


class TestDates:
    @pytest.mark.parametrize(
        "start, added, end",
        [
            ("2024-01-31", {"months": 1}, "2024-02-29"),
            ("2025-01-31", {"months": 1}, "2025-02-28"),
            ("2024-02-29", {"years": 1}, "2025-02-28"),
            ("2026-02-11", {"days": 100}, "2026-05-22"),
            ("2026-01-01", {"days": -1}, "2025-12-31"),
            ("2026-01-15", {"months": -1, "weeks": 1}, "2025-12-22"),
            ("2026-12-25", {"business_days": 1}, "2026-12-28"),  # from a Friday
            ("2026-12-28", {"business_days": -1}, "2026-12-25"),
            ("2026-12-26", {"business_days": 5}, "2027-01-01"),  # from a Saturday
        ],
    )
    def test_add(self, call: Any, start: str, added: Dict[str, int], end: str) -> None:
        assert call("date_calculate", operation="add", date=start, **added)["end_date"] == end

    def test_difference(self, call: Any) -> None:
        span = call(
            "date_calculate", operation="difference", date="2024-02-28", end_date="2025-03-01"
        )
        assert span["days"] == 367
        assert (span["years"], span["months"], span["remaining_days"]) == (1, 0, 1)
        assert (span["start_weekday"], span["end_weekday"]) == ("Wednesday", "Saturday")

    def test_business_days_leave_out_weekends_and_holidays(self, call: Any) -> None:
        def business(start: str, end: str, **options: Any) -> Any:
            span = call(
                "date_calculate", operation="difference", date=start, end_date=end, **options
            )
            return span["business_days"], span["business_days_inclusive"]

        assert business("2026-12-21", "2027-01-04") == (10, 11)  # Monday to Monday
        assert business("2026-12-21", "2027-01-04", holidays=["2026-12-25", "2026-12-26"]) == (
            9,
            10,
        )
        assert business("2027-01-04", "2026-12-21") == (-10, 11)
        assert business("2026-12-26", "2026-12-27") == (0, 0)
        added = call(
            "date_calculate",
            operation="add",
            date="2026-12-24",
            business_days=1,
            holidays=["2026-12-25"],
        )
        assert (added["end_date"], added["business_days"]) == ("2026-12-28", 1)

    @pytest.mark.parametrize(
        "period, start, end",
        [
            ("week", "2024-02-26", "2024-03-03"),
            ("month", "2024-02-01", "2024-02-29"),
            ("quarter", "2024-01-01", "2024-03-31"),
            ("year", "2024-01-01", "2024-12-31"),
        ],
    )
    def test_period(self, call: Any, period: str, start: str, end: str) -> None:
        span = call("date_calculate", operation="period", date="2024-02-29", period=period)
        assert (span["start_date"], span["end_date"]) == (start, end)

    def test_what_it_refuses(self, error: Any) -> None:
        def refused(**arguments: Any) -> str:
            return str(error("date_calculate", **arguments))

        assert "a day that exists" in refused(operation="add", date="2025-02-29")
        assert "YYYY-MM-DD" in refused(operation="add", date="03/04/2025")
        assert "needs end_date" in refused(operation="difference", date="2025-01-01")
        assert "take none" in refused(operation="add", date="2025-01-01", end_date="2025-01-02")
        assert "adds nothing" in refused(operation="period", date="2025-01-01", days=1)
        assert "years 1 to 9999" in refused(operation="add", date="2025-01-01", years=9000)
        assert "years 1 to 9999" in refused(operation="add", date="2025-01-01", days=10**12)
        assert "At most" in refused(operation="add", date="2025-01-01", business_days=10**9)


class TestConvertTime:
    def test_with_the_offsets_of_the_date(self, call: Any) -> None:
        def new_york(moment: str) -> Any:
            return call(
                "convert_time",
                datetime=moment,
                from_timezone="Europe/Berlin",
                to_timezone="America/New_York",
            )

        winter, between = new_york("2026-01-15T14:00"), new_york("2026-03-20T14:00")
        assert (winter["to_datetime"], winter["note"]) == ("2026-01-15T08:00:00-05:00", "")
        assert (winter["hours_difference"], between["hours_difference"]) == (-6, -5)
        assert new_york("2026-01-15T03:00")["to_weekday"] == "Wednesday"

    def test_a_given_offset(self, call: Any) -> None:
        result = call("convert_time", datetime="2026-07-01T12:00+05:30", to_timezone="UTC")
        assert result["to_datetime"] == "2026-07-01T06:30:00+00:00"
        assert result["from_timezone"] == "UTC+05:30"

    def test_the_default_is_the_computers_and_named(
        self, call: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        result = call("convert_time", datetime="2026-07-01T12:00", to_timezone="UTC")
        assert (result["from_timezone"], result["to_time"]) == ("Asia/Tokyo", "03:00:00")

    def test_a_repeated_time_is_reported(self, call: Any) -> None:
        result = call(
            "convert_time",
            datetime="2026-10-25T02:30",
            from_timezone="Europe/Berlin",
            to_timezone="UTC",
        )
        assert result["to_datetime"] == "2026-10-25T00:30:00+00:00"
        assert "occurs twice" in result["note"] and "2026-10-25T01:30:00+00:00" in result["note"]

    def test_what_it_refuses(self, error: Any) -> None:
        def refused(moment: str, zone: str = "Europe/Berlin") -> str:
            return str(
                error("convert_time", datetime=moment, from_timezone=zone, to_timezone="UTC")
            )

        skipped = refused("2026-03-29T02:30")
        assert "does not exist" in skipped and "2026-03-29T03:30:00+02:00" in skipped
        assert "not both" in refused("2026-03-29T12:00+01:00")
        assert "YYYY-MM-DDTHH:MM" in refused("tomorrow at noon")
        assert "years 1 to 9999" in refused("0001-01-01T00:00", "Asia/Tokyo")


class TestConvertUnits:
    @pytest.mark.parametrize(
        "value, source, target, text",
        [
            (100, "miles", "km", "160.9344"),
            (1, "lb", "g", "453.59237"),
            (72, "°F", "C", "22.2222222222222222222222222222"),
            (-40, "celsius", "fahrenheit", "-40"),
            (0, "K", "C", "-273.15"),
            (-459.67, "F", "K", "0"),
            (1, "GiB", "MB", "1073.741824"),
            (100, "Mbit", "MB", "12.5"),
            (100, "Mb", "MB", "12.5"),
            (2, "gallon", "l", "7.570823568"),
            (1, "imp_gal", "imp_pt", "8"),
            (1, "Fluid Ounce", "ml", "29.5735295625"),
            (1, "KM", "m", "1000"),
        ],
    )
    def test_conversions(self, call: Any, value: Any, source: str, target: str, text: str) -> None:
        result = call("convert_units", value=value, from_unit=source, to_unit=target)
        assert result["text"] == text and result["value"] == pytest.approx(float(text))

    def test_what_it_refuses(self, error: Any) -> None:
        def refused(value: float, source: str, target: str) -> str:
            return str(error("convert_units", value=value, from_unit=source, to_unit=target))

        assert "Can't convert length (km) to mass (kg)" in refused(1, "km", "kg")
        assert "Unknown unit 'parsec'" in refused(1, "parsec", "km")
        assert "MB or Mbit" in refused(1, "mb", "kB")
        assert "absolute zero" in refused(-300, "C", "K")


class TestTextStats:
    def test_counts(self, call: Any) -> None:
        result = call("text_stats", text="Hello, World!\nZwölf Bären\n\nEnd", find=["l", "o"])
        assert (result["characters"], result["characters_without_spaces"]) == (30, 25)
        assert (result["words"], result["lines"], result["paragraphs"]) == (5, 4, 2)
        assert result["bytes"] == 32
        assert [o["count"] for o in result["occurrences"]] == [4, 2]

    def test_occurrences(self, call: Any, error: Any) -> None:
        text = "Strawberry R"
        for ignore_case, count in ((False, 3), (True, 4)):
            result = call("text_stats", text=text, find=["r"], ignore_case=ignore_case)
            assert result["occurrences"] == [{"text": "r", "count": count}]
        assert "not empty" in error("text_stats", text=text, find=[""])

    def test_a_composed_character_counts_once(self, call: Any) -> None:
        result = call("text_stats", text="cafe\u0301", find=["é"])
        assert (result["characters"], result["bytes"]) == (4, 6)
        assert result["occurrences"][0]["count"] == 1

    def test_an_empty_text(self, call: Any) -> None:
        result = call("text_stats", text="")
        assert (result["characters"], result["words"], result["lines"]) == (0, 0, 0)


class TestCompareLists:
    def test_two_lists(self, call: Any) -> None:
        result = call("compare_lists", first=["b", "a", "b", 1], second=["c", "a", "1"])
        assert result["first_unique"] == ["b", "a", 1]
        assert result["first_duplicates"] == [{"item": "b", "count": 2}]
        assert result["in_both"] == ["a"]
        assert (result["only_in_first"], result["only_in_second"]) == (["b", 1], ["c", "1"])
        assert result["union"] == ["b", "a", 1, "c", "1"]
        assert result["counts"]["first"] == 4 and result["counts"]["union"] == 5

    def test_sorting_and_case(self, call: Any) -> None:
        items = ["b", 10, "A", 9.5, "a "]
        result = call("compare_lists", first=items, sort="ascending", ignore_case=True)
        assert result["first_unique"] == [9.5, 10, "A", "b"]
        result = call("compare_lists", first=items, sort="descending")
        assert result["first_unique"] == ["b", "a ", "A", 10, 9.5]

    def test_no_items(self, call: Any) -> None:
        assert call("compare_lists", first=[])["union"] == []
