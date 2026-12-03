"""Input parsing without branch-name or OS-version assumptions."""

from __future__ import annotations

import copy
import re


class ConfigError(ValueError):
    pass


def input_settings(config, spec):
    """Keep connection settings and the input fields declared by this pack."""
    from .rules.spec import get_value, set_value

    result = {key: copy.deepcopy(config[key]) for key in ("rules_file", "perforce", "paths") if key in config}
    for key in spec["inputs"]:
        value = get_value(config, key, ...)
        if value is not ...:
            set_value(result, key, copy.deepcopy(value))
    return result


def validate(config: dict, spec=None) -> dict:
    from .rules.spec import load_spec, get_value, set_value, input_order
    from .rules.expressions import Values, present, Unresolved

    spec = spec if spec is not None else load_spec(config=config)
    config = input_settings(config, spec)
    for name, field in spec["inputs"].items():
        if get_value(config, name, ...) is ... and "default" in field:
            set_value(config, name, field["default"])
    for name, field in spec["inputs"].items():
        if (
            field["type"] == "boolean"
            and get_value(config, name) is not None
            and not isinstance(get_value(config, name), bool)
        ):
            raise ConfigError(f"{name} must be true or false")
        if field["type"] == "boolean" and get_value(config, name, ...) is None:
            raise ConfigError(f"{name} must be true or false")
    values = Values(spec, config)
    for name in input_order(spec):
        field = spec["inputs"][name]
        value = get_value(config, name)
        if not present(value) and "derive" in field:
            try:
                value = values.eval(field["derive"])
            except Unresolved:
                value = None
            if present(value):
                set_value(config, name, value)
    for name, field in spec["inputs"].items():
        value = get_value(config, name)
        required = field.get("required", False)
        if "required_when" in field:
            required = values.condition(field["required_when"])
        if required and not present(value):
            raise ConfigError(f"Missing {name}")
        if value is None and not required and field["type"] != "boolean":
            continue
        kind = field["type"]
        if kind == "boolean" and not isinstance(value, bool):
            raise ConfigError(f"{name} must be true or false")
        if kind in ("string", "path", "depot", "choice") and not isinstance(value, str):
            raise ConfigError(f"{name} must be a string or file path")
        if kind == "list" and (
            not isinstance(value, list) or any(not isinstance(v, str) for v in value)
        ):
            raise ConfigError(f"{name} must be a list of strings")
        if kind == "choice" and value and value not in field.get("choices", []):
            raise ConfigError(f"Invalid {name}")
        if field.get("pattern") and value:
            entries = value if kind == "list" else [value]
            if any(not re.fullmatch(field["pattern"], item) for item in entries):
                raise ConfigError(f"Invalid {name}")
        if kind == "depot" and value:
            from .perforce import validate_depot_path

            value = value.rstrip("/")
            try:
                validate_depot_path(value)
            except ValueError as exc:
                raise ConfigError(f"Invalid {name}: {exc}") from exc
            set_value(config, name, value)
    for field in ("port", "user", "client"):
        if not config.get("perforce", {}).get(field):
            raise ConfigError(f"Missing perforce.{field}")
    config.setdefault("paths", {})
    if not isinstance(config["paths"], dict):
        raise ConfigError("paths must be an object")
    for key in config["paths"]:
        if key not in spec["files"]:
            raise ConfigError("Unknown file ID in paths: " + key)
    return config
