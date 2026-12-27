"""Exact tools for what LLMs are commonly bad at, as an MCP server: arithmetic, dates, units, counting.

Every project has it: the bundled ``mcp.json`` starts it as ``basic-tools`` over stdio
(``python -m agent_framework.basic_tools_server``), and the workflow builder may choose its
tools. They have no side effects and use neither the network nor files. Invalid input is a
``ToolError`` whose message says what to change.
"""

import ast
import calendar
import math
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_UP,
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    Underflow,
    localcontext,
)
from typing import Callable, Dict, List, Literal, Optional, Tuple, Union
from unicodedata import normalize
from zoneinfo import ZoneInfo, available_timezones

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from agent_framework.runtime.scheduler import local_timezone

#: The most expressions, numbers or list items of one call, and characters of an expression
MAX_EXPRESSIONS = 100
MAX_ITEMS = 10_000
MAX_EXPRESSION_CHARS = 1_000
#: The most business days to add
MAX_BUSINESS_DAYS = 10_000
#: Results of 10**300 and more are refused: they fit no JSON number, and take long to compute
MAX_EXPONENT = 300
#: Digits of a result that has no exact decimal value (1/3), and digits calculated with:
#: enough for every whole number below the limit to be exact
SHOWN_DIGITS = 30
DIGITS = MAX_EXPONENT + 20

Number = Union[int, float]
Item = Union[str, int, float]


# ---------------------------------------------------------------- arithmetic


def _context() -> Context:
    return Context(
        prec=DIGITS,
        rounding=ROUND_HALF_UP,
        Emax=MAX_EXPONENT,
        Emin=-MAX_EXPONENT,
        traps=[InvalidOperation, DivisionByZero, Overflow, Underflow],
    )


def _modulo(context: Context, a: Decimal, b: Decimal) -> Decimal:
    remainder = context.remainder(a, b)
    return remainder + b if remainder and (remainder < 0) != (b < 0) else remainder


def _log(context: Context, x: Decimal, base: Optional[Decimal] = None) -> Decimal:
    if base is None:
        return context.ln(x)
    return context.divide(context.ln(x), context.ln(base))


def _factorial(context: Context, n: Decimal) -> Decimal:
    if n != n.to_integral_value() or not 0 <= n <= 166:
        raise ToolError("factorial takes a whole number from 0 to 166")
    return Decimal(math.factorial(int(n)))


def _round(context: Context, x: Decimal, places: Decimal = Decimal(0)) -> Decimal:
    if places != places.to_integral_value() or abs(places) > SHOWN_DIGITS:
        raise ToolError(f"round takes whole decimal places from -{SHOWN_DIGITS} to {SHOWN_DIGITS}")
    return _to_places(x, int(places), ROUND_HALF_UP)


def _to_places(x: Decimal, places: int, rounding: str) -> Decimal:
    # Without the last digits an inexact step got wrong: log(8, 2) is 3, not 2.99...
    x = Context(prec=MAX_EXPONENT, rounding=ROUND_HALF_UP).plus(x)
    if int(x.as_tuple().exponent) >= -places:
        return x
    shifted = x.scaleb(places, Context(prec=DIGITS)).to_integral_value(rounding)
    return shifted.scaleb(-places, Context(prec=DIGITS))


def _sum(context: Context, *values: Decimal) -> Decimal:
    total = Decimal(0)
    for value in values:
        total = context.add(total, value)
    return total


#: What an expression may call: the function, and its least and most arguments
FUNCTIONS: Dict[str, Tuple[Callable[..., Decimal], int, int]] = {
    "abs": (lambda context, x: abs(x), 1, 1),
    "ceil": (lambda context, x: _to_places(x, 0, ROUND_CEILING), 1, 1),
    "exp": (lambda context, x: context.exp(x), 1, 1),
    "factorial": (_factorial, 1, 1),
    "floor": (lambda context, x: _to_places(x, 0, ROUND_FLOOR), 1, 1),
    "ln": (lambda context, x: context.ln(x), 1, 1),
    "log": (_log, 1, 2),
    "log10": (lambda context, x: context.log10(x), 1, 1),
    "max": (lambda context, *values: max(values), 1, MAX_ITEMS),
    "min": (lambda context, *values: min(values), 1, MAX_ITEMS),
    "mod": (_modulo, 2, 2),
    "round": (_round, 1, 2),
    "sqrt": (lambda context, x: context.sqrt(x), 1, 1),
    "sum": (_sum, 1, MAX_ITEMS),
}
#: Functions whose result has an exact decimal value, whatever their arguments had
_ROUNDING = {"ceil", "floor", "round"}
CONSTANTS = {
    "pi": Decimal("3.14159265358979323846264338327950288419716939937510"),
    "e": Decimal("2.71828182845904523536028747135266249775724709369995"),
}
_OPERATORS: Dict[type, Callable[[Context, Decimal, Decimal], Decimal]] = {
    ast.Add: lambda context, a, b: context.add(a, b),
    ast.Sub: lambda context, a, b: context.subtract(a, b),
    ast.Mult: lambda context, a, b: context.multiply(a, b),
    ast.Div: lambda context, a, b: context.divide(a, b),
    ast.Pow: lambda context, a, b: context.power(a, b),
}
_WRITTEN = str.maketrans({"×": "*", "·": "*", "÷": "/", "−": "-", "–": "-", "^": "**"})
_PERCENT = re.compile(r"(?<![\w.])(\d[\d_]*(?:\.\d*)?|\.\d+)\s*%(?!\s*[\w(.])")


def _evaluate(expression: str) -> Decimal:  # noqa: C901
    """The value of an arithmetic expression: numbers, operators and :data:`FUNCTIONS` only.

    Raises:
        ToolError: It is something else, or has no (or too large a) value
    """
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise ToolError(f"An expression has at most {MAX_EXPRESSION_CHARS} characters")
    source = _PERCENT.sub(r"(\1/100)", expression.translate(_WRITTEN).strip())
    where = f"Can't calculate '{expression}'"
    if not source.isascii():
        raise ToolError(f"{where}: use digits, + - * / ** ( ) and {', '.join(FUNCTIONS)}")
    context = _context()

    def value(node: ast.expr) -> Decimal:
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            # From the text: as a float, 0.1 is another number
            return context.create_decimal(
                source[node.col_offset : node.end_col_offset].replace("_", "")
            )
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            operand = value(node.operand)
            return operand.copy_negate() if isinstance(node.op, ast.USub) else operand
        if isinstance(node, ast.BinOp):
            if type(node.op) in _OPERATORS:
                left, right = value(node.left), value(node.right)
                if isinstance(node.op, ast.Div) and not right:
                    raise ToolError(f"{where}: division by zero")
                return _OPERATORS[type(node.op)](context, left, right)
            if isinstance(node.op, ast.Mod):
                raise ToolError(
                    f"{where}: % is a percentage after a number (200 * 15%); "
                    "for a remainder use mod(a, b)"
                )
            if isinstance(node.op, ast.FloorDiv):
                raise ToolError(f"{where}: use floor(a / b) instead of //")
        if isinstance(node, ast.Name) and node.id in CONSTANTS:
            context.flags[Inexact] = True
            return CONSTANTS[node.id]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            name = node.func.id
            if name in FUNCTIONS:
                function, least, most = FUNCTIONS[name]
                if not least <= len(node.args) <= most:
                    count = str(least) if least == most else f"{least} to {most}"
                    raise ToolError(f"{where}: {name} takes {count} argument(s)")
                inexact = context.flags[Inexact]
                arguments = [value(argument) for argument in node.args]
                if name == "mod" and not arguments[1]:
                    raise ToolError(f"{where}: division by zero")
                result = function(context, *arguments)
                if name in _ROUNDING:
                    context.flags[Inexact] = inexact
                return result
        if isinstance(node, ast.Tuple):
            raise ToolError(
                f"{where}: write numbers without thousands separators (1000, not 1,000)"
            )
        part = source[node.col_offset : node.end_col_offset]
        raise ToolError(
            f"{where}: '{part}' is not supported. Use numbers, + - * / **, parentheses, "
            f"{', '.join(CONSTANTS)} and the functions {', '.join(FUNCTIONS)}"
        )

    try:
        with localcontext(context) as context:
            tree = ast.parse(source, mode="eval")
            result = value(tree.body)
            if context.flags[Inexact]:
                result = Context(prec=SHOWN_DIGITS, rounding=ROUND_HALF_UP).plus(result)
            return result
    except (SyntaxError, ValueError, MemoryError, RecursionError) as e:
        raise ToolError(f"{where}: it isn't a valid arithmetic expression") from e
    except Overflow as e:
        raise ToolError(f"{where}: a result is too large (10**{MAX_EXPONENT} or more)") from e
    except Underflow as e:
        raise ToolError(f"{where}: a result is too close to zero") from e
    except DecimalException as e:
        raise ToolError(
            f"{where}: it has no real value (e.g. the root or logarithm of a negative number)"
        ) from e


def _text(value: Decimal) -> str:
    """All digits of a value, without trailing zeros; tiny and huge inexact ones as 1.5E-40."""
    if not value:
        return "0"
    value = value.normalize(Context(prec=DIGITS))
    return f"{value:f}" if value.adjusted() > -SHOWN_DIGITS else str(value)


def _decimals(numbers: List[Number], name: str) -> List[Decimal]:
    if not 1 <= len(numbers) <= MAX_ITEMS:
        raise ToolError(f"{name} takes 1 to {MAX_ITEMS} numbers, not {len(numbers)}")
    # Not math.isfinite, which fails for whole numbers no float can hold
    if not all(abs(n) < 10**MAX_EXPONENT for n in numbers):
        raise ToolError(f"{name} takes numbers below 10**{MAX_EXPONENT} only")
    return [Decimal(repr(n)) for n in numbers]


def _float(value: Decimal) -> float:
    if not math.isfinite(result := float(value)):
        raise ToolError("The result is too large")
    return result


class Calculated(BaseModel):
    expression: str
    value: float
    text: str = Field(
        description=f"The value with every digit; {SHOWN_DIGITS} digits if it has no exact one (1/3)"
    )


class Calculation(BaseModel):
    results: List[Calculated]


class Percentile(BaseModel):
    percentile: float
    value: float


class Aggregate(BaseModel):
    count: int
    sum: float
    mean: float
    median: float
    minimum: float
    maximum: float
    range: float
    standard_deviation_population: float
    standard_deviation_sample: Optional[float] = Field(description="null for a single number")
    percentiles: List[Percentile]


def calculate(expressions: List[str]) -> Calculation:
    """Calculate arithmetic expressions exactly, in decimal. Use it for every calculation that matters, several at once.

    Operators: + - * / ** (power) and parentheses; 15% is 0.15, so 200 * 15% is 30.
    Functions: abs, ceil, exp, factorial, floor, ln, log(x, base), log10, max, min, mod(a, b),
    round(x, places) (halves away from zero), sqrt, sum. Constants: pi, e.
    Write numbers without thousands separators or units.

    Args:
        expressions: For example ["1249.99 * 3", "round(80 / 7, 2)", "sqrt(2)"]
    """
    if not 1 <= len(expressions) <= MAX_EXPRESSIONS:
        raise ToolError(f"calculate takes 1 to {MAX_EXPRESSIONS} expressions")
    results = [(expression, _evaluate(expression)) for expression in expressions]
    return Calculation(
        results=[Calculated(expression=e, value=_float(v), text=_text(v)) for e, v in results]
    )


def aggregate(numbers: List[Number], percentiles: Optional[List[float]] = None) -> Aggregate:
    """Sum, mean, median, minimum, maximum, standard deviation and percentiles of a list of numbers.

    Args:
        numbers: The numbers, in any order
        percentiles: Percentiles to calculate, from 0 to 100, for example [90, 95]
            (interpolated between the two nearest numbers)
    """
    values = sorted(_decimals(numbers, "aggregate"))
    if any(not 0 <= p <= 100 for p in percentiles or []):
        raise ToolError("Percentiles are from 0 to 100")
    count = len(values)

    def percentile(p: Decimal) -> Decimal:
        position = p / 100 * (count - 1)
        low = int(position)
        high = min(low + 1, count - 1)
        return values[low] + (values[high] - values[low]) * (position - low)

    with localcontext(Context(prec=50)):
        total = sum(values, Decimal(0))
        mean = total / count
        squares = sum(((v - mean) ** 2 for v in values), Decimal(0))
        return Aggregate(
            count=count,
            sum=_float(total),
            mean=_float(mean),
            median=_float(percentile(Decimal(50))),
            minimum=_float(values[0]),
            maximum=_float(values[-1]),
            range=_float(values[-1] - values[0]),
            standard_deviation_population=_float((squares / count).sqrt()),
            standard_deviation_sample=(
                _float((squares / (count - 1)).sqrt()) if count > 1 else None
            ),
            percentiles=[
                Percentile(percentile=p, value=_float(percentile(Decimal(repr(p)))))
                for p in percentiles or []
            ],
        )


# ---------------------------------------------------------------- dates and times


class Now(BaseModel):
    datetime: str
    date: str
    time: str
    timezone: str
    utc_offset: str
    weekday: str
    iso_week: str
    quarter: int
    day_of_year: int


class DateSpan(BaseModel):
    """A span of days: every operation of ``date_calculate`` answers with one."""

    start_date: str
    start_weekday: str
    end_date: str
    end_weekday: str
    days: int = Field(description="From start to end, the start not counted; negative if before")
    years: int = Field(description="The same span as years, months and remaining days")
    months: int
    remaining_days: int
    business_days: int = Field(description="Business days after the start, up to the end")
    business_days_inclusive: int = Field(description="Business days with both start and end")


class ConvertedTime(BaseModel):
    from_datetime: str
    from_timezone: str
    to_datetime: str
    to_date: str
    to_time: str
    to_weekday: str
    to_timezone: str
    hours_difference: float = Field(description="How far the target zone is ahead")
    note: str = Field(description="What is ambiguous about the time, else empty")


def _zone(name: Optional[str]) -> ZoneInfo:
    """The zone of this name; the computer's without one."""
    if name is None:
        return ZoneInfo(local_timezone())
    zones = available_timezones()
    if name not in zones:
        wanted = name.strip().replace(" ", "_").lower()
        near = sorted(z for z in zones if wanted and wanted in z.lower())[:5]
        raise ToolError(
            f"Unknown time zone '{name}': "
            + (
                f"did you mean {', '.join(near)}?"
                if near
                else "use an IANA name like Europe/Berlin"
            )
        )
    return ZoneInfo(name)


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as e:
        raise ToolError(f"'{value}' is not a date: use YYYY-MM-DD, a day that exists") from e


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds" if moment.microsecond else "seconds")


def _add_months(day: date, months: int) -> date:
    """The same day of another month, or that month's last day."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    if not date.min.year <= year <= date.max.year:
        raise OverflowError
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _business_days(first: date, last: date, holidays: List[date]) -> int:
    """The business days from ``first`` to ``last``, both included."""
    if last < first:
        return 0
    weeks, rest = divmod((last - first).days + 1, 7)
    count = weeks * 5 + sum((first.weekday() + i) % 7 < 5 for i in range(rest))
    return count - sum(first <= h <= last and h.weekday() < 5 for h in set(holidays))


def _add_business_days(day: date, days: int, holidays: List[date]) -> date:
    if abs(days) > MAX_BUSINESS_DAYS:
        raise ToolError(f"At most {MAX_BUSINESS_DAYS} business days")
    step = timedelta(days=1 if days > 0 else -1)
    off = set(holidays)
    while days:
        day += step
        if day.weekday() < 5 and day not in off:
            days -= step.days
    return day


def _span(start: date, end: date, holidays: List[date]) -> DateSpan:
    sign = 1 if start <= end else -1
    low, high = min(start, end), max(start, end)
    months = (high.year - low.year) * 12 + high.month - low.month
    if _add_months(low, months) > high:
        months -= 1
    rest = (high - _add_months(low, months)).days
    inclusive = _business_days(low, high, holidays)
    return DateSpan(
        start_date=start.isoformat(),
        start_weekday=calendar.day_name[start.weekday()],
        end_date=end.isoformat(),
        end_weekday=calendar.day_name[end.weekday()],
        days=(end - start).days,
        years=sign * (months // 12),
        months=sign * (months % 12),
        remaining_days=sign * rest,
        business_days=sign * (inclusive - _business_days(start, start, holidays)),
        business_days_inclusive=inclusive,
    )


def current_time(timezone: Optional[str] = None) -> Now:
    """The current date and time, with weekday, ISO week and quarter. Use it whenever a task depends on today or now.

    Args:
        timezone: An IANA name like "Europe/Berlin"; without it, the time zone of the
            computer this runs on. The answer names the one used.
    """
    zone = _zone(timezone)
    now = datetime.now(UTC).astimezone(zone)
    year, week, _ = now.isocalendar()
    return Now(
        datetime=now.isoformat(timespec="seconds"),
        date=now.date().isoformat(),
        time=now.strftime("%H:%M:%S"),
        timezone=str(zone),
        utc_offset=now.isoformat()[-6:],
        weekday=calendar.day_name[now.weekday()],
        iso_week=f"{year}-W{week:02}",
        quarter=(now.month + 2) // 3,
        day_of_year=now.timetuple().tm_yday,
    )


def date_calculate(
    operation: Literal["add", "difference", "period"],
    date: str,
    end_date: Optional[str] = None,
    years: int = 0,
    months: int = 0,
    weeks: int = 0,
    days: int = 0,
    business_days: int = 0,
    period: Literal["week", "month", "quarter", "year"] = "month",
    holidays: Optional[List[str]] = None,
) -> DateSpan:
    """Date arithmetic: add to a date, the time between two dates, or the first and last day of a period.

    - "add": end_date is date plus years, months, weeks, days, then business_days
      (negative to go back). A day the month lacks becomes its last: January 31 plus
      1 month is the last day of February.
    - "difference": from date to end_date in days, business days, and years, months and days.
    - "period": the first and last day of the week (Monday to Sunday), month, quarter or
      year that date is in.

    Business days are Monday to Friday except the holidays given.

    Args:
        operation: "add", "difference" or "period"
        date: YYYY-MM-DD
        end_date: YYYY-MM-DD, for "difference" only
        years: For "add"
        months: For "add"
        weeks: For "add"
        days: For "add"
        business_days: For "add"
        period: For "period"
        holidays: Dates that are no business days, YYYY-MM-DD
    """
    start = _date(date)
    off = [_date(h) for h in holidays or []]
    added = any((years, months, weeks, days, business_days))
    if (operation == "difference") != (end_date is not None):
        raise ToolError('"difference" needs end_date, the other operations take none')
    if added and operation != "add":
        raise ToolError(f'"{operation}" adds nothing: use the operation "add"')
    try:
        if end_date is not None:
            end = _date(end_date)
        elif operation == "add":
            end = _add_months(start, years * 12 + months) + timedelta(weeks=weeks, days=days)
            end = _add_business_days(end, business_days, off)
        elif period == "week":
            start -= timedelta(days=start.weekday())
            end = start + timedelta(days=6)
        else:
            length = {"month": 1, "quarter": 3, "year": 12}[period]
            start = start.replace(month=(start.month - 1) // length * length + 1, day=1)
            last = start.replace(month=start.month + length - 1)
            end = last.replace(day=calendar.monthrange(last.year, last.month)[1])
        return _span(start, end, off)
    except OverflowError as e:
        raise ToolError("The result is outside the years 1 to 9999") from e


def convert_time(
    datetime: str, to_timezone: Optional[str] = None, from_timezone: Optional[str] = None
) -> ConvertedTime:
    """Convert a date and time from one time zone to another, with the daylight saving time of that date.

    Args:
        datetime: Like "2026-03-29T14:30", or with an offset: "2026-03-29T14:30+02:00"
        to_timezone: An IANA name like "America/New_York"
        from_timezone: The same, unless datetime has an offset. Without one of the two time
            zones, it is that of the computer this runs on; the answer names both.
    """
    return _convert(datetime, _zone(to_timezone), from_timezone)


def _convert(text: str, target: ZoneInfo, from_timezone: Optional[str]) -> ConvertedTime:
    try:
        given = datetime.fromisoformat(text.strip())
    except ValueError as e:
        raise ToolError(f"'{text}' is not a date and time that exists: use YYYY-MM-DDTHH:MM") from e
    if given.tzinfo is not None and from_timezone is not None:
        raise ToolError("Give either an offset in datetime or from_timezone, not both")
    note = ""
    try:
        if given.tzinfo is None:
            zone = _zone(from_timezone)
            source, name = given.replace(tzinfo=zone), str(zone)
            if source.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != given:
                raise ToolError(
                    f"{text} does not exist in {name}: the clocks are set forward over it "
                    f"that day. {_iso(source.astimezone(UTC).astimezone(zone))} is the time "
                    "as far after the change"
                )
            later = source.replace(fold=1)
            if later.utcoffset() != source.utcoffset():
                note = (
                    f"{text} occurs twice in {name}, as the clocks are set back that day. This is "
                    f"the first; the second, {_iso(later)}, is {_iso(later.astimezone(target))} "
                    f"in {target}"
                )
        else:
            source, name = given, f"UTC{given.isoformat()[-6:]}"
            if not given.utcoffset():
                name = "UTC"
        converted = source.astimezone(target)
    except OverflowError as e:
        raise ToolError("The result is outside the years 1 to 9999") from e
    ahead = (converted.utcoffset() or timedelta()) - (source.utcoffset() or timedelta())
    return ConvertedTime(
        from_datetime=_iso(source),
        from_timezone=name,
        to_datetime=_iso(converted),
        to_date=converted.date().isoformat(),
        to_time=converted.time().isoformat(),
        to_weekday=calendar.day_name[converted.weekday()],
        to_timezone=str(target),
        hours_difference=ahead.total_seconds() / 3600,
        note=note,
    )


# ---------------------------------------------------------------- units

#: Per quantity, each unit's size in the first one, and its other names
UNITS: Dict[str, Dict[str, Tuple[str, str]]] = {
    "length": {
        "m": ("1", "meter meters metre metres"),
        "km": ("1000", "kilometer kilometers kilometre kilometres"),
        "cm": ("0.01", "centimeter centimeters centimetre centimetres"),
        "mm": ("0.001", "millimeter millimeters millimetre millimetres"),
        "um": ("0.000001", "µm μm micrometer micrometers micrometre micrometres"),
        "nm": ("0.000000001", "nanometer nanometers nanometre nanometres"),
        "in": ("0.0254", "inch inches"),
        "ft": ("0.3048", "foot feet"),
        "yd": ("0.9144", "yard yards"),
        "mi": ("1609.344", "mile miles"),
        "nmi": ("1852", "nautical_mile nautical_miles"),
    },
    "mass": {
        "kg": ("1", "kilogram kilograms"),
        "g": ("0.001", "gram grams"),
        "mg": ("0.000001", "milligram milligrams"),
        "ug": ("0.000000001", "µg μg microgram micrograms"),
        "t": ("1000", "tonne tonnes metric_ton metric_tons"),
        "lb": ("0.45359237", "lbs pound pounds"),
        "oz": ("0.028349523125", "ounce ounces"),
        "st": ("6.35029318", "stone stones"),
        "short_ton": ("907.18474", "short_tons us_ton us_tons"),
        "long_ton": ("1016.0469088", "long_tons imperial_ton imperial_tons"),
    },
    "volume": {
        "l": ("1", "L liter liters litre litres dm3"),
        "ml": ("0.001", "mL milliliter milliliters millilitre millilitres cm3"),
        "cl": ("0.01", "cL centiliter centiliters centilitre centilitres"),
        "m3": ("1000", "m³ cubic_meter cubic_meters cubic_metre cubic_metres"),
        "gal": ("3.785411784", "gallon gallons us_gallon us_gallons"),
        "qt": ("0.946352946", "quart quarts us_quart us_quarts"),
        "pt": ("0.473176473", "pint pints us_pint us_pints"),
        "cup": ("0.2365882365", "cups us_cup us_cups"),
        "fl_oz": ("0.0295735295625", "fluid_ounce fluid_ounces us_fl_oz"),
        "tbsp": ("0.01478676478125", "tablespoon tablespoons"),
        "tsp": ("0.00492892159375", "teaspoon teaspoons"),
        "imp_gal": ("4.54609", "imperial_gallon imperial_gallons"),
        "imp_pt": ("0.56826125", "imperial_pint imperial_pints"),
        "imp_fl_oz": ("0.0284130625", "imperial_fluid_ounce imperial_fluid_ounces"),
        "ft3": ("28.316846592", "ft³ cubic_foot cubic_feet"),
        "in3": ("0.016387064", "in³ cubic_inch cubic_inches"),
    },
    "data": {
        "B": ("1", "byte bytes"),
        **{
            f"{prefix}B": (str(1000**power), f"{prefix.upper()}B {name}byte {name}bytes")
            for power, (prefix, name) in enumerate(
                [("k", "kilo"), ("M", "mega"), ("G", "giga"), ("T", "tera"), ("P", "peta")], 1
            )
        },
        **{
            f"{prefix}iB": (str(1024**power), f"{name}byte {name}bytes")
            for power, (prefix, name) in enumerate(
                [("K", "kibi"), ("M", "mebi"), ("G", "gibi"), ("T", "tebi"), ("P", "pebi")], 1
            )
        },
        "bit": ("0.125", "bits"),
        "kbit": ("125", "kb kilobit kilobits"),
        "Mbit": ("125000", "Mb megabit megabits"),
        "Gbit": ("125000000", "Gb gigabit gigabits"),
        "Tbit": ("125000000000", "Tb terabit terabits"),
    },
    "temperature": {
        "C": ("", "°C celsius"),
        "F": ("", "°F fahrenheit"),
        "K": ("", "kelvin"),
    },
}
#: Every name of a unit: its quantity and symbol
_UNIT_NAMES = {
    alias: (quantity, unit)
    for quantity, units in UNITS.items()
    for unit, (_, aliases) in units.items()
    for alias in (unit, *aliases.split())
}
_ABSOLUTE_ZERO = Decimal("273.15")


class ConvertedUnit(BaseModel):
    value: float
    text: str = Field(description="The value with every digit, or 30 if it has more")
    unit: str
    from_value: float
    from_unit: str
    quantity: str


def _unit(name: str) -> Tuple[str, str]:
    """The quantity and symbol of a unit; case matters only where it changes the unit (MB, Mb)."""
    wanted = re.sub(r"\s+", "_", name.strip())
    if wanted in _UNIT_NAMES:
        return _UNIT_NAMES[wanted]
    found = {unit for alias, unit in _UNIT_NAMES.items() if alias.lower() == wanted.lower()}
    if len(found) == 1:
        return found.pop()
    if found:
        raise ToolError(f"Unit '{name}' may be {' or '.join(sorted(u for _, u in found))}")
    listed = "; ".join(f"{quantity}: {', '.join(units)}" for quantity, units in UNITS.items())
    raise ToolError(f"Unknown unit '{name}'. Units are {listed}")


def _kelvin(value: Decimal, unit: str) -> Decimal:
    if unit == "F":
        return (value - 32) * 5 / 9 + _ABSOLUTE_ZERO
    return value + _ABSOLUTE_ZERO if unit == "C" else value


def _from_kelvin(value: Decimal, unit: str) -> Decimal:
    if unit == "F":
        return (value - _ABSOLUTE_ZERO) * 9 / 5 + 32
    return value - _ABSOLUTE_ZERO if unit == "C" else value


def convert_units(value: Number, from_unit: str, to_unit: str) -> ConvertedUnit:
    """Convert a value between units of length, mass, volume, temperature or data size.

    Args:
        value: The number to convert
        from_unit: A symbol or name: km, mile, lb, gram, l, gallon, C, fahrenheit, MB, GiB, Mbit.
            gal, qt, pt, cup and fl_oz are US units; imp_gal, imp_pt and imp_fl_oz imperial.
            kB, MB, GB are powers of 1000, KiB, MiB, GiB of 1024
        to_unit: A unit of the same quantity
    """
    (quantity, source), (other, target) = _unit(from_unit), _unit(to_unit)
    if quantity != other:
        raise ToolError(f"Can't convert {quantity} ({source}) to {other} ({target})")
    (number,) = _decimals([value], "convert_units")
    with localcontext(Context(prec=60)):
        if source == target:
            result = number
        elif quantity == "temperature":
            kelvin = _kelvin(number, source)
            result = _from_kelvin(kelvin, target)
        else:
            sizes = UNITS[quantity]
            result = number * Decimal(sizes[source][0]) / Decimal(sizes[target][0])
        if quantity == "temperature" and _kelvin(number, source).quantize(Decimal("1e-20")) < 0:
            raise ToolError(f"{value} {source} is below absolute zero")
    result = Context(prec=SHOWN_DIGITS).plus(result)
    return ConvertedUnit(
        value=_float(result),
        text=_text(result),
        unit=target,
        from_value=_float(number),
        from_unit=source,
        quantity=quantity,
    )


# ---------------------------------------------------------------- text and lists


class Occurrences(BaseModel):
    text: str
    count: int


class TextStats(BaseModel):
    characters: int
    characters_without_spaces: int
    words: int
    lines: int
    paragraphs: int
    bytes: int = Field(description="In UTF-8")
    occurrences: List[Occurrences]


class Duplicate(BaseModel):
    item: Item
    count: int


class ListCounts(BaseModel):
    first: int
    first_unique: int
    second: int
    second_unique: int
    in_both: int
    only_in_first: int
    only_in_second: int
    union: int


class ComparedLists(BaseModel):
    first_unique: List[Item]
    first_duplicates: List[Duplicate]
    second_unique: List[Item]
    second_duplicates: List[Duplicate]
    in_both: List[Item]
    only_in_first: List[Item]
    only_in_second: List[Item]
    union: List[Item]
    counts: ListCounts


def text_stats(text: str, find: Optional[List[str]] = None, ignore_case: bool = False) -> TextStats:
    """Count the characters, words, lines and bytes of a text, and how often words or letters occur in it.

    Args:
        text: The text to measure
        find: Strings to count in it, for example ["r"]; also inside words, and without overlaps
        ignore_case: Whether "R" also counts as "r"
    """
    if any(not wanted for wanted in find or []):
        raise ToolError("find takes strings that are not empty")

    def comparable(value: str) -> str:
        value = normalize("NFC", value)
        return normalize("NFC", value.casefold()) if ignore_case else value

    composed = normalize("NFC", text)  # é is one character, also if written as e and an accent
    searched = comparable(text)
    return TextStats(
        characters=len(composed),
        characters_without_spaces=sum(not c.isspace() for c in composed),
        words=len(text.split()),
        lines=len(text.splitlines()),
        paragraphs=len([p for p in re.split(r"\n\s*\n", text) if p.strip()]),
        bytes=len(text.encode("utf-8", "surrogatepass")),
        occurrences=[Occurrences(text=w, count=searched.count(comparable(w))) for w in find or []],
    )


def compare_lists(
    first: List[Item],
    second: Optional[List[Item]] = None,
    sort: Literal["none", "ascending", "descending"] = "none",
    ignore_case: bool = False,
) -> ComparedLists:
    """Deduplicate and sort a list, or compare two: what is in both, in only one, and in either.

    Args:
        first: Texts or numbers; the text "1" and the number 1 are different items
        second: The list to compare it with; leave it out to sort or deduplicate one list
        sort: "none" keeps the order of first appearance. Numbers sort before texts
        ignore_case: Whether texts that differ only in case or outer spaces are the same item
            (the first one is kept)
    """
    second = second or []
    if len(first) + len(second) > MAX_ITEMS:
        raise ToolError(f"compare_lists takes at most {MAX_ITEMS} items")

    def key(item: Item) -> Item:
        return item.strip().casefold() if ignore_case and isinstance(item, str) else item

    def order(item: Item) -> Tuple[bool, float, str, str]:
        if isinstance(item, str):
            return (True, 0, item.casefold(), item)
        return (False, item, "", "")

    def arranged(
        items: Dict[Item, Item],
    ) -> List[Item]:
        values = list(items.values())
        return values if sort == "none" else sorted(values, key=order, reverse=sort != "ascending")

    def unique(
        items: List[Item],
    ) -> Dict[Item, Item]:
        kept: Dict[Item, Item] = {}
        for item in items:
            kept.setdefault(key(item), item)
        return kept

    def duplicates(items: List[Item]) -> List[Duplicate]:
        counts = Counter(key(item) for item in items)
        kept = {k: v for k, v in unique(items).items() if counts[k] > 1}
        return [Duplicate(item=item, count=counts[key(item)]) for item in arranged(kept)]

    a, b = unique(first), unique(second)
    both = {k: v for k, v in a.items() if k in b}
    only_first = {k: v for k, v in a.items() if k not in b}
    only_second = {k: v for k, v in b.items() if k not in a}
    union = {**a, **only_second}
    return ComparedLists(
        first_unique=arranged(a),
        first_duplicates=duplicates(first),
        second_unique=arranged(b),
        second_duplicates=duplicates(second),
        in_both=arranged(both),
        only_in_first=arranged(only_first),
        only_in_second=arranged(only_second),
        union=arranged(union),
        counts=ListCounts(
            first=len(first),
            first_unique=len(a),
            second=len(second),
            second_unique=len(b),
            in_both=len(both),
            only_in_first=len(only_first),
            only_in_second=len(only_second),
            union=len(union),
        ),
    )


# ---------------------------------------------------------------- server


def build_server() -> MCPServer:
    """The MCP server with these tools."""
    server = MCPServer("basic-tools", log_level="WARNING")
    for tool in (
        calculate,
        aggregate,
        current_time,
        date_calculate,
        convert_time,
        convert_units,
        text_stats,
        compare_lists,
    ):
        server.tool(annotations=ToolAnnotations(read_only_hint=True))(tool)
    return server


if __name__ == "__main__":
    build_server().run()
