"""Project-local GF180 SRAM power-port adaptation for the synthesis view.

The SRAM Liberty cell exposes seven logical ports. VDD/VSS are pg_pin
groups, wired physically by the platform's global power connections.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
import tempfile


_SRAM = re.compile(r"gf180mcu_fd_ip_sram__sram(?:64|128|256|512)x8m8wm1")
_SIGNALS = {"A", "D", "Q", "CLK", "CEN", "GWEN", "WEN"}
_RAILS = {"VDD": ("VDD", "VPWR"), "VSS": ("VSS", "VGND")}
_IDENT = r"[a-zA-Z_][\w$]*"
_SKIP = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', re.S)
_DIRECTIVE = re.compile(r"(?m)^[ \t]*\x60(ifdef|ifndef|elsif|else|endif)\b([^\n]*)")


def _blank(text):
    return re.sub(r"[^\r\n]", " ", text)


def _require(condition, reason):
    if not condition:
        raise ValueError("GF180 SRAM power ports: " + reason)


def _views(master, entry):
    lib = _SKIP.sub("", Path(entry["lib"]).read_text())
    lef = Path(entry["lef"]).read_text()
    _require(re.findall(r"\bcell\s*\(\s*(\w+)\s*\)", lib) == [master]
             and re.findall(r"(?m)^\s*MACRO\s+(\w+)\s*$", lef) == [master], "wrong master")
    signals = set(re.findall(r"\b(?:pin|bus)\s*\(\s*(\w+)\s*\)", lib))
    _require(signals == _SIGNALS, "unsupported logic view")
    for port, kind in (("VDD", "power"), ("VSS", "ground")):
        _require(re.search(r"\bpg_pin\s*\(\s*" + port + r"\s*\)\s*\{[^}]*\bpg_type\s*:\s*primary_"
                           + kind + r"\s*;", lib), "missing Liberty " + port)
        pin = re.search(r"(?ms)^\s*PIN\s+" + port + r"\s*$([\s\S]*?)^\s*END\s+" + port + r"\s*$", lef)
        _require(pin and re.search(r"\bUSE\s+" + kind.upper() + r"\s*;", pin[1]), "missing LEF " + port)


def _branch(text, position):
    path = []
    for m in _DIRECTIVE.finditer(text, 0, position):
        op, arg = m[1], m[2].strip()
        if op in ("ifdef", "ifndef"):
            path.append((op, arg))
        elif path:
            if op == "endif":
                path.pop()
            else:
                path[-1] += (op, arg)
    return path


def _power(text, pos, port, value, *, at_top):
    bit = "1" if port == "VDD" else "0"
    literal = r"(?:1'[bBdDhH]|')?" + bit
    if re.fullmatch(literal, value):
        return value
    _require(re.fullmatch(_IDENT, value), "non-static " + port)
    _require(value not in _RAILS["VSS" if port == "VDD" else "VDD"], "swapped power and ground")
    net = re.escape(value)
    start = r"(?m)(?:^|(?<=[;,(]))[ \t]*"
    forms = [r"wire\s+" + net + r"\s*=\s*" + literal + r"\s*;", r"supply" + bit + r"\s+" + net + r"\s*;"]
    # A child port named VDD could be driven by a switch or reversed in
    # the parent. Only accept constants there, regardless of the name.
    if at_top and value in _RAILS[port]:
        forms.append(r"(?:(?:input|inout)\s+(?:wire\s+)?|wire\s+)" + net + r"(?=\s*[,;)]|\s*\x60endif)")
    declarations = list(re.finditer(start + "(?:" + "|".join(forms) + ")", text))
    _require(len(declarations) == 1, "unproved " + port + " rail " + value)
    decl = declarations[0]
    scope = _branch(text, decl.start())
    _require(_branch(text, pos)[:len(scope)] == scope, "conditional supply " + value)
    # Conservatively reject additional uses, including drivers in another branch.
    rest = text[:decl.start()] + _blank(decl[0]) + text[decl.end():]
    # A different cell's named port is not the argument net in parentheses.
    rest = re.sub(r"\." + net + r"\s*\(", "(", rest)
    _require(not re.search(r"(?<![\w$])" + net + r"(?![\w$])", rest), "additional use of " + value)
    return decl[0].strip()


def _close(text, start):
    depth = 1
    for m in re.compile(r"[()]").finditer(text, start):
        depth += 1 if m[0] == "(" else -1
        if depth == 0:
            return m.start()
    raise ValueError("GF180 SRAM power ports: unterminated instance")


def _edits(text, macros, top):
    for unit in re.finditer(r"\bmodule\b.*?\bendmodule\b", text, re.S):
        body = unit[0]
        module = re.match(r'\bmodule\s+(' + _IDENT + r')(?=\s|[;#(])', body)
        at_top = module is not None and module[1] == top
        residual = body
        pending = []
        for hit in re.finditer(r"(?<![\w$\\])(" + _SRAM.pattern + r")\s+(" + _IDENT + r")\s*\(", body):
            name, inst = hit.groups()
            if name not in macros:
                continue
            begin = hit.end()
            end = _close(body, begin)
            args = body[begin:end]
            if not re.search(r"\.\s*(VDD|VSS)\b", args):
                continue
            _views(name, macros[name])
            directives = list(_DIRECTIVE.finditer(args))
            if directives:
                _require([(m[1], m[2].strip()) for m in directives] ==
                         [("ifdef", "USE_POWER_PINS"), ("endif", "")], "mixed port conditions")
            flat = _DIRECTIVE.sub(lambda m: _blank(m[0]), args)
            keys, connections, spans = [], {}, []
            offset = 0
            while flat[offset:].strip():
                pin = re.match(r"\s*" + (r",\s*" if keys else "") + r"\.(\w+)\s*\(", flat[offset:])
                _require(pin, "unsupported port list")
                key = pin[1]
                left = offset + pin.end()
                right = _close(flat, left)
                if key in _RAILS:
                    connections[key] = (begin + left, flat[left:right].strip())
                keys.append(key)
                spans.append((left - len(pin[0].lstrip()), right + 1))
                offset = right + 1
            _require(len(keys) == 9 and set(keys) == _SIGNALS | _RAILS.keys(), "unexpected pins")
            if set(keys[:2]) == _RAILS.keys() and not directives:
                lo, hi = spans[0][0], spans[2][0] + 1
            else:
                _require(set(keys[-2:]) == _RAILS.keys(), "non-contiguous power pins")
                lo, hi = spans[-2][0], spans[-1][1]
                if directives:
                    _require(spans[-3][1] <= directives[0].start() < lo and hi <= directives[1].start(),
                             "logical signals in conditional")
            lo, hi = begin + lo, begin + hi
            residual = residual[:lo] + _blank(body[lo:hi]) + residual[hi:]
            pending.append((lo, hi, name, inst, connections))
        for lo, hi, name, inst, connections in pending:
            rails = {key: _power(residual, pos, key, value, at_top=at_top)
                     for key, (pos, value) in connections.items()}
            yield unit.start() + lo, unit.start() + hi, dict(master=name, instance=inst, rails=rails)


def normalize(rtl: Path, sources: list[Path], macros: dict, *, top: str | None = None) -> list[dict]:
    """Validate all proposed edits before replacing any staged source."""
    if not any(_SRAM.fullmatch(name) for name in macros):
        return []
    _require(rtl.name == "rtl" and not rtl.is_symlink(), "expected private rtl directory")
    root = rtl.resolve(strict=True)
    pending = []
    for source in dict.fromkeys(sources):
        path = source.resolve(strict=True)
        _require(path.is_relative_to(root) and not source.is_symlink() and path.is_file()
                 and path.stat().st_nlink == 1, "not a private RTL file")
        original = path.read_bytes()
        text = original.decode("latin1")
        masked = _SKIP.sub(lambda m: _blank(m[0]), text)
        edits = list(_edits(masked, macros, top))
        if not edits:
            continue
        for lo, hi, _ in edits:
            text = text[:lo] + _blank(text[lo:hi]) + text[hi:]
        updated = text.encode("latin1")
        record = dict(recipe="gf180_sram_power_ports", file=str(path.relative_to(root)),
                      detail=f"GF180 SRAM 的 {len(edits)} 处实例声明仅保留逻辑端口，VDD/VSS 由物理供电网连接",
                      before=sha256(original).hexdigest(), after=sha256(updated).hexdigest(),
                      edits=[entry for _, _, entry in edits])
        pending.append((path, updated, record))
    for path, data, _ in pending:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(data)
        Path(f.name).replace(path)
    return [entry for _, _, entry in pending]
