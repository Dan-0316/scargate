"""Compile the checkout JSON Schema subset into browser and service types."""

import hashlib
import json
import keyword
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TYPES = {"integer": int, "string": str}


def render(source: bytes) -> dict[str, bytes]:
    schema = json.loads(source)
    if schema["type"] != "object" or schema["additionalProperties"] is not False:
        raise ValueError("Order must be an object with a closed set of properties")
    fields = schema["properties"]
    required = schema["required"]
    header = "Source SHA256: " + hashlib.sha256(source).hexdigest()
    declarations = []
    optional = [key for key in fields if key not in required]
    for name in required + optional:
        if not name.isidentifier() or keyword.iskeyword(name) or name.startswith("_"):
            raise ValueError(f"Unsupported property name: {name}")
        spec = fields[name]
        kind = TYPES[spec["type"]]
        field = f"    {name}: {kind.__name__}"
        if name not in required:
            if type(spec.get("default")) is not kind:
                raise ValueError(f"Expected {kind.__name__} default for {name}")
            field += f" = {spec['default']!r}"
        declarations.append(field)

    attributes = "\n".join(declarations)
    python = f"""# {header}
from dataclasses import dataclass


@dataclass(frozen=True)
class Order:
{attributes}

    def __post_init__(self):
        for name, rule in {fields!r}.items():
            value = getattr(self, name)
            expected = int if rule["type"] == "integer" else str
            if type(value) is not expected:
                raise ValueError(f"Invalid {{name}} type")
            if "minimum" in rule and value < rule["minimum"]:
                raise ValueError(f"{{name}} below minimum")
"""
    javascript = f"""// {header}
const properties = {json.dumps(fields, indent=2)};
export const orderFields = Object.keys(properties);
const required = {json.dumps(required)};

export function validateOrder(order) {{
  if (!order || typeof order !== "object" || Array.isArray(order)) return false;
  if (Object.keys(order).some(key => !orderFields.includes(key))) return false;
  return orderFields.every(name => {{
    if (!Object.hasOwn(order, name)) return !required.includes(name);
    const value = order[name], spec = properties[name];
    if (spec.type === "string") return typeof value === "string";
    return Number.isInteger(value) && (spec.minimum === undefined || value >= spec.minimum);
  }});
}}
"""
    return {
        "generated/api_types.py": python.encode(),
        "frontend/order_schema.js": javascript.encode(),
    }


def generate(root: Path) -> None:
    files = render((root / "schema/orders.json").read_bytes())
    for path, content in files.items():
        (root / path).write_bytes(content)


if __name__ == "__main__":
    generate(ROOT)
    print("Updated Python and JavaScript order contracts")
