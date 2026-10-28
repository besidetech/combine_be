"""Non-executing reader/writer for the supplied MATLAB-generated GAMS data.

Internal parameter keys follow the *declared* domain order. In the original
deterministic file D(t,g)/R(t,g) have transposed table headings; the headings,
not their physical positions, determine the keys (as GAMS does).
"""
from __future__ import annotations

import itertools
import math
import re
from dataclasses import asdict, dataclass, field


class InputError(ValueError):
    pass


@dataclass
class Dataset:
    sets: dict[str, list[str]] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    dimensions: dict[str, list[str]] = field(default_factory=dict)
    parameters: dict[str, dict[str, float]] = field(default_factory=dict)
    scalars: dict[str, float] = field(default_factory=dict)

    def domain(self, name: str) -> list[str]:
        key = name.lower()
        key = self.aliases.get(key, key)
        if key not in self.sets:
            raise InputError(f"Insieme mancante: {name}")
        return self.sets[key]

    def has_domain(self, name: str) -> bool:
        return self.aliases.get(name.lower(), name.lower()) in self.sets

    def p(self, name: str, *indices: str, default=None) -> float:
        try:
            return self.parameters[name.lower()][".".join(indices)]
        except KeyError as exc:
            if default is not None:
                return default
            raise InputError(f"Parametro mancante: {name}({','.join(indices)})") from exc

    def put(self, name: str, dims: list[str], values: dict) -> None:
        name = name.lower()
        self.dimensions[name] = [d.lower() for d in dims]
        self.parameters[name] = {str(k): float(v) for k, v in values.items()}

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict) -> Dataset:
        if set(value) - {"sets", "aliases", "dimensions", "parameters", "scalars"}:
            raise InputError("Struttura dataset non riconosciuta")
        result = cls(**value)
        for name in ["sets","aliases","dimensions","parameters","scalars"]:
            if not isinstance(getattr(result,name),dict):
                raise InputError(f"Atteso oggetto: {name}")
        if any(not isinstance(k,str) or not isinstance(v,list) or any(not isinstance(x,str) for x in v)
               for mapping in [result.sets,result.dimensions] for k,v in mapping.items()):
            raise InputError("Insiemi o dimensioni non validi")
        if any(not isinstance(k,str) or not isinstance(v,str) for k,v in result.aliases.items()):
            raise InputError("Alias non validi")
        if any(not isinstance(k,str) or not isinstance(v,dict) or any(not isinstance(x,str) for x in v) for k,v in result.parameters.items()):
            raise InputError("Parametri non validi")
        result.validate()
        return result

    def validate(self) -> None:
        identifiers = [*self.sets,*self.aliases,*self.dimensions,*self.scalars]
        if any(not isinstance(name,str) or not re.fullmatch(r"[a-z][a-z0-9_]*",name) for name in identifiers):
            raise InputError("Nome insieme, alias, parametro o scalare non valido")
        for name, labels in self.sets.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or len(labels) != len(set(labels)):
                raise InputError(f"Insieme non valido: {name}")
            if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v) for v in labels):
                raise InputError(f"Etichetta non valida: {name}")
        for alias in self.aliases:
            self.domain(alias)
        if set(self.dimensions) != set(self.parameters):
            raise InputError("Dimensioni e parametri non corrispondono")
        for name, dims in self.dimensions.items():
            if not dims:
                raise InputError(f"Dimensioni mancanti: {name}")
            domains = [set(self.domain(d)) for d in dims]
            for key, value in self.parameters[name].items():
                indices = key.split(".")
                if len(indices) != len(dims) or any(i not in d for i, d in zip(indices, domains)):
                    raise InputError(f"Indice non valido: {name}({key})")
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise InputError(f"Valore non finito: {name}({key})")
        if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in self.scalars.values()):
            raise InputError("Scalare non finito")


def _labels(body: str) -> list[str]:
    result = []
    for token in re.split(r"[\s,]+", body.strip()):
        if not token:
            continue
        if "*" in token:
            match = re.fullmatch(r"([a-zA-Z_]+)(\d+)\*([a-zA-Z_]+)(\d+)", token)
            if not match or match[1] != match[3]:
                raise InputError(f"Intervallo non supportato: {token}")
            first, last = int(match[2]), int(match[4])
            if last - first > 10000 or last < first:
                raise InputError("Intervallo non valido o troppo grande")
            result.extend(f"{match[1]}{i}" for i in range(first, last + 1))
        else:
            result.append(token)
    return result


def parse_inc(text: str) -> Dataset:
    data = Dataset()
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("*"))
    for statement in text.split(";"):
        statement = statement.strip()
        if not statement:
            continue
        if match := re.fullmatch(r"set\s+(\w+)\s*/(.*)/", statement, re.I | re.S):
            data.sets[match[1].lower()] = _labels(match[2])
        elif match := re.fullmatch(r"alias\s*\(([^)]+)\)", statement, re.I):
            names = [n.strip().lower() for n in match[1].split(",")]
            for name in names[1:]:
                data.aliases[name] = names[0]
        elif re.match(r"scalar\b", statement, re.I):
            for name in statement.split()[1:]:
                if not re.fullmatch(r"\w+", name):
                    raise InputError("Dichiarazione scalare non supportata")
                data.scalars[name.lower()] = 0.0
        elif match := re.fullmatch(r"(\w+)\s*=\s*([-+\deE.]+)", statement):
            data.scalars[match[1].lower()] = float(match[2])
        elif match := re.fullmatch(r"parameter\s+(\w+)\(([^)]+)\)\s*/(.*)/", statement, re.I | re.S):
            tokens = match[3].split()
            if len(tokens) % 2:
                raise InputError(f"Parametro incompleto: {match[1]}")
            keys = tokens[::2]
            if len(keys) != len(set(keys)):
                raise InputError(f"Indice duplicato: {match[1]}")
            data.put(match[1], match[2].split(","), dict(zip(keys, map(float, tokens[1::2]))))
        elif match := re.fullmatch(r"table\s+(\w+)\(([^)]+)\)\s*\n(.*)", statement, re.I | re.S):
            dims = [d.strip().lower() for d in match[2].split(",")]
            lines = [line.split() for line in match[3].splitlines() if line.strip()]
            if len(lines) < 2:
                raise InputError(f"Tabella vuota: {match[1]}")
            columns, rows = lines[0], lines[1:]
            values = {}
            for row in rows:
                if len(row) != len(columns) + 1:
                    raise InputError(f"Larghezza tabella non valida: {match[1]}")
                for column, value in zip(columns, row[1:]):
                    labels = row[0].split(".") + column.split(".")
                    if len(labels) != len(dims):
                        raise InputError(f"Dimensioni tabella non valide: {match[1]}")
                    # Labels in these files have disjoint domains (t/g/s/k/i).
                    # The normal table layout defines the order even when sets
                    # share labels. Fall back to domains for legacy transposes.
                    if all(label in data.domain(dim) for label,dim in zip(labels,dims)):
                        key = labels
                    else:
                        key = []
                        for dim in dims:
                            candidates = [v for v in labels if v in data.domain(dim)]
                            if len(candidates) != 1:
                                raise InputError(f"Dominio ambiguo: {match[1]}, {dim}")
                            key.append(candidates[0])
                    key = ".".join(key)
                    if key in values:
                        raise InputError(f"Indice duplicato: {match[1]}({key})")
                    values[key] = float(value)
            data.put(match[1], dims, values)
        else:
            raise InputError(f"Istruzione .inc non supportata: {statement[:90]}")
    data.validate()
    return data


def export_inc(data: Dataset) -> str:
    data.validate()
    lines = []
    for name, labels in data.sets.items():
        lines.append(f"set {name} /{','.join(labels)}/;")
    for alias, name in data.aliases.items():
        lines.append(f"ALIAS ({name},{alias});")
    for name, value in data.scalars.items():
        lines.extend([f"Scalar {name};", f"{name} = {value:.16g};"])
    for name, dims in data.dimensions.items():
        values = data.parameters[name]
        if len(dims) == 1 or not values or any(not data.domain(d) for d in dims):
            lines.append(f"Parameter {name}({','.join(dims)}) /")
            lines.extend(f"{k} {v:.16g}" for k, v in values.items())
            lines.append("/;")
        else:
            columns = data.domain(dims[-1])
            lines.append(f"Table {name}({','.join(dims)})")
            lines.append("    " + " ".join(columns))
            for row in itertools.product(*(data.domain(d) for d in dims[:-1])):
                lines.append(".".join(row) + " " + " ".join(f"{data.p(name, *row, c, default=0):.16g}" for c in columns))
            lines[-1] += ";"
    return "\n".join(lines) + "\n"


def compare(left: Dataset, right: Dataset, atol: float = 1e-7, rtol: float = 1e-6) -> dict:
    differences = []
    if left.sets != right.sets:
        differences.append("sets")
    if left.aliases != right.aliases:
        differences.append("aliases")
    if left.dimensions != right.dimensions:
        differences.append("dimensions")
    for name in sorted(set(left.parameters) | set(right.parameters)):
        a, b = left.parameters.get(name, {}), right.parameters.get(name, {})
        for key in sorted(set(a) | set(b)):
            if key not in a or key not in b or not math.isclose(a[key], b[key], abs_tol=atol, rel_tol=rtol):
                differences.append(f"{name}({key})")
    for name in set(left.scalars) | set(right.scalars):
        if name not in left.scalars or name not in right.scalars or not math.isclose(left.scalars[name], right.scalars[name], abs_tol=atol, rel_tol=rtol):
            differences.append(f"scalar:{name}")
    return {"equal": not differences, "differences": differences, "atol": atol, "rtol": rtol}
