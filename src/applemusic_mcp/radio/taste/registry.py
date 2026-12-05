"""Scoring methods by name. See the package text (``taste/__init__.py``) for the
contract a method has to keep."""

from __future__ import annotations

import functools
import importlib
import pkgutil
import re
from typing import Callable, Optional

NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
_METHODS: dict = {}  # name -> (function, summary)
_loaded = False


class UnknownMethod(KeyError):
    pass


def register(name: str, function: Optional[Callable] = None, *, summary: str = ""):
    """Register a scoring method under ``name`` (lowercase letters, digits, ``_``;
    at most 40). Use as ``@register("name")`` on the function, or call
    ``register("name", function)``. ``summary`` defaults to the first line of the
    function's docstring. Registering a name twice is an error."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("a method name is lowercase letters, digits and _ (at most 40)")

    def add(fn: Callable) -> Callable:
        if name in _METHODS and _METHODS[name][0] is not fn:
            raise ValueError(f"method {name!r} is registered already")
        doc = summary or ((getattr(fn, "__doc__", None) or "").strip().splitlines() or [""])[0]
        _METHODS[name] = (fn, doc)
        return fn

    return add(function) if function is not None else add


def _load() -> None:
    """Import every module in ``taste/methods`` once, so a method registers itself
    by being a file there."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    from . import methods

    for found in sorted(pkgutil.iter_modules(methods.__path__), key=lambda m: m.name):
        if not found.name.startswith("_"):
            importlib.import_module(f"{methods.__name__}.{found.name}")


def names() -> list:
    _load()
    return sorted(_METHODS)


def describe() -> list:
    """``[{"name", "summary"}]`` for every registered method."""
    _load()
    return [{"name": n, "summary": _METHODS[n][1]} for n in sorted(_METHODS)]


def get(name: str, **options) -> Callable:
    """The method ``name`` as a callable ``(snapshot, candidates, rng) -> scores``,
    with ``options`` bound as keyword arguments."""
    _load()
    if name not in _METHODS:
        raise UnknownMethod(name)
    fn = _METHODS[name][0]
    return functools.partial(fn, **options) if options else fn
