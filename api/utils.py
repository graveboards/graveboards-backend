"""Shared utility functions for the API layer."""

from __future__ import annotations

import types
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Literal, Union, get_args, get_origin

if TYPE_CHECKING:
    from pydantic import BaseModel

    from app.database.models import BaseType


def pop_auth_info(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Remove authentication-related keys from kwargs.

    Extracts and removes ``"user"`` and ``"token_info"`` from the provided dictionary if
    present.

    Args:
        kwargs:
            Keyword arguments from an API handler.

    Returns:
    -------
        The extracted authentication data.
    """
    return {key: kwargs.pop(key) for key in ("user", "token_info") if key in kwargs}


def prime_query_kwargs(kwargs: dict[str, Any], many: bool = False) -> None:
    """Normalize query-related kwargs for database consumption.

    Moves supported query parameters (e.g., ``limit``, ``offset``) to their internal
    underscored equivalents (e.g., ``_limit``, ``_offset``).

    Args:
        kwargs:
            Incoming handler kwargs.
        many:
            Whether the query targets multiple results.
    """
    params = (
        {"include"}
        if not many
        else {
            "sorting",
            "filters",
            "search",
            "search_mode",
            "search_relevance",
            "include",
            "limit",
            "offset",
            "reversed",
        }
    )

    for key, _value in list(kwargs.items()):
        if key in params:
            kwargs["_" + key] = kwargs.pop(key)


def exact_int_value(conditions: Any) -> int | None:
    """Return the integer an exact ``eq`` condition pins to, if any.

    Conditions arrive as plain dictionaries from deepObject query parameters or as
    ``Conditions`` models from the search schema. Only a single exact value counts as
    pinned; ranges and sets do not.
    """
    value = (
        conditions.get("eq") if isinstance(conditions, dict) else getattr(conditions, "eq", None)
    )

    if isinstance(value, int) and not isinstance(value, bool):
        return value

    return None


def filter_public_rules(queue_data: dict[str, Any]) -> dict[str, Any]:
    """Strip non-public rules from a serialized queue's nested ``rules`` include."""
    rules = queue_data.get("rules")
    if isinstance(rules, list):
        queue_data["rules"] = [rule for rule in rules if rule.get("is_public")]
    return queue_data


def filter_nested_queue_rules(data: dict[str, Any]) -> dict[str, Any]:
    """Strip non-public rules from a serialized resource's nested queue."""
    queue = data.get("queue")
    if isinstance(queue, dict):
        filter_public_rules(queue)
    return data


def bleach_body(
    body: dict[str, Any],
    whitelisted_keys: Iterable[str] | None = None,
    blacklisted_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Filter a request body using whitelist and/or blacklist rules.

    Args:
        body:
            Incoming request payload.
        whitelisted_keys:
            Keys allowed to pass through.
        blacklisted_keys:
            Keys explicitly disallowed.

    Returns:
    -------
        Sanitized payload.

    Raises:
    ------
        ValueError:
            If a key appears in both whitelist and blacklist.
    """
    whitelist = set(whitelisted_keys) if whitelisted_keys is not None else None
    blacklist = set(blacklisted_keys or ())

    if whitelist is not None and (overlap := whitelist & blacklist):
        raise ValueError(f"Keys cannot be both whitelisted and blacklisted: {sorted(overlap)}")

    return {
        k: v
        for k, v in body.items()
        if (whitelist is None or k in whitelist) and k not in blacklist
    }


def coerce_value(value: Any, annotation: Any, param_name: str) -> Any | None:
    """Coerce a value to match a function parameter annotation.

    Supports:
        - Concrete types (e.g., int, str)
        - Optional/Union types (including PEP 604 |)
        - Literal values
        - Generic collections (e.g., list[int])
        - Any

    Args:
        value:
            Incoming parameter value.
        annotation:
            Target type annotation.
        param_name:
            Parameter name (for error messages).

    Returns:
    -------
        Coerced value.

    Raises:
    ------
        TypeError:
            If coercion fails or annotation is unsupported.
    """
    if value is None:
        return None

    if annotation is Any:
        return value

    origin = get_origin(annotation)
    args = get_args(annotation)

    # Boolean coercion
    if annotation is bool:
        if isinstance(value, str):
            val_lower = value.lower()
            if val_lower in ("true", "1", "yes", "on"):
                return True
            if val_lower in ("false", "0", "no", "off"):
                return False
        return bool(value)

    if origin is None:
        try:
            return annotation(value)
        except Exception:
            try:
                name = annotation.__name__
            except AttributeError:
                name = str(annotation)
            raise TypeError(f"Failed to coerce parameter '{param_name}' to {name}") from None

    # Handle Union types (including int | None / types.UnionType)
    if origin is Union or (hasattr(types, "UnionType") and origin is types.UnionType):
        if type(None) in args:
            non_none = next(a for a in args if a is not type(None))
            return coerce_value(value, non_none, param_name)

        last_error = None

        for candidate in args:
            try:
                return coerce_value(value, candidate, param_name)
            except Exception as e:
                last_error = e

        raise TypeError(
            f"Parameter '{param_name}' does not match any allowed type: {args}"
        ) from last_error

    if origin is Literal:
        if value not in args:
            raise TypeError(f"Parameter '{param_name}' must be one of {args}")

        return value

    if origin is list:
        if not isinstance(value, (list, tuple)):
            value = [value]
        item_type = args[0] if args else Any
        return [coerce_value(item, item_type, f"{param_name}[]") for item in value]

    raise TypeError(f"Unsupported type annotation for parameter '{param_name}': {annotation}")


def build_pydantic_include(
    obj: BaseType | BaseModel,
    include_schema: dict[str, Any],
    request_include: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a Pydantic-compatible include tree from an OpenAPI schema.

    Merges schema defaults with client-provided include overrides and formats the result
    for use with ``model_dump(include=...)``.

    Args:
        obj:
            Source object instance.
        include_schema:
            OpenAPI Include schema definition.
        request_include:
            Client-provided include structure.

    Returns:
    -------
        Nested include tree.
    """
    defaults = _extract_default_include(include_schema)
    merged = _merge_include(defaults, request_include)
    return _format_include(obj, merged)


def _extract_default_include(include_schema: dict[str, Any]) -> dict[str, Any]:
    """Extract default include configuration from an Include schema.

    Raises:
    ------
        RuntimeError:
            If unresolved shallow schemas are encountered.
    """
    if not include_schema:
        return {}

    if include_schema.get("title", "").endswith("Shallow"):
        raise RuntimeError("Shallow schemas were not properly resolved")

    result = {}

    if "properties" in include_schema:
        include_schema = include_schema["properties"]

    for name, schema in include_schema.items():
        if schema.get("type") == "boolean":
            result[name] = {"__enabled__": schema.get("default", False), "__schema__": True}
            continue

        if "oneOf" in schema:
            obj_schema = next((s for s in schema["oneOf"] if s.get("type") == "object"), None)
            bool_schema = next((s for s in schema["oneOf"] if s.get("type") == "boolean"), None)

            nested = _extract_default_include(obj_schema) if obj_schema else {}

            result[name] = {
                "__enabled__": bool_schema.get("default", False) if bool_schema else False,
                "__schema__": nested,
            }

    return result


def _merge_include(
    defaults: dict[str, Any], overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Merge client include overrides into schema defaults recursively.

    Returns:
    -------
        Merged dictionary
    """
    if overrides is None:
        return defaults

    merged = {}

    for key, default in defaults.items():
        if key not in overrides:
            merged[key] = default
            continue

        override = overrides[key]

        if override is False:
            merged[key] = {"__enabled__": False, "__schema__": default["__schema__"]}

        elif override is True:
            merged[key] = {"__enabled__": True, "__schema__": default["__schema__"]}

        elif isinstance(override, dict):
            merged[key] = {
                "__enabled__": True,
                "__schema__": _merge_include(default["__schema__"], override),
            }

    return merged


def _is_collection(obj: BaseType | BaseModel, attr: str) -> bool:
    """Determine whether a model attribute represents a collection."""
    try:
        value = getattr(obj, attr)
    except AttributeError:
        return False

    if value is None:
        return False

    return isinstance(value, Iterable) and not isinstance(value, (str, bytes, dict))


def _format_include(obj: BaseType | BaseModel, include_tree: dict[str, Any]) -> dict[str, Any]:
    """Convert internal include tree metadata into Pydantic include format.

    Handles nested objects and collections using ``"__all__"`` for lists.
    """
    result: dict[str, bool | dict[str, dict[str, Any]] | dict[str, Any]] = {}

    for field, meta in include_tree.items():
        if not meta["__enabled__"]:
            continue

        schema = meta["__schema__"]

        if schema is True:
            result[field] = True
            continue

        if not hasattr(obj, field):
            continue

        value = getattr(obj, field, None)
        if value is None:
            continue

        child_obj = value[0] if _is_collection(obj, field) and value else value

        nested = _format_include(child_obj, schema)

        if _is_collection(obj, field):
            result[field] = {"__all__": nested}
        else:
            result[field] = nested

    return result
