"""What the settings of several methods share when they come from a configuration."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from eqasim_sa.core.methods.common import check_completeness
from eqasim_sa.core.methods.method import SettingError
from eqasim_sa.core.methods.registry import METHODS


@dataclass(frozen=True)
class MethodConfig[Experiment, Options]:
    """The settings of one method: ``experiment`` draws the plan, ``options`` is
    what ``analyze`` takes."""

    experiment: Experiment
    options: Options


@contextmanager
def yaml_path(prefix: str, **fields: str) -> Iterator[None]:
    """Put ``prefix`` before the setting that a method refuses.

    ``fields`` gives the prefix of the settings that have another one.
    """

    try:
        yield
    except SettingError as error:
        prefix = fields.get(error.field, prefix)
        raise SettingError(f"{prefix}{error.field}", error.reason) from None


def check_complete_campaign(
    method: str, subject: str, analysis: Mapping[str, object]
) -> None:
    """Refuse a threshold below 1.0; ``subject`` names the method."""

    with yaml_path(f"{subject} analysis."):
        check_completeness(METHODS[method], analysis["completeness_threshold"])


def as_tuple(value: object) -> object:
    """A YAML list as the tuple that the methods expect, anything else as it is."""

    return tuple(value) if isinstance(value, list) else value


def check_distinct_values(name: str, values: list) -> None:
    """Require two or more values of one type, all different."""

    if len(values) < 2 or len(set(values)) != len(values):
        raise ValueError(
            f"factor {name!r} values must contain at least two distinct values"
        )
    if len({type(value) for value in values}) != 1 or type(values[0]) not in (
        int,
        float,
        str,
    ):
        raise TypeError(f"factor {name!r} values must be homogeneous scalars")
