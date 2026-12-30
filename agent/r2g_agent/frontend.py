"""Frontend repairs: the RTL-side fixes that got designs through synthesis.

The original header and memory recipes were validated on the nangate45
repair arm (2026-10-21/22). Project creation handles these source repairs:

  header_not_source   a .v/.sv that another file `include`s is a header; compiling
                      it on its own put its loose statements outside any module
                      ("syntax error, unexpected TOK_INITIAL"). It stays on the
                      include path and leaves the source list.
  readmem_absolute    yosys runs in the ORFS flow directory, so a relative
                      $readmem path -- written as a literal or as a parameter's
                      default -- names nothing there. The data file is copied
                      into the project and the literal rewritten to its absolute
                      path. A data file that is not in the upload is reported,
                      never invented.

  sv_package_order    In discovered source lists, move self-contained
                      SystemVerilog packages before their first users.

The supported synthesis hook runs after a matching failure, then synthesis is
re-run once. It is a yosys script sourced from
SYNTH_CANONICALIZE_TCL (signoff-loop/scripts/flow/orfs_hooks/):

  strip_vendor_attr   Intel's altera_attribute carries an SDC statement that
                      OpenSTA's Verilog reader rejects (STA-0171); it means
                      nothing to an ASIC flow.

  sv_frontend        on a source-parser failure, a separate oss-cad-suite
                     Yosys/slang translates SystemVerilog to Verilog. The
                     pinned ORFS synthesizer and physical flow still run.
                     A failed translation never replaces the source list.

The former aldff_to_dffsr recipe is quarantined: original-RTL simulation
counterexamples on C01169 and C03509 invalidate its blanket equivalence claim.
Physical DRC/LVS clearance alone does not establish behavioral equivalence.

Every applied change is recorded in metadata.json `frontend_fixes` and shown
to the user. Source path/header repairs preserve the original contents; any
compiler transformation still needs behavioral review for its actual design.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

from .paths import signoff_scripts

DATA_SUFFIXES = (".hex", ".mem", ".bin", ".txt", ".dat", ".coe", ".mif", ".init", ".rom", ".data")

_INCLUDE_RE = re.compile(r'^\s*`include\s+"([^"]+)"', re.M)
_READMEM_RE = re.compile(r'\$readmem[hb]\s*\(\s*("([^"]*)"|[A-Za-z_][\w$]*)')
_PARAM_RE = r'\b(?:parameter|localparam)\b[^;=]*?\b%s\s*=\s*"([^"]*)"'


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), text, flags=re.S)
    return re.sub(r"//[^\n]*", lambda m: ' ' * len(m[0]), text)


_UNIT_RE = re.compile(r"^\s*(?:module|macromodule|package|interface|primitive|program|class|config)\b", re.M)
_LOOSE_RE = re.compile(r"^\s*(?:always(?:_ff|_comb|_latch)?|initial|assign|reg|wire|input|output|inout)\b", re.M)


def loose_snippets(sources: list[Path]) -> set[Path]:
    """Sources with no design unit but with statements only valid inside a module:
    a paste-in fragment, never compilable alone. A file of only `define/`timescale
    lines is NOT one -- other files may rely on its macros."""
    hit = set()
    for f in sources:
        t = _strip_comments(f.read_text(errors="replace"))
        if not _UNIT_RE.search(t) and _LOOSE_RE.search(t):
            hit.add(f)
    return hit


def included_headers(sources: list[Path]) -> set[Path]:
    """Sources that another source `include`s (matched by path suffix)."""
    names = set()
    for f in sources:
        names.update(_INCLUDE_RE.findall(_strip_comments(f.read_text(errors="replace"))))
    hit = set()
    for f in sources:
        for n in names:
            parts = Path(n).parts
            if f.parts[-len(parts):] == parts:
                hit.add(f)
    return hit


def _resolve_data(ref: str, consumer: Path, root: Path) -> tuple[Path | None, str]:
    """The upload's file a $readmem reference names: the consumer's directory and
    its ancestors up to the upload root first (how the author ran it), then a
    unique basename anywhere in the upload."""
    raw, root = Path(ref), root.resolve()
    if raw.is_absolute():
        return (raw, "absolute") if raw.is_file() else (None, "")
    d = consumer.resolve().parent
    while True:
        c = d / raw
        if c.is_file():
            return c.resolve(), "relative"
        if d == root or root not in d.parents:
            break
        d = d.parent
    same = [p for p in root.rglob(raw.name) if p.is_file()]
    if len(same) == 1:
        return same[0].resolve(), "unique_basename"
    return None, ("ambiguous" if same else "")


def readmem_references(text: str) -> list[tuple[str, str]]:
    """(literal, how) for every path $readmem reads: a literal argument, or the
    string default of the parameter named as the argument."""
    clean = _strip_comments(text)
    out = []
    for m in _READMEM_RE.finditer(clean):
        if m.group(2) is not None:
            out.append((m.group(2), "literal"))
            continue
        p = re.search(_PARAM_RE % re.escape(m.group(1)), clean)
        if p:
            out.append((p.group(1), "parameter %s" % m.group(1)))
    return out


def memory_parameter_references(texts: dict[Path, str]) -> dict[Path, list[tuple[str, str, int, int]]]:
    """Follow named parameter bindings to real $readmem consumers.

    A parent often supplies the filename while the RAM's default is empty.
    Follow identifier forwarding too; relocate only strings on that binding
    chain, not arbitrary parameters which happen to have the same name.
    """
    modules = {}
    for path, text in texts.items():
        for match in re.finditer(r'\bmodule\s+([\w$]+)\b(.*?)\bendmodule\b', _strip_comments(text), re.S):
            modules.setdefault(match[1], []).append((path, match[2], match.start(2)))
    # Duplicate module definitions are ambiguous; leave them to the compiler.
    modules = {name: entries[0] for name, entries in modules.items() if len(entries) == 1}
    needed = {name: {m[1] for m in _READMEM_RE.finditer(body) if m[2] is None}
              for name, (_, body, _) in modules.items()}
    bindings = []
    if modules:
        instance = re.compile(r'(?<![\w$])(' + '|'.join(re.escape(n) for n in modules) + r')\s*#\s*\(')
        for parent, (path, body, offset) in modules.items():
            for match in instance.finditer(body):
                depth, quoted, escaped, end = 1, False, False, match.end()
                for end in range(match.end(), len(body)):
                    char = body[end]
                    if quoted:
                        if escaped: escaped = False
                        elif char == '\\': escaped = True
                        elif char == '"': quoted = False
                    elif char == '"': quoted = True
                    elif char == '(': depth += 1
                    elif char == ')':
                        depth -= 1
                        if not depth: break
                if depth: continue
                for arg in re.finditer(r'\.([\w$]+)\s*\(\s*("([^"\n]*)"|[A-Za-z_][\w$]*)\s*\)', body[match.end():end]):
                    span = (offset + match.end() + arg.start(3), offset + match.end() + arg.end(3)) if arg[3] is not None else None
                    bindings.append((parent, match[1], arg[1], arg[2], arg[3], path, span))
    while True:
        changed = False
        for parent, child, parameter, argument, literal, _, _ in bindings:
            if parameter in needed[child] and literal is None and argument not in needed[parent]:
                needed[parent].add(argument)
                changed = True
        if not changed: break
    result = {path: [] for path in texts}
    for path, text in texts.items():
        for match in _READMEM_RE.finditer(_strip_comments(text)):
            if match[2] is not None:
                result[path].append((match[2], 'literal', *match.span(2)))
    for name, (path, body, offset) in modules.items():
        for parameter in needed[name]:
            match = re.search(_PARAM_RE % re.escape(parameter), body)
            if match:
                result[path].append((match[1], 'memory parameter %s.%s' % (name, parameter), offset + match.start(1), offset + match.end(1)))
    for parent, child, parameter, _, literal, path, span in bindings:
        if parameter in needed[child] and literal is not None:
            result[path].append((literal, 'memory binding %s.%s' % (child, parameter), *span))
    return result


_PACKAGE = re.compile(r"\bpackage\s+(?:(?:automatic|static)\s+)?([a-zA-Z_][\w$]*)\s*;")
_SCOPE = re.compile(r"(?<![\w$`])([a-zA-Z_][\w$]*)\s*::")
_COMMENT_OR_STRING = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', re.S)


def _package_refs(text: str) -> dict:
    """Use only unconditional, literal references as reasons to move a file."""
    if "`" not in text:
        return dict.fromkeys(_SCOPE.findall(text))
    depth = 0
    literals = []
    for line in text.splitlines():
        if "`" not in line:
            if not depth:
                literals.append(line)
            continue
        # Do not join a name and :: across a directive or infer dependencies
        # from a macro body. Leave multiline preprocessing to the compiler.
        literals.append(";")
        if line.rstrip().endswith("\\"):
            break
        for directive in re.findall(r"`(ifdef|ifndef|elsif|else|endif)\b", line):
            if directive in ("ifdef", "ifndef"):
                depth += 1
            elif not depth:
                return {}
            elif directive == "endif":
                depth -= 1
    return dict.fromkeys(_SCOPE.findall("\n".join(literals)))


def _package_order(sources: list[Path], texts: dict[Path, str]) -> list[Path]:
    """Move providers only, leaving the order of all other files unchanged.

    An explicit package declaration is required. A filename suffix is not
    evidence. Mixed units and preprocessed packages may have order-sensitive
    side effects, so leave those to the compiler. Do not break cycles by guess.
    """
    if len(sources) < 2 or len(texts) != len(sources) or not any("::" in t for t in texts.values()):
        return sources
    providers = {}
    seen = set()
    refs = {}
    for src in sources:
        text = _COMMENT_OR_STRING.sub(" ", texts[src]).strip()
        refs[src] = _package_refs(text)
        for name in _PACKAGE.findall(text):
            if name in seen:
                return sources
            seen.add(name)
        unit = _PACKAGE.match(text)
        if (unit and "`" not in text and text.count("endpackage") == 1
                and re.search(r"\bendpackage\s*(?::\s*" + re.escape(unit[1]) + r")?\s*$", text)):
            providers[unit[1]] = src
    if not providers:
        return sources

    # A depth-first walk pulls in a package (and its own dependencies) only
    # when first needed, unlike moving every package to the front.
    result, done, active = [], set(), set()
    for src in sources:
        stack = [(src, False)]
        while stack:
            path, ready = stack.pop()
            if path in done:
                continue
            if ready:
                active.remove(path)
                done.add(path)
                result.append(path)
            elif path in active:
                return sources
            else:
                # A package pulled forward must bring its dependencies too.
                # Mixed units, conditional declarations and external scopes
                # have no safe move here, including in a transitive chain.
                if path != src and any(name not in providers for name in refs[path]):
                    return sources
                active.add(path)
                stack.append((path, True))
                stack.extend((providers[name], False) for name in reversed(refs[path])
                             if name in providers and providers[name] != path)
    return result


def fix_sources(copied: list[Path], src_root: Path, rtl_root: Path,
                only: set[Path] | None = None,
                original_paths: dict[Path, Path] | None = None) -> tuple[list[Path], list[dict], list[dict]]:
    """Apply the create-time recipes to the project's copies.

    `copied` are the project copies, laid out under `rtl_root` as the originals
    are under `src_root`; `only`, when given, is the manifest's source list (the
    recipes still apply to it -- a listed file another one includes is still a
    header). Returns (sources to compile, fixes, missing data files)."""
    # a manifest may list a .vh/.svh as a source: compiled as listed (its `defines
    # can be global), unless another file `include`s it -- then it is a header
    exts = (".v", ".sv") if only is None else (".v", ".sv", ".vh", ".svh")
    sources = [p for p in copied if p.suffix.lower() in exts and (only is None or p in only)]
    fixes, missing = [], []
    inc = included_headers(copied)
    for h in sorted((inc | loose_snippets(sources)) & set(sources)):
        sources.remove(h)
        fixes.append({"recipe": "header_not_source", "file": str(h.relative_to(rtl_root)),
                      "detail": "被其他文件 `include 的头文件，不再单独编译" if h in inc
                      else "没有模块声明的代码片段（只能粘贴进模块里用），不单独编译"})
    texts = {f: f.read_bytes().decode('utf-8', errors='surrogateescape') for f in sources}
    if only is None:
        ordered = _package_order(sources, texts)
        if ordered != sources:
            positions = {f: i for i, f in enumerate(sources)}
            for i, f in enumerate(ordered):
                if i < positions[f]:
                    fixes.append({"recipe": "sv_package_order", "file": str(f.relative_to(rtl_root)),
                                  "detail": "在使用它的源文件之前编译 SystemVerilog 包"})
            sources = ordered
    parameter_refs = memory_parameter_references(texts)
    for f in sources:
        # Source fixes change only path literals. Preserve non-UTF-8 comment
        # bytes and CRLF instead of decoding with replacement/universal lines.
        text = texts[f]
        orig = (original_paths or {}).get(f, src_root / f.relative_to(rtl_root))
        new = text
        edits = {}
        for ref, how, start, end in dict.fromkeys(parameter_refs[f]):
            if not ref or Path(ref).is_absolute() and Path(ref).is_file():
                continue
            found, via = _resolve_data(ref, orig, src_root)
            if not found or src_root.resolve() not in found.parents:
                missing.append({"file": str(f.relative_to(rtl_root)), "reference": ref, "via": how,
                                "reason": "上传的文件里有多个同名数据文件" if via == "ambiguous"
                                else "上传的文件里没有这个数据文件"})
                continue
            dst = rtl_root / found.relative_to(src_root.resolve())
            if not dst.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(found.read_bytes())
            edits[(start, end)] = str(dst)
            fixes.append({"recipe": "readmem_absolute", "file": str(f.relative_to(rtl_root)),
                          "detail": "$readmem 路径 %s（%s）→ %s（%s）"
                          % (ref, how, dst.relative_to(rtl_root), {"relative": "按相对路径找到",
                             "unique_basename": "按唯一文件名找到"}.get(via, via))})
        for (start, end), replacement in sorted(edits.items(), reverse=True):
            new = new[:start] + replacement + new[end:]
        if new != text:
            f.write_bytes(new.encode("utf-8", errors="surrogateescape"))
    return sources, fixes, missing


# -- synthesis-failure recipes ------------------------------------------------

SYNTH_RECIPES = (
    {"id": "strip_vendor_attr", "hook": "strip_vendor_attr.tcl",
     "signature": re.compile(r"STA-0171\].*1_2_yosys\.v line \d+, syntax error"),
     "needs": "altera_attribute",
     "label": "去掉 FPGA 厂商属性 altera_attribute"},
)

QUARANTINED_SYNTH_RECIPES = (
    {"id": "aldff_to_dffsr",
     "signature": re.compile(r"unmapped internal cell of type \\?\$_ALDFFE?_"),
     "reason": "异步加载转换已停用：C01169、C03509 的原始 RTL 仿真存在复位行为反例；"
               "需要证明原始功能等价，不能仅凭 DRC/LVS 通过启用"},
)


def semantic_blockers(log_text: str) -> list[dict]:
    return [{"recipe": r["id"], "reason": r["reason"]}
            for r in QUARANTINED_SYNTH_RECIPES if r["signature"].search(log_text)]

SV_FRONTEND_RECIPE = {
    "id": "sv_frontend",
    "label": "用 Slang 前端转换 SystemVerilog，再交给原 ORFS 综合",
    # Yosys source diagnostics, not STA netlist errors or arbitrary flow errors.
    # A malformed source may also match; slang must actually compile it before
    # anything is activated. Never suppress an error or infer a black box.
    "signature": re.compile(
        r"[^\n]+\.(?:sv|v|svh|vh):\d+: ERROR: (?:"
        r"syntax error, unexpected (?:TOK_[A-Z0-9_]+|OP_CAST|'\[')|"
        r"Failed to detect width for parameter )"),
}


# Applied after a SUCCESSFUL synthesis, from the netlist itself (no failure
# signature): LVS netlists are case-insensitive, so a non-port net named like a
# port up to case (`reg count` beside `input COUNT`, nangate45 C03945) merges with
# it and KLayout reports "Net COUNT[0] is not matching any net". The hook renames
# only such internal nets; ports, connectivity and logic are unchanged.
CASE_RENAME_RECIPE = {"id": "case_rename", "hook": "case_rename.tcl",
                      "label": "内部信号与端口名仅大小写不同（LVS 网表不分大小写），给内部信号改名"}

_DECL_RE = re.compile(r"^\s*(input|output|inout|wire|reg)\s+(?:signed\s+)?(?:\[[^\]]*\]\s*)?"
                      r"(\\\S+|[A-Za-z_][\w$]*)", re.M)


def case_collisions(netlist: Path, top: str) -> list[str]:
    """Internal nets of the synthesized top whose name equals a port's up to case."""
    try:
        t = netlist.read_text(errors="replace")
    except OSError:
        return []
    m = re.search(r"^\s*module\s+\\?%s\b" % re.escape(top), t, re.M)
    if not m:
        return []
    body = t[m.start():t.find("endmodule", m.start())]
    ports, nets = set(), set()
    for kind, name in _DECL_RE.findall(body):
        # synthesis bit-blasts a register into escaped per-bit nets: `\count[3] `
        name = re.sub(r"\[\d+\]$", "", name.lstrip("\\"))
        (ports if kind in ("input", "output", "inout") else nets).add(name)
    lower = {p.lower() for p in ports}
    return sorted(n for n in nets - ports if n.lower() in lower)


def hook_path(recipe_id: str) -> Path:
    for r in QUARANTINED_SYNTH_RECIPES:
        if r["id"] == recipe_id:
            raise ValueError(r["reason"])
    r = next(r for r in SYNTH_RECIPES + (CASE_RENAME_RECIPE,) if r["id"] == recipe_id)
    return signoff_scripts() / "flow" / "orfs_hooks" / r["hook"]


def match_synth_failure(log_text: str, netlist: Path | None, tried: list[str]) -> list[dict]:
    """Recipes whose signature is in the synthesis log, not tried before.

    `needs` is checked in the netlist yosys wrote, so a STA-0171 on some other
    construct never triggers the attribute strip."""
    hits = []
    for r in SYNTH_RECIPES:
        if r["id"] in tried or not r["signature"].search(log_text):
            continue
        if r.get("needs"):
            try:
                if r["needs"] not in netlist.read_text(errors="replace"):
                    continue
            except (OSError, AttributeError):
                continue
        hits.append(r)
    r = SV_FRONTEND_RECIPE
    if r["id"] not in tried and r["signature"].search(log_text):
        hits.append(r)
    return hits


def _tcl_quote(value: str) -> str:
    if any(c in value for c in "\n\r\0"):
        raise ValueError("newline/NUL in synthesis argument")
    for c in ('\\', '"', '$', '[', ']'):
        value = value.replace(c, '\\' + c)
    return '"' + value + '"'


def prepare_slang(project: Path, meta: dict) -> dict:
    """Prepare a bounded translation attempt; the pipeline owns its subprocess.

    The plugin is loaded by its own Yosys, never by the incompatible ORFS one.
    R2G_SLANG_YOSYS can point to another compatible oss-cad-suite installation.
    """
    override = os.environ.get("R2G_SLANG_YOSYS")
    if not override:
        # Load the installer's custom-prefix pin in fresh CLI/web processes.
        # Keep Slang's Yosys separate from the pinned physical-flow synthesizer.
        resolved = subprocess.run(
            ["bash", "-c", 'source "$1" >/dev/null && printf "%s" "${R2G_SLANG_YOSYS:-}"',
             "r2g-slang-pin", str(signoff_scripts() / "flow/_env.sh")],
            capture_output=True, text=True, timeout=30,
        )
        if resolved.returncode == 0:
            override = resolved.stdout.strip()
    candidates = [Path(override)] if override else [
        Path.home() / "r2g_toolchain/oss-cad-suite/bin/yosys",
        Path("/opt/OpenROAD/oss-cad-suite/bin/yosys"),
        Path("/r2g_toolchain/oss-cad-suite/bin/yosys"),
    ]
    binary = next((p for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)
    if binary is None:
        raise FileNotFoundError("缺少配套的 Yosys/Slang；设置 R2G_SLANG_YOSYS 指向其 yosys")
    work = project / "frontend"
    work.mkdir(exist_ok=True)
    output = work / "slang.v"
    # Refuse stale output from a previous/partial attempt.
    output.unlink(missing_ok=True)
    args = ["-D", "SYNTHESIS", "--keep-hierarchy", "--compat=vcs",
            "--ignore-assertions", "--top", meta["top"]]
    for inc in meta["include_dirs"]:
        args += ["-I", inc]
    for define in meta.get("defines", []):
        args += ["-D", define]
    args += meta["files"]
    # Tcl passes real argv words to plugins; a .ys script retains quotes in
    # read_slang's argv, making even quoted switches look like filenames.
    script = work / "slang.tcl"
    script.write_text(
        "yosys plugin -i slang\nyosys read_slang " + " ".join(map(_tcl_quote, args)) + "\n"
        + "yosys hierarchy -check -top " + _tcl_quote(meta["top"]) + "\n"
        + "yosys proc\nyosys opt_clean\nyosys write_verilog -noattr " + _tcl_quote(str(output)) + "\n")
    return {
        "command": [str(binary), "-T", "-c", str(script)],
        "output": str(output), "script": str(script), "tool": str(binary),
        "input_sha256": {str(p.relative_to(project)): hashlib.sha256(p.read_bytes()).hexdigest()
                         for p in sorted((project / "rtl").rglob("*")) if p.is_file()},
    }


def write_synth_hook(project: Path, recipe_ids: list[str]) -> Path:
    """One SYNTH_CANONICALIZE_TCL that sources each recipe's script in order."""
    p = project / "constraints" / "frontend_fix.tcl"
    p.write_text("".join("source {%s}\n" % hook_path(i) for i in recipe_ids))
    return p
