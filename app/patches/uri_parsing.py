"""Patched OpenAPI URI parser for complex query parameter handling."""

from __future__ import annotations

import contextlib
import json
import math
import re
from datetime import datetime
from typing import Any
from typing import cast as typing_cast
from urllib.parse import unquote

from connexion.uri_parsing import OpenAPIURIParser
from connexion.utils import TypeValidationError, coerce_type

from app.observability.logging import get_logger

affirmative_literals = {"true", "t", "yes", "y"}
negative_literals = {"false", "f", "no", "n"}
logger = get_logger(__name__)


class OpenAPIURIParserPatched(OpenAPIURIParser):
    """Extended OpenAPI URI parser with custom coercion logic.

    Enhancements:
        - Custom parsing for deepObject `include` parameters
        - JSON-based coercion for `sorting`
        - Improved handling of array-style query parameters
        - Preserve arrays with repeated values in deepObject parameters.

    Designed to support complex filtering, nested includes, and structured query
    parameters not natively handled by Connexion.
    """

    def _make_deep_object(
        self, k: str, v: list[str] | str
    ) -> tuple[str | Any, list[str] | str, bool] | tuple[str | Any, list[dict[Any, Any]], bool]:
        """Patched to preserve repeated values for deepObject arrays.

        Returns the root key wrapped in a list to support Connexion's parser merge
        behavior for repeated parameters.
        """
        # Some clients (e.g. JS URLSearchParams) percent-encode the deepObject
        # brackets. ASGI frameworks decode the query string once, so any surviving
        # `%5B`/`%5D` sequences indicate a double-encoded key. Decode the key until
        # stable so bracket parsing behaves the same for raw and percent-encoded
        # forms alike.
        while True:
            decoded = unquote(k)
            if decoded == k:
                break
            k = decoded

        if not isinstance(v, list):
            v = [v]

        root_key = None
        if k in self.param_schemas:
            root_key = k
            is_deep = False
        else:
            for key in self.param_schemas:
                if k.startswith(key) and "[" in k:
                    root_key = key
            if not root_key:
                root_key = k.split("[", 1)[0]
            is_deep = self._is_deep_object_style_param(root_key)

        if not is_deep:
            return root_key, v if len(v) > 1 else v[0], False

        key_path = re.findall(r"\[([^\[\]]*)]", k)
        root: dict[str, Any] = {}
        prev = node = root
        for key_part in key_path:
            node[key_part] = {}
            prev = node
            node = node[key_part]

        schema = self.param_schemas.get(root_key, {})
        for kp in key_path[:-1]:
            while "oneOf" in schema:
                # Pick first object branch
                schema = next(
                    (b for b in schema["oneOf"] if b.get("type") == "object"), schema["oneOf"][0]
                )

            schema = schema.get("properties", {}).get(kp, {})

        last_key = key_path[-1]

        while "oneOf" in schema:
            schema = next(
                (b for b in schema["oneOf"] if b.get("type") == "object"), schema["oneOf"][0]
            )

        last_schema = schema.get("properties", {}).get(last_key, {})

        if not last_schema:
            logger.warning("no schema found for deepObject leaf %s.%s", root_key, last_key)

        # Preserve list only if leaf type is array
        if last_schema.get("type") == "array":
            if k.startswith("filters") and len(v) == 1 and isinstance(v[0], str):
                # Support non-exploded forms
                v = v[0].split(",")

            prev[last_key] = v
        else:
            prev[last_key] = v[0] if len(v) == 1 else v

        return root_key, [root], True

    def resolve_params(self, params: dict[str, Any], _in: str) -> dict[str, Any]:
        """Resolve and coerce incoming request parameters.

        Applies schema-based coercion for standard parameters (copied from connexion),
        and special handling for custom parameters.

        Args:
            params:
                Raw parameter dictionary from the request.
            _in:
                Parameter location ("query", "path", etc.).

        Returns:
        -------
            Dictionary of resolved and coerced parameters.
        """
        resolved_param = {}
        for k, values in params.items():
            param_defn = self.param_defns.get(k)
            param_schema = self.param_schemas.get(k)

            if not (param_defn or param_schema):
                resolved_param[k] = values
                continue

            if _in == "path" and param_schema and param_schema.get("type") == "array":
                values = [values]

            if param_schema and param_schema["type"] == "array":
                if k == "sorting":
                    resolved_param[k] = values
                else:
                    values = self._resolve_param_duplicates(values, param_defn, _in)
                    resolved_param[k] = self._split(values, param_defn, _in)
            else:
                resolved_param[k] = values

            if k == "include":
                with contextlib.suppress(TypeValidationError):
                    resolved_param[k] = self.coerce_include(
                        param_defn, resolved_param[k], "parameter", k
                    )
            elif k == "sorting":
                with contextlib.suppress(TypeValidationError):
                    resolved_param[k] = self.coerce_sorting(
                        param_defn, resolved_param[k], "parameter", k
                    )
            elif k == "filters":
                with contextlib.suppress(TypeValidationError):
                    resolved_param[k] = self.coerce_filters(
                        param_defn, resolved_param[k], "parameter", k
                    )
            else:
                with contextlib.suppress(TypeValidationError):
                    resolved_param[k] = coerce_type(param_defn, resolved_param[k], "parameter", k)

        return resolved_param

    @staticmethod
    def coerce_include(
        param: dict[str, Any], value: Any, _parameter_type: str, _parameter_name: str | None = None
    ) -> bool | str | dict[str, Any] | list[Any]:
        """Recursively coerce deep-object include parameters.

        Supports:
            - Boolean string casting (``"true"``/``"false"``)
            - oneOf schema branch resolution
            - Recursive object and array casting

        Args:
            param:
                Parameter definition or schema.
            value:
                Raw include value.
            parameter_type:
                Location context (unused but required).
            parameter_name:
                Parameter name (optional).

        Returns:
        -------
            Coerced include structure matching schema shape.
        """
        param_schema = param.get("schema", param)

        def resolve_oneof(schema: dict[str, Any], data: Any) -> dict[str, Any]:
            if not isinstance(schema, dict):
                return schema

            if "oneOf" not in schema:
                return schema

            for branch in schema["oneOf"]:
                branch_type = branch.get("type")

                if branch_type == "object" and isinstance(data, dict):
                    return typing_cast("dict[str, Any]", branch)

                if branch_type == "array" and isinstance(data, list):
                    return typing_cast("dict[str, Any]", branch)

                if branch_type == "boolean" and (
                    isinstance(data, bool)
                    or (
                        isinstance(data, str)
                        and data.lower() in affirmative_literals | negative_literals
                    )
                ):
                    return typing_cast("dict[str, Any]", branch)

            return typing_cast("dict[str, Any]", schema["oneOf"][0])

        def cast(data: Any, schema: Any) -> bool | str | dict[str, Any] | list[Any]:
            if isinstance(data, str):
                lower = data.lower()

                if lower in affirmative_literals:
                    return True
                if lower in negative_literals:
                    return False

            if isinstance(data, dict):
                if isinstance(schema, dict):
                    schema = resolve_oneof(schema, data)
                    properties = schema.get("properties")
                    additional = schema.get("additionalProperties")

                    new_dict = {}

                    for k, v in data.items():
                        if properties and k in properties:
                            new_dict[k] = cast(v, properties[k])
                        elif isinstance(additional, dict):
                            new_dict[k] = cast(v, additional)
                        else:
                            new_dict[k] = cast(v, {})

                    return typing_cast("bool | str", typing_cast("object", new_dict))

                return {k: cast(v, {}) for k, v in data.items()}

            if isinstance(data, list):
                items_schema = schema.get("items", {}) if isinstance(schema, dict) else {}

                return [cast(v, items_schema) for v in data]

            return typing_cast("bool | str | dict[str, Any] | list[Any]", data)

        if isinstance(value, list) and len(value) == 1:
            return cast(value[0], param_schema)

        return cast(value, param_schema)

    @staticmethod
    def coerce_sorting(
        _param: dict[str, Any],
        value: list[str],
        _parameter_type: str,
        _parameter_name: str | None = None,
    ) -> list[dict[str, str]]:
        """Coerce sorting parameters from JSON-encoded strings.

        Each sorting item is parsed from JSON into a structured dict.

        Args:
            param:
                Parameter definition.
            value:
                List of JSON-encoded sorting items.
            parameter_type:
                Location context (unused but required).
            parameter_name:
                Parameter name (optional).

        Returns:
        -------
            List of parsed sorting dictionaries.

        Raises:
        ------
            json.JSONDecodeError:
                If any sorting item is invalid JSON.
        """
        if not value:
            return []

        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                value = parsed if isinstance(parsed, list) else [parsed]
            except json.JSONDecodeError:
                value = [value]

        coerced = []

        for item in value:
            if item is None:
                continue

            try:
                if isinstance(item, str):
                    coerced.append(json.loads(item))
                else:
                    coerced.append(item)
            except json.JSONDecodeError:
                raise

        return coerced

    @staticmethod
    def coerce_filters(
        param: dict[str, Any],
        value: Any,
        _parameter_type: str,
        _parameter_name: str | None = None,
    ) -> Any:
        """Coerce filter leaves using their declared OpenAPI types.

        Text that resembles a number, boolean, or date remains text unless the
        resolved schema explicitly names another type. Date-time leaves become
        timezone-aware datetime objects for the SQL driver; invalid or naive
        input stays unchanged so the parameter validator can report its field
        path.

        Args:
            param:
                Parameter definition or schema.
            value:
                Raw filters value.
            parameter_type:
                Location context (unused but required).
            parameter_name:
                Parameter name (optional).

        Returns:
        -------
            Coerced filters structure matching schema shape.
        """

        def cast(data: Any, schema: dict[str, Any]) -> Any:
            """Coerce one value against its resolved schema.

            Chooses a ``oneOf`` branch by runtime shape, then recurses through
            objects and arrays. Scalar strings are cast only when the schema
            explicitly names a type; unsupported or invalid values are returned
            unchanged for validation.
            """
            if "oneOf" in schema:
                shape = (
                    "object"
                    if isinstance(data, dict)
                    else "array"
                    if isinstance(data, list)
                    else None
                )
                schema = next(
                    (
                        branch
                        for branch in schema["oneOf"]
                        if branch.get("type") == shape
                        or (shape is None and branch.get("type") not in {"object", "array", "null"})
                    ),
                    {},
                )

            if isinstance(data, dict):
                properties = schema.get("properties", {})
                return {key: cast(item, properties.get(key, {})) for key, item in data.items()}
            if isinstance(data, list):
                return [cast(item, schema.get("items", {})) for item in data]
            if not isinstance(data, str):
                return data

            try:
                match schema.get("type"):
                    case "boolean":
                        if data.lower() in {"true", "false"}:
                            return data.lower() == "true"
                    case "integer":
                        return int(data)
                    case "number":
                        parsed_number = float(data)
                        return parsed_number if math.isfinite(parsed_number) else data
                    case "string":
                        if schema.get("format") == "date-time":
                            parsed_datetime = datetime.fromisoformat(data.replace("Z", "+00:00"))
                            return parsed_datetime if parsed_datetime.tzinfo is not None else data
            except ValueError:
                pass
            return data

        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        return cast(value, param.get("schema", param))
