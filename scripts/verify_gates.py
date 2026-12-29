"""Run repository gates from the checkout root, without importing application code.

Every milestone checks all files present. Missing future milestone inputs do
not require scaffolding. JSON is accepted in YAML files even without PyYAML.
Traceability maps REQ IDs to pytest paths or node IDs (or a 'tests' list).
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import math
import re
import subprocess
import sys
import tokenize
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

SPEC = Path("docs/CHESS_ENGINE_SPEC.md")
SRC = Path("src/chess_coach")
TESTS = Path("tests")
REGISTRY = Path("configs/concepts_registry.yaml")
PROFILES = Path("configs/profiles.yaml")
MANIFEST = Path("artifacts/implementation_manifest.json")
TRACE = TESTS / "traceability.yaml"

# Section 13. Match the placement alone so changing the clocks cannot hide a fixture.
POSITIONS = {
    "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR": "A",
    "r1bqkbnr/1pp2ppp/p1p5/4p3/4P3/5N2/PPPP1PPP/RNBQK2R": "B",
    "rnbq1rk1/pp2bppp/2p2n2/3p2B1/3P4/2NBP3/PP3PPP/R2QK1NR": "C",
    "r1bqr1k1/pp1nbppp/2p2n2/3p2B1/3P4/2NBP3/PP2NPPP/R2Q1RK1": "C",
    "r1bqr1k1/pp1nbppp/2p2n2/3p2B1/3P4/2NBPN2/PP3PPP/R2Q1RK1": "C",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR": "D",
    "8/8/8/8/R3p2k/8/3P4/4K3": "D2",
    "8/8/8/8/R2Pp2k/8/8/4K3": "D2",
    "7k/8/5K2/6Q1/8/8/8/8": "E",
    "7k/8/5KQ1/8/8/8/8/8": "F",
}
FIELDS = set("""
    concept_id formal_definition detection_algorithm required_history board_predicates
    supporting_evidence tactical_validation_requirements counterexamples allowed_wording
    forbidden_wording positive_negative_tests supported_evidence_strength computational_cost
    implementation_status
""".split())
STATUSES = set("""
    IMPLEMENTED_AND_TESTED IMPLEMENTED_NOT_EXECUTED PARTIALLY_IMPLEMENTED BLOCKED
    NOT_IMPLEMENTED EXPERIMENTAL REJECTED_AFTER_EVALUATION
""".split())
UNAVAILABLE = {
    "STOCKFISH_UNAVAILABLE", "MAIA3_UNAVAILABLE", "SYZYGY_UNAVAILABLE", "LLM_API_KEY_UNAVAILABLE",
}
WIRE_SIMULATIONS = {
    TESTS / "metamorphic/test_comm_attacks.py": "Adversarial selector wire simulation and deterministic replay",
    TESTS / "integration/test_llm_adapters.py": "Provider wire simulation",
    TESTS / "integration/test_m6b_provider.py": "Provider wire simulation through the publication API",
}
STOCKFISH_TESTS = TESTS / "integration/test_stockfish_uci.py"
REAL_STOCKFISH_CASES = {
    "test_real_stockfish19_multipv_wdl_and_fresh_board_legal_pvs",
    "test_real_stockfish19_async_dispatch_via_threadpool_and_semaphore",
}
REAL_STOCKFISH_CRASH_CASE = "test_real_stockfish19_subprocess_crash_recovery_zero_leaked_pids"
MARKERS = re.compile(r"(?<![^\W_])(TODO|FIXME|XXX|HACK|NotImplementedError|placeholders?)(?![^\W_])", re.I)
RANKING = {"eval_norm", "decision", "stability", "comm_plan", "EvaluationScore", "RegretBounds",
    "MoveGrade", "ranking", "openai", "genai"}
GENERATORS = set("""
    tactics positional plans hypotheses counterfactual candidates falsification
    decision stability difficulty player_model education claims comm_plan renderer
    evidence
    generators heuristics
""".split())
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
SKIP = {"pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail", "pytest.skip", "pytest.xfail"}


def check_spec(report):
    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, encoding="utf8", errors="replace")

    inside = git("rev-parse", "--is-inside-work-tree")
    if inside.returncode:
        if "not a git repository" not in inside.stderr.lower():
            report(SPEC, 1, inside.stderr.strip())
        return
    if git("ls-files", "--error-unmatch", "--", SPEC).returncode:
        report(SPEC, 1, "spec is missing or untracked")
        return
    for options in ([], ["--cached"]):
        result = git("diff", *options, "--no-ext-diff", "--no-textconv", "-U0", "--exit-code",
                     "HEAD", "--", SPEC)
        if result.returncode:
            lines = re.findall(r"^@@ -\S+ \+(\d+)", result.stdout, re.M)
            for line in lines or [1]:
                report(SPEC, max(1, int(line)), result.stderr.strip() or "spec differs from HEAD")
            return


def qualified(node, aliases):
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return qualified(node.value, aliases) + "." + node.attr
    if isinstance(node, ast.Subscript):
        return qualified(node.value, aliases)
    return ""


def imports(tree, path):
    """Return fully resolved import targets, including from .. import name."""
    package = path.parent.parts[1:] if path.is_relative_to(SRC) else ()
    aliases, targets = {}, []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        prefix = ""
        if isinstance(node, ast.ImportFrom):
            parts = list(package[:len(package) - node.level + 1]) if node.level else []
            if node.module:
                parts.append(node.module)
            prefix = ".".join(parts) + "."
        for item in node.names:
            name = prefix + item.name
            targets.append((item, name))
            if isinstance(node, ast.Import) and not item.asname:
                name = name.split(".")[0]
            aliases[item.asname or name.split(".")[-1]] = name
    return aliases, targets


def is_crash_injection(name):
    words = set(name.split("_"))
    return "crash" in words and bool({"subprocess", "inject", "injection", "worker"} & words)


def check_imports(path, module, targets, parents, report):
    for item, name in targets:
        parts = [re.sub(r"^\d\d_", "", part) for part in name.split(".")]
        if parts[0] == "chess_coach":
            parts.pop(0)
        root = parts[0] if parts else ""
        mock = (name == "unittest.mock" or name.startswith(("unittest.mock.", "pytest_mock."))
                or name == "pytest_mock" or getattr(item, "name", "") in {"MagicMock", "AsyncMock"}
                or name.endswith((".MagicMock", ".AsyncMock")))
        if mock and not path.is_relative_to(TESTS / "unit") and path not in WIRE_SIMULATIONS:
            owner = parents[item]
            while owner in parents and not isinstance(owner, FUNCTION):
                owner = parents[owner]
            injection = (path == STOCKFISH_TESTS and isinstance(owner, FUNCTION)
                         and is_crash_injection(owner.name))
            if not injection:
                report(path, item.lineno, f"mock import outside unit tests: {name}")
        if not module:
            continue
        if root in {"backend", "app", "legacy", "maia2", "chess_coach_v1"} or root.startswith("legacy_"):
            report(path, item.lineno, f"legacy import: {name}")
        if module[0] in {"tactics", "positional"}:
            if (RANKING.intersection(parts) or name == "chess_coach.*"
                    or root == "contracts" and parts[-1] == "*"):
                report(path, item.lineno, f"ranking-blind module imports {name}")
        prover = root == "proof" and any(p.lstrip("_").startswith("prover") or p == "*" for p in parts)
        if module[:2] == ("proof", "checker") and (
            prover or root.lstrip("_").startswith("prover") or name == "chess_coach.proof"
        ):
            report(path, item.lineno, f"checker imports prover: {name}")
        elif module[:2] == ("proof", "checker") and name.startswith("chess_coach") and root != "contracts":
            report(path, item.lineno, f"checker imports shared implementation: {name}")
        if module[0] == "verify" and (prover or root in GENERATORS or name == "chess_coach.*"):
            report(path, item.lineno, f"verifier imports generator: {name}")


def check_body(node, parent, aliases, bad):
    body = node.body[1:] if ast.get_docstring(node) is not None else node.body
    if not body:
        bad(node, "docstring-only function")
        return
    if not all(isinstance(s, ast.Pass) or (
        isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis
    ) for s in body):
        return
    stmt = body[0]
    if any(isinstance(s, ast.Pass) for s in body):
        bad(stmt, "pass-only function")
        return
    protocol = isinstance(parent, ast.ClassDef) and any(
        qualified(b, aliases) in {"typing.Protocol", "typing_extensions.Protocol"} for b in parent.bases
    )
    decorators = {qualified(d, aliases) for d in node.decorator_list}
    if not (protocol or decorators & {"typing.overload", "typing_extensions.overload"}
            or isinstance(parent, ast.ClassDef) and "abc.abstractmethod" in decorators):
        bad(stmt, "ellipsis-only concrete function")


def check_test(tree, aliases, parents, bad):
    def marker(node):
        name = qualified(node.func if isinstance(node, ast.Call) else node, aliases)
        return name.startswith("pytest.mark.") and name.removeprefix("pytest.mark.") in UNAVAILABLE

    def approved_reason(node):
        if isinstance(node, ast.Call) and (name := qualified(node.func, aliases)) in SKIP:
            reasons = [k.value for k in node.keywords if k.arg == "reason"]
            if name in {"pytest.skip", "pytest.xfail"}:
                reasons.extend(node.args[:1])
            return any(isinstance(r, ast.Constant) and isinstance(r.value, str)
                       and r.value.split(":", 1)[0].strip() in UNAVAILABLE for r in reasons)
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Constant) and node.test.value is True:
            bad(node, "vacuous assert True")
            continue
        elif isinstance(node, (ast.Attribute, ast.Name)) and qualified(node, aliases) in SKIP:
            reason = "unapproved pytest skip/xfail"
            if approved_reason(parents[node]):
                continue
        else:
            continue
        owner = node
        while owner in parents:
            owner = parents[owner]
            if any(marker(d) or (isinstance(node, ast.Assert) and approved_reason(d))
                   for d in getattr(owner, "decorator_list", ())):
                break
        else:
            bad(node, reason)


def check_file(path, inactive, report):
    source = path.is_relative_to(SRC)
    if source:
        for line, data in enumerate(path.read_bytes().splitlines(), 1):
            for fen, case in POSITIONS.items():
                if fen.encode() in data:
                    report(path, line, f"hardcoded Case {case} FEN")
    if path.suffix != ".py":
        return
    try:
        with tokenize.open(path) as stream:
            text = stream.read()
        tree = ast.parse(text, filename=str(path))
        if source:
            for token in tokenize.generate_tokens(io.StringIO(text).readline):
                for match in MARKERS.finditer(token.string):
                    report(path, token.start[0] + token.string.count("\n", 0, match.start()),
                           f"forbidden marker {match[0]}")
    except (SyntaxError, tokenize.TokenError) as exc:
        line = exc.lineno if isinstance(exc, SyntaxError) else exc.args[1][0]
        report(path, line or 1, f"invalid Python: {exc.args[0]}")
        return

    def bad(node, reason):
        report(path, node.lineno, reason)

    parents = {child: n for n in ast.walk(tree) for child in ast.iter_child_nodes(n)}
    aliases, targets = imports(tree, path)
    module = path.relative_to(SRC).with_suffix("").parts if source else ()
    module = tuple(re.sub(r"^\d\d_", "", part) for part in module)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and qualified(node.func, aliases) in {
            "importlib.import_module", "__import__", "builtins.__import__"
        } and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            targets.append((node.args[0], node.args[0].value.lstrip(".")))
    check_imports(path, module, targets, parents, report)
    if not source:
        check_test(tree, aliases, parents, bad)
        return
    emitter = (module[0] in {"tactics", "positional", "claims", "hypotheses", "plans", "education"}
               or any("emit" in part for part in module))
    lines = text.split("\n")
    for node in ast.walk(tree):
        if isinstance(node, FUNCTION):
            check_body(node, parents[node], aliases, bad)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            for fen, case in POSITIONS.items():
                if fen in value and fen not in lines[node.lineno - 1] and "\n" not in value:
                    bad(node, f"hardcoded Case {case} FEN")
            if value in inactive and (emitter or isinstance(parents[node], (ast.Call, ast.keyword, ast.Dict))):
                bad(node, f"REGISTERED_ONLY concept in claim emitter: {value}")
        if module[0] in {"tactics", "positional"} and isinstance(node, ast.Attribute):
            if node.attr in {"EvaluationScore", "RegretBounds", "MoveGrade"}:
                bad(node, f"ranking-blind module accesses {node.attr}")
        if module[0] == "verify" and isinstance(node, ast.Attribute) and node.attr == "verified":
            if isinstance(node.ctx, ast.Load):
                bad(node, "verifier reads producer verified flag")
        if module[0] == "verify" and isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            if isinstance(node.slice, ast.Constant) and node.slice.value == "verified":
                bad(node, "verifier reads producer verified flag")


class Document:
    """Keep source locations for mapping keys and sequence items, including JSON."""

    def __init__(self, path, report):
        self.path = path
        self.report = report
        self.lines = {(): 1}
        text = path.read_text(encoding="utf-8-sig")
        try:
            self.data = json.loads(text)
        except json.JSONDecodeError:
            if path.suffix == ".json":
                raise
            self.load_yaml(text)
        else:
            # Follow the already validated JSON in insertion order. Each key or
            # array element starts at the next token, including nested objects.
            tokens = iter((m[0], line) for line, row in enumerate(text.split("\n"), 1)
                          for m in re.finditer(r'"(?:\\.|[^"\\])*"|[{}\[\]]|[^\s,:\[\]{}"]+', row))

            def index(value, loc):
                if not isinstance(value, (list, dict)):
                    return
                for key, child in items(value):
                    token, line = next(tokens)
                    if isinstance(value, dict):
                        if json.loads(token) != key:
                            raise ValueError(f"duplicate JSON key on line {line}")
                        next(tokens)
                    self.lines[loc + (key,)] = line
                    index(child, loc + (key,))
                token, line = next(tokens)
                if token not in ("}", "]"):
                    raise ValueError(f"duplicate JSON key on line {line}")

            next(tokens)
            index(self.data, ())

    def load_yaml(self, text):
        try:
            import yaml
        except ImportError as exc:
            raise ValueError("install PyYAML to validate non-JSON YAML") from exc

        def index(node, loc, ancestors):
            if node in ancestors:
                raise ValueError(f"recursive YAML alias on line {node.start_mark.line + 1}")
            if isinstance(node, yaml.MappingNode):
                entries = [(k.value, v, k) for k, v in node.value]
            elif isinstance(node, yaml.SequenceNode):
                entries = [(i, v, v) for i, v in enumerate(node.value)]
            else:
                return
            for key, child, start in entries:
                sub = loc + (key,)
                line = start.start_mark.line + 1
                if sub in self.lines:
                    raise ValueError(f"duplicate YAML key on line {line}")
                self.lines[sub] = line
                index(child, sub, ancestors | {node})

        try:
            self.data = yaml.safe_load(text)
            index(yaml.compose(text, Loader=yaml.SafeLoader), (), set())
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            raise ValueError(f"invalid YAML on line {mark.line + 1 if mark else 1}") from exc

    def error(self, loc, message):
        while loc not in self.lines:
            loc = loc[:-1]
        self.report(self.path, self.lines[loc], message)


def items(value):
    return value.items() if isinstance(value, dict) else enumerate(value)


def records(doc, wrapper):
    data, loc = doc.data, ()
    if isinstance(data, dict) and wrapper in data:
        data, loc = data[wrapper], (wrapper,)
    if not isinstance(data, (list, dict)) or not data:
        doc.error(loc, f"expected nonempty {wrapper} mapping or list")
        return
    for key, entry in items(data):
        yield key, entry, loc + (key,)


def check_registry(doc):
    seen, inactive = set(), set()
    for _, entry, loc in records(doc, "concepts"):
        if not isinstance(entry, dict):
            doc.error(loc, "expected a concept record")
            continue
        missing = sorted(k for k in FIELDS if entry.get(k) in (None, "", [], {})
                         or isinstance(entry.get(k), str) and not entry[k].strip())
        if missing:
            doc.error(loc, "missing concept fields: " + ", ".join(missing))
        cid = entry.get("concept_id")
        if not isinstance(cid, str) or not cid.strip() or cid in seen:
            doc.error(loc + ("concept_id",), "invalid or duplicate concept_id")
            continue
        seen.add(cid)
        status = entry.get("implementation_status")
        if status == "REGISTERED_ONLY":
            inactive.add(cid)
        elif status not in ("ACTIVE", "EXPERIMENTAL"):
            doc.error(loc + ("implementation_status",), "invalid implementation_status")
    return inactive


FEATURE = re.compile(r"(?:^|_)(?:s_pv|pv_entropy|continuation_entropy|v_hk|vhk|multi_ply|"
                     r"voi|binprop|bin_prop|residual_style)(?:_|$)")


def check_profiles(doc):
    def visit(value, loc, group=False):
        if not isinstance(value, (dict, list)):
            return
        if isinstance(value, dict) and ("REQ-034" in value.values() or group and
                                        ("enabled_by_default" in value or "name" in value)):
            if value.get("enabled_by_default") is not False:
                doc.error(loc + ("enabled_by_default",), "REQ-034 enabled_by_default must be false")
            group = False
        for key, child in items(value):
            name = str(key).lower().replace("-", "_")
            container = name in {"experimental", "experimental_features", "experimental_flags", "req_034"}
            if container:
                if isinstance(child, (dict, list)):
                    visit(child, loc + (key,), True)
                    continue
            if group or container or FEATURE.search(name) or name.startswith("experimental_"):
                if isinstance(child, dict):
                    if child.get("enabled_by_default") is not False:
                        doc.error(loc + (key, "enabled_by_default"), "REQ-034 enabled_by_default must be false")
                elif child is not False:
                    doc.error(loc + (key,), "REQ-034 flag must default to false")
            visit(child, loc + (key,))

    if not isinstance(doc.data, dict):
        doc.error((), "expected profiles mapping")
    else:
        visit(doc.data, ())


def requirements(doc):
    result = {}
    for key, entry, loc in records(doc, "requirements"):
        ident = key
        if isinstance(entry, dict):
            ident = entry.get("requirement_id", entry.get("req_id", entry.get("id", key)))
        if not isinstance(ident, str) or not re.fullmatch(r"REQ-\d{3}", ident) or ident in result:
            doc.error(loc, "invalid or duplicate requirement ID")
        else:
            result[ident] = entry, loc
    return result


def check_statuses(doc):
    def visit(value, loc):
        if isinstance(value, (list, dict)):
            for key, child in items(value):
                if key == "status" and (not isinstance(child, str) or child not in STATUSES):
                    doc.error(loc + (key,), "invalid manifest status")
                visit(child, loc + (key,))

    visit(doc.data, ())
    if isinstance(doc.data, dict) and doc.data.get("modules"):
        for _, entry, loc in records(doc, "modules"):
            if isinstance(entry, dict) and "status" not in entry:
                doc.error(loc, "missing module status")
            elif not isinstance(entry, dict) and (not isinstance(entry, str) or entry not in STATUSES):
                doc.error(loc, "invalid module status")
    tested = {}
    for ident, (entry, loc) in requirements(doc).items():
        if isinstance(entry, dict):
            if "status" not in entry:
                doc.error(loc, f"{ident} missing status")
            status = entry.get("status")
        else:
            status = entry
            if not isinstance(status, str) or status not in STATUSES:
                doc.error(loc, f"{ident} invalid status")
        if status == "IMPLEMENTED_AND_TESTED":
            tested[ident] = loc
    return tested


def junit_cases(path):
    root = ET.parse(path).getroot()
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("expected a pytest JUnit testsuite")
    cases = []
    for case in root.iter("testcase"):
        name = case.get("name")
        if not name:
            raise ValueError("JUnit testcase without name")
        classname = case.get("classname", "")
        file = case.get("file", "").replace("\\", "/").removesuffix(".py").replace("/", ".")
        state = next((tag for tag in ("failure", "error", "skipped") if case.find(tag) is not None),
                     "passed")
        cases.append((classname, file, name, state))
    return cases


def matches(selector, case):
    classname, file, name, _ = case
    module, *nodes = selector.replace("\\", "/").removeprefix("./").split("::")
    module = module.removesuffix(".py").replace("/", ".")
    if not module or file and module != file:
        return False
    if not file and classname != module and not classname.startswith(module + "."):
        return False
    if not nodes:
        return True
    cls = classname.removeprefix(module).lstrip(".")
    if ".".join(nodes[:-1]) != cls:
        return False
    return nodes[-1] in (name, name.partition("[")[0])


def evidence_role(case):
    for path, role in WIRE_SIMULATIONS.items():
        if matches(path.as_posix(), case):
            return role
    if matches(STOCKFISH_TESTS.as_posix(), case):
        name = case[2].partition("[")[0]
        if name in REAL_STOCKFISH_CASES:
            return "Real Stockfish search"
        if name == REAL_STOCKFISH_CRASH_CASE:
            return "Real Stockfish crash injection and recovery"
        if is_crash_injection(name):
            return "Stockfish subprocess crash injection"
        return "Stockfish protocol test fixtures"
    if matches("tests/integration/test_maia3.py", case):
        return "Local Maia-3 inference with verified weights"
    if matches("tests/integration/test_api_e2e.py", case):
        return "In-process engine API and runtime checks"
    if case[0].startswith("tests.unit.") or case[1].startswith("tests.unit."):
        return "Unit tests"
    return "Other test execution (integration evidence unclassified)"


def report_junit_evidence(cases):
    counts = defaultdict(Counter)
    for case in cases:
        counts[evidence_role(case)][case[3]] += 1
    print("JUnit results by test role", file=sys.stderr)
    for role, outcomes in sorted(counts.items()):
        results = ", ".join(
            f"{outcomes[state]} {state}" for state in ("passed", "skipped", "failure", "error")
            if outcomes[state]
        )
        print(f"  {role}: {results}", file=sys.stderr)


def check_benchmark_report():
    """Require current, decision-level measurements when claiming REQ-032 completion."""
    try:
        data = json.loads(Path("artifacts/benchmark_report.json").read_bytes())
        for label, filename in (("dev", "benchmarks/dev_fixtures/fixtures.json"),
                                ("held_out", "benchmarks/held_out/fixtures.json"),
                                ("profiles", "configs/profiles.yaml"), ("lock", "artifacts/lock.json")):
            if data["input_sha256"][label] != hashlib.sha256(Path(filename).read_bytes()).hexdigest():
                return False
        results = data["measured_results"]
        rows = results["paired_observations"]
        stages = results["ablation_ladder_9_stages"]
        if (not data["split_disjointness"]["is_disjoint"] or not rows
                or len(rows) != len({r["fixture"] for r in rows})
                or len(rows) != data["split_disjointness"]["held_out_count"]
                or results["maia3_held_out_raw"]["count"] != len(rows)
                or [s["stage"] for s in stages] != list("ABCDEFGHI")
                or len({s["node_cap_per_decision"] for s in stages}) != 1):
            return False
        for stage in stages:
            key = stage["stage"]
            samples = [r for r in rows if key in r["stages"]]
            if len(samples) != stage["count"] or stage["nodes"] != sum(r["nodes"] for r in samples):
                return False
            if not samples:
                if key not in "HI" or stage["status"] not in ("IMPLEMENTED_NOT_EXECUTED", "EXPERIMENTAL"):
                    return False
                continue
            times = [r["stages"][key]["elapsed_ms"] for r in samples]
            if (not stage["mean_metrics"] or not math.isclose(stage["mean_latency_ms"], sum(times)/len(times))
                    or any(t <= 0 or not math.isfinite(t) for t in times)
                    or any(not 0 < r["nodes"] <= stage["node_cap_per_decision"] for r in samples)):
                return False
        return True
    except (OSError, KeyError, IndexError, TypeError, ValueError):
        return False


M8_EXTERNAL_INPUTS = {
    "adjudicated_labels": "external adjudicated labels and factual/causal evaluation",
    "human_calibration": "human Maia-3 dev and held-out calibration PGNs and metrics",
    "profile_laptop": "PROFILE_LAPTOP",
    "matched_gpu_profile": "matched GPU hardware profile",
    "stage_h": "Stage H live LLM-assisted ablation",
    "docker_build": "Docker application and CPU engine builds",
    "docker_image_scan": "Docker image scan",
    "docker_non_root_runtime": "Docker non-root runtime verification",
    "license_signoff": "release license sign-off and service Corresponding Source",
    "gate_7": "Section 20 Gate 7 held-out release report",
    "host_repositories": "host node scripts/repositories.mjs check",
}
M8_OFFLINE_GROUPS = ("gate_3", "gate_4", "gate_5", "gate_6", "evaluation_harness")


def evidence_json(value):
    """Open only digest-bound evidence inside the checkout."""
    if not isinstance(value, dict) or not isinstance(value.get("path"), str):
        return None
    path = Path(value["path"])
    if path.is_absolute() or not path.resolve().is_relative_to(Path.cwd().resolve()):
        return None
    try:
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != value.get("sha256"):
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def offline_ablation(value, split):
    report = evidence_json(value)
    if not report or report.get("ablation_split") != split:
        return False
    try:
        for label, file in (("dev", "benchmarks/dev_fixtures/fixtures.json"),
                            ("held_out", "benchmarks/held_out/fixtures.json"),
                            ("profiles", "configs/profiles.yaml"), ("lock", "artifacts/lock.json")):
            if report["input_sha256"][label] != hashlib.sha256(Path(file).read_bytes()).hexdigest():
                return False
        measured = report["measured_results"]
        rows = measured["paired_observations"]
        stages = measured["ablation_ladder_9_stages"]
        if not (report["split_disjointness"]["is_disjoint"]
                and len(rows) == len({row["fixture"] for row in rows}) == 23
                and measured[f"stockfish_{split}"]["count"] == 23
                and measured[f"stockfish_{split}"]["illegal_variation_rate"] == 0
                and measured["maia3_held_out_raw"]["count"] == 23
                and measured["syzygy_hits"] > 0 and measured["paid_provider_calls"] == 0
                and [stage["stage"] for stage in stages] == list("ABCDEFGHI")
                and len({(stage["node_cap_per_decision"], stage["deadline_ms"]) for stage in stages}) == 1):
            return False
        for stage in stages[:7]:
            samples = [row for row in rows if stage["stage"] in row["stages"]]
            if (not samples or len(samples) != stage["count"]
                    or sum(row["nodes"] for row in samples) != stage["nodes"]
                    or not stage["mean_metrics"] or not math.isfinite(stage["mean_latency_ms"])
                    or any(not 0 < row["nodes"] <= stage["node_cap_per_decision"] for row in samples)):
                return False
        return all(stage["count"] == 0 for stage in stages[7:]) and (
            stages[7]["status"], stages[8]["status"]
        ) == ("IMPLEMENTED_NOT_EXECUTED", "EXPERIMENTAL")
    except (OSError, KeyError, TypeError, ValueError):
        return False


def hardware_profile(data):
    try:
        rows = data["workloads"]
        return (
            data["kind"] == "local_hardware_profile" and bool(data["cpu"]) and bool(data["mode"])
            and data["games"] == len(rows) == len({row["sha256"] for row in rows}) >= 2
            and all(type(data[key]) in (int, float) and math.isfinite(data[key]) and data[key] > 0
                    for key in ("wall_s", "cpu_s", "peak_rss_mb", "ram_bytes", "sf_calls", "nodes"))
            and all(sum(row[key] for row in rows) == data[key] for key in ("sf_calls", "nodes"))
        )
    except (KeyError, TypeError, ValueError):
        return False


def release_input_valid(key, data):
    if not data:
        return False
    if key == "adjudicated_labels":
        metrics = data.get("metrics", {})
        return (data.get("kind") == "external_adjudication" and bool(data.get("input_sha256"))
                and bool(data.get("decisions")) and all(metrics.get(name) is not None for name in
                    ("factual_precision", "causal_precision", "explanation_coverage", "aurc")))
    if key == "human_calibration":
        metrics = data.get("calibrated", {})
        return (data.get("kind") == "external_human_pgn" and bool(data.get("dev_pgn_sha256"))
                and bool(data.get("held_out_pgn_sha256")) and bool(data.get("held_out_decisions"))
                and all(metrics.get(name) is not None for name in ("ece", "brier", "nll")))
    if key in {"profile_laptop", "matched_gpu_profile"}:
        return hardware_profile(data) and (
            data.get("host_class") == "laptop" if key == "profile_laptop" else data["mode"] == "cuda"
        )
    if key == "stage_h":
        return (data.get("stage") == "H" and data.get("mode") == "LLM_ASSISTED_PLANNING"
                and bool(data.get("provider_calls")) and bool(data.get("paired_decisions")))
    if key == "host_repositories":
        return data.get("exit") == 0 and data.get("command") == "node scripts/repositories.mjs check"
    if key.startswith("docker_"):
        return data.get("exit") == 0 and bool(data.get("image_digest")) and bool(data.get("command"))
    if key == "license_signoff":
        return data.get("approved") is True and bool(data.get("source_offer")) and bool(data.get("notices_sha256"))
    if key == "gate_7":
        try:
            results = data["measured_results"]
            human = results["human_explanations"]
            ablation = results["curated_ablation"]
            review = human["adjudication"]
            sources = data["evidence_inputs"]
            return (data["kind"] == "held_out_release_report" and data["outstanding_evidence"] == []
                    and type(data["held_out_decisions"]) is int and data["held_out_decisions"] > 0
                    and review["decisions"] == human["decisions"] == data["held_out_decisions"]
                    and review["capture_sha256"] == sources["production_capture"]["sha256"]
                    and all(review["metrics"].get(metric) is not None and metric in review["cluster_bootstrap_95pct"]
                            for metric in ("factual_precision", "causal_precision", "explanation_coverage", "abstention_rate", "aurc"))
                    and release_input_valid("human_calibration", results["human_maia_calibration"])
                    and [arm["stage"] for arm in ablation["offline_a_through_g"]] == list("ABCDEFG")
                    and all(ablation[stage]["delivered"] > 0 for stage in ("stage_h", "stage_i"))
                    and bool(data["proposed_release_targets"]) and bool(data["unexecuted_experiments"])
                    and bool(data["known_limitations"]))
        except (KeyError, TypeError, AttributeError):
            return False
    return False


def _static_m8_inputs(evidence):
    schema_hashes = evidence.get("schema_sha256")
    if not isinstance(schema_hashes, dict) or len(schema_hashes) != 42:
        return False
    exports = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in Path("schemas").glob("*.json")}
    if schema_hashes != exports:
        return False
    for name, path in (("license_audit", Path("artifacts/licenses_audit.md")),
                       ("third_party_notices", Path("THIRD-PARTY-NOTICES.md"))):
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != evidence.get(name):
            return False
    lock = json.loads(Path("artifacts/lock.json").read_bytes())
    required = {asset["sha256"] for asset in lock["assets"].values()} | set(lock["syzygy"]["files"].values())
    required.update(asset["binary_sha256"] for asset in lock["assets"].values() if "binary_sha256" in asset)
    observed = evidence.get("verified_artifact_digests", ())
    return isinstance(observed, list) and required <= set(observed)


def check_m8_release(manifest, trace, cases, junit_path, final):
    release = trace.data.get("m8_release", {})
    offline = (manifest.data.get("m8a_desktop", {}) or {}).get("evidence", {})
    for group in M8_OFFLINE_GROUPS:
        selectors = release.get("offline", {}).get(group, ())
        if not isinstance(selectors, list) or not selectors:
            trace.error(("m8_release", "offline", group), f"missing M8a selectors for {group}")
            continue
        for selector in selectors:
            if not isinstance(selector, str) or not any(
                matches(selector, case) and case[3] == "passed" for case in cases or ()
            ):
                trace.error(("m8_release", "offline", group), f"M8a has no passing evidence for {selector}")
    for split in ("dev", "held_out"):
        if not offline_ablation(offline.get(f"ablation_{split}"), split):
            manifest.error(("m8a_desktop",), f"missing or invalid M8a {split} ablation evidence")
    if not hardware_profile(evidence_json(offline.get("profile_desktop"))):
        manifest.error(("m8a_desktop",), "missing or invalid M8a desktop hardware profile")
    if not junit_path or hashlib.sha256(junit_path.read_bytes()).hexdigest() != offline.get("full_engine_junit_sha256"):
        manifest.error(("m8a_desktop",), "M8 requires the recorded full-engine JUnit evidence")
    if not _static_m8_inputs(offline):
        manifest.error(("m8a_desktop",), "missing or invalid schema export, license inventory or checksum evidence")
    if not final:
        return
    if set(release.get("external", ())) != M8_EXTERNAL_INPUTS.keys():
        trace.error(("m8_release", "external"), "final M8 external evidence mapping does not cover the release inputs")
    external = manifest.data.get("m8_release_evidence", {})
    for key, name in M8_EXTERNAL_INPUTS.items():
        if not release_input_valid(key, evidence_json(external.get(key))):
            manifest.error(("m8_release_evidence", key), f"missing or invalid M8 release evidence: {name}")
    gate_7 = evidence_json(external.get("gate_7"))
    if release_input_valid("gate_7", gate_7):
        sources = gate_7["evidence_inputs"]
        if (any((sources.get(key) or {}).get("sha256") != (external.get(key) or {}).get("sha256")
                for key in ("adjudicated_labels", "human_calibration", "stage_h"))
                or not offline_ablation(sources.get("offline_ablation"), "held_out")
                or not all(evidence_json(sources.get(key)) for key in ("production_capture", "stage_i"))):
            manifest.error(("m8_release_evidence", "gate_7"), "Gate 7 report does not bind the release inputs")
    report = manifest.data.get("definition_of_done", {})
    for key in map(str, range(1, 8)):
        if report.get(key, {}).get("status") != "IMPLEMENTED_AND_TESTED":
            manifest.error(("definition_of_done", key), f"Section 20 Gate {key} is not IMPLEMENTED_AND_TESTED")
    recorded = check_statuses(manifest)
    must = {ident for ident, (row, _) in requirements(trace).items() if row.get("priority") == "MUST"}
    missing = sorted(must - recorded.keys())
    if missing or len(must) != 29:
        manifest.error(("requirements",), f"M8 requires all 29 MUST requirements; missing: {', '.join(missing)}")
    if manifest.data.get("status") != "IMPLEMENTED_AND_TESTED":
        manifest.error(("status",), "overall M8 is not IMPLEMENTED_AND_TESTED")


M5C_CASE_MATRIX = "tests/regression/test_m5c_case_matrix.py"
M6A_TESTS = "tests/regression/test_m6a_publication.py"
M6B_PROVIDER_TESTS = "tests/integration/test_m6b_provider.py"
M6B_API_TESTS = "tests/integration/test_m6b_api.py"
M7_TESTS = "tests/integration/test_m7_longitudinal.py"
M7_ACCEPTANCE = {
    "REQ-024": {
        f"{M7_TESTS}::{name}" for name in (
            "test_consent_revocation_and_cross_account_isolation",
            "test_direct_storage_erasure",
            "test_demo_ephemeral_and_unconsented_zero_footprint",
            "test_sqlite_migration_transactions_and_postgresql_dialect",
            "test_opportunity_normalization_and_zero_sample",
        )
    } | {
        "tests/unit/test_player_model.py::test_all_eight_observable_categories_without_mind_reading",
        "tests/unit/test_player_model.py::test_default_account_database_excludes_checksum_locked_assets",
        "tests/unit/test_player_model.py::test_self_report_diagnosis_finds_earliest_divergence_and_illegal_move",
        "tests/integration/test_api_e2e.py::test_api_education_diagnosis_hidden_exercises_and_player_erasure",
        "tests/integration/test_engine_authorization.py::test_exercise_cookie_cannot_cross_tenants",
    },
    "REQ-025": {
        f"{M7_TESTS}::{name}" for name in (
            "test_transfer_and_discrimination_real_m4_m5",
            "test_persistent_spaced_repetition_clock",
            "test_demo_ephemeral_and_unconsented_zero_footprint",
        )
    } | {
        "tests/integration/test_m7b_education.py::test_registry_dispatcher_29_active_and_registered_only_rejected",
        "tests/integration/test_m7b_education.py::test_registry_predicate_boundary_semantics",
        "tests/integration/test_m7b_education.py::test_mating_drill_boundary_not_a_memorized_game_position",
        "tests/integration/test_m7b_education.py::test_retired_and_spoofed_evidence_abstains_before_persistence",
        "tests/integration/test_m7b_education.py::test_multi_family_verified_exercise_and_lesson[B]",
        "tests/integration/test_m7b_education.py::test_multi_family_verified_exercise_and_lesson[C]",
        "tests/integration/test_m7b_education.py::test_multi_family_verified_exercise_and_lesson[pawn]",
        "tests/integration/test_m7b_education.py::test_multi_family_verified_exercise_and_lesson[king]",
        "tests/integration/test_m7b_education.py::test_multi_family_verified_exercise_and_lesson[endgame]",
        "tests/unit/test_education.py::test_four_level_lesson_adapts_and_omits_unsupported_sections",
        "tests/unit/test_education.py::test_exercise_store_three_categories_hidden_answers_and_attempt_grading",
        "tests/integration/test_api_e2e.py::test_api_education_diagnosis_hidden_exercises_and_player_erasure",
    },
}


def reconcile(manifest, trace, cases, phase=None):
    tested = check_statuses(manifest)
    if "REQ-032" in tested and not check_benchmark_report():
        manifest.error(tested["REQ-032"], "REQ-032 lacks current paired benchmark observations")
    mapped = requirements(trace)
    if phase == "M5b":
        for ident, expected_count in (("REQ-019", 22), ("REQ-022", 8)):
            if ident not in tested:
                manifest.error(("requirements", ident), f"{phase} requires {ident} IMPLEMENTED_AND_TESTED")
            row, at = mapped.get(ident, ({}, ("requirements", ident)))
            acceptance = row.get("acceptance", ()) if isinstance(row, dict) else ()
            phase_selectors = [
                selector for selector in acceptance
                if isinstance(selector, str) and "::" in selector and not selector.startswith(M5C_CASE_MATRIX + "::")
            ] if isinstance(acceptance, list) else []
            if len(phase_selectors) < expected_count or len(set(phase_selectors)) != len(phase_selectors):
                trace.error(at, f"{phase} requires {expected_count} distinct acceptance node IDs for {ident}")
    if phase in {"M5c", "M6a", "M6"}:
        matrix = {
            f"{M5C_CASE_MATRIX}::test_case_matrix[{mode}-{case}]"
            for mode in ("discovery", "verification")
            for case in ("A", "B", "C", "D", "D2", "E", "F")
        }
        expected = {
            "REQ-019": set(),
            "REQ-020": set(),
            "REQ-021": matrix,
            "REQ-022": matrix,
            "REQ-033": {f"{M5C_CASE_MATRIX}::test_case_f_cascading_invalidation"},
        }
        if phase in {"M6a", "M6"}:
            publication_checks = {
                *(f"test_deterministic_case_matrix[{case}]" for case in ("A", "B", "C", "D", "D2", "E", "F")),
                "test_rejects_cross_request_and_stale_revision",
                "test_rejects_retired_search_and_preserves_independent_rules",
                "test_live_relationship_requires_both_replayed_endpoints",
                "test_real_syzygy_claim_and_forged_outcome",
            }
            audit_checks = publication_checks | {
                *(f"test_rejects_injected_clause[{attack}]" for attack in (
                    "move", "square", "centipawns", "syzygy", "win_rate", "only", "forced", "best", "causal", "intention",
                )),
                "test_rejects_dropped_or_altered_exact_severity",
                "test_personality_firewall",
            }
            expected = {
                "REQ-026": {f"{M6A_TESTS}::{name}" for name in publication_checks},
                "REQ-030": {f"{M6A_TESTS}::{name}" for name in audit_checks},
            }
        if phase == "M6":
            expected.update({
                "REQ-028": {f"{M6B_PROVIDER_TESTS}::{name}" for name in (
                    "test_selection_local_render_and_exact_audit",
                    "test_clause_auditor_rejects_inconsistent_rendered_selection",
                    "test_official_tokenizers_and_unmapped_luna",
                    *(f"test_invalid_wire_preserves_spend_and_falls_back[{case}]" for case in (
                        "prose-openai_invalid_json-1", "extra-SELECTION_SCHEMA_REJECTED-3",
                        "duplicate-openai_invalid_json-1", "plan-PLAN_NOT_APPROVED-3",
                        "style-STYLE_NOT_APPROVED-3", "detail-SELECTION_SCHEMA_REJECTED-3",
                    )),
                    *(f"test_operational_fallback[{case}]" for case in (
                        "unapproved", "timeout", "5xx", "pre_cost", "pre_token", "post_token", "post_cost",
                    )),
                    *(f"test_tokenizer_integrity_fails_closed[{name}]" for name in ("openai", "gemini")),
                )},
                "REQ-031": {f"{M6B_API_TESTS}::{name}" for name in (
                    "test_rest_contracts", "test_rest_error_contracts", "test_late_subscriber_completed",
                    "test_late_subscriber_other_terminal_states[failed]",
                    "test_late_subscriber_other_terminal_states[cancelled]", "test_stream_keepalive_and_terminal",
                )} | {f"{M6B_PROVIDER_TESTS}::test_selection_local_render_and_exact_audit"},
            })
            if cases is None:
                manifest.error(("requirements",), "M6 requires fresh passing JUnit evidence")
        for ident, selectors in expected.items():
            if ident not in tested:
                manifest.error(("requirements", ident), f"{phase} requires {ident} IMPLEMENTED_AND_TESTED")
            row, at = mapped.get(ident, ({}, ("requirements", ident)))
            acceptance = row.get("acceptance", []) if isinstance(row, dict) else []
            mapped_selectors = {selector for selector in acceptance if isinstance(selector, str)} if isinstance(acceptance, list) else set()
            for selector in sorted(selectors - mapped_selectors):
                trace.error(at, f"{phase} requires {ident} acceptance mapping for {selector}")
    if phase == "M7":
        for ident, selectors in M7_ACCEPTANCE.items():
            if ident not in tested:
                manifest.error(("requirements", ident), f"M7 requires {ident} IMPLEMENTED_AND_TESTED")
            row, at = mapped.get(ident, ({}, ("requirements", ident)))
            acceptance = row.get("acceptance", []) if isinstance(row, dict) else []
            mapped_selectors = set(x for x in acceptance if isinstance(x, str)) if isinstance(acceptance, list) else set()
            for selector in sorted(selectors):
                if selector not in mapped_selectors:
                    trace.error(at, f"M7 requires {ident} acceptance mapping for {selector}")
                if not cases or not any(matches(selector, case) and case[3] == "passed" for case in cases):
                    trace.error(at, f"M7 requires passing acceptance evidence for {selector}")
    if cases is None:
        return
    for ident, loc in tested.items():
        if ident not in mapped:
            manifest.error(loc, f"{ident} has no test mapping")
            continue
        selectors, at = mapped[ident]
        if isinstance(selectors, dict):
            row = selectors
            selectors = row.get("tests", row.get("test_files", row.get("nodeids")))
            acceptance = row.get("acceptance", [])
            if not isinstance(acceptance, list) or not all(
                isinstance(selector, str) and "::" in selector for selector in acceptance
            ):
                trace.error(at, f"{ident} has invalid acceptance node IDs")
            elif isinstance(selectors, list):
                selectors = selectors + acceptance
            elif isinstance(selectors, str):
                selectors = [selectors, *acceptance]
        if isinstance(selectors, str):
            selectors = [selectors]
        if not isinstance(selectors, list) or not selectors or not all(
            isinstance(s, str) and s.strip() for s in selectors
        ):
            trace.error(at, f"{ident} needs pytest paths or node IDs")
            continue
        hits = [case for case in cases if any(matches(s, case) for s in selectors)]
        if not any(case[3] == "passed" for case in hits):
            trace.error(at, f"{ident} has zero executed passing tests")
        for selector in selectors:
            if not any(matches(selector, case) and case[3] == "passed" for case in cases):
                trace.error(at, f"{ident} has no passing test for {selector}")
        for classname, _, name, state in hits:
            if state != "passed":
                trace.error(at, f"{ident} mapped {classname}::{name} has {state}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--milestone", required=True, choices=[f"M{i}" for i in range(9)] + ["ALL"])
    parser.add_argument("--junit-xml", type=Path)
    parser.add_argument("--phase", choices=["M5b", "M5c", "M6a", "M6", "M7", "M8a", "M8"])
    args = parser.parse_args()
    if args.phase and (args.milestone != args.phase[:2] or not args.junit_xml):
        parser.error(f"--phase {args.phase} requires --milestone {args.phase[:2]} and --junit-xml")
    errors = set()

    def report(path, line, reason):
        errors.add((path.as_posix(), line, reason))

    def run(path, fn, *params):
        try:
            return fn(*params)
        except (OSError, ValueError, ET.ParseError, RecursionError) as exc:
            line = getattr(exc, "lineno", None) or getattr(exc, "position", (1,))[0]
            match = re.search(r"on line (\d+)", str(exc))
            report(path, int(match[1]) if match else line, str(exc))

    def load(path):
        return run(path, Document, path, report)

    run(SPEC, check_spec, report)
    if SPEC.exists() and SRC.exists():
        for required in (REGISTRY, PROFILES, TRACE, MANIFEST):
            if not required.is_file():
                report(required, 1, "missing required gate input")
        if not args.junit_xml:
            report(MANIFEST, 1, "supply --junit-xml for checkout verification")
    if args.phase:
        for required in (MANIFEST, TRACE):
            if not required.is_file():
                report(required, 1, f"{args.phase} requires its manifest and traceability mapping")
    inactive = set()
    if REGISTRY.exists() and (registry := load(REGISTRY)):
        inactive = check_registry(registry)
    if PROFILES.exists() and (profiles := load(PROFILES)):
        check_profiles(profiles)
    for folder, pattern in ((SRC, "*"), (TESTS, "*.py")):
        for path in sorted(folder.rglob(pattern)):
            if path.is_file() and "__pycache__" not in path.parts:
                run(path, check_file, path, inactive, report)
    cases = run(args.junit_xml, junit_cases, args.junit_xml) if args.junit_xml else None
    if cases == []:
        report(args.junit_xml, 1, "JUnit contains no executed tests")
    for classname, file, name, state in cases or ():
        if state in {"failure", "error"}:
            report(args.junit_xml, 1, f"{classname or file}::{name} has {state}")
    if MANIFEST.exists() and TRACE.exists():
        manifest, trace = load(MANIFEST), load(TRACE)
        if manifest and trace:
            phase = args.phase or (args.milestone if args.milestone in {"M6", "M7"} else None)
            reconcile(manifest, trace, cases, phase)
            if args.phase in {"M8a", "M8"} or args.milestone == "M8" and SPEC.is_file():
                run(MANIFEST, check_m8_release, manifest, trace, cases, args.junit_xml, args.phase != "M8a")
    for path, line, reason in sorted(errors):
        print(f"{path}:{line}: {reason}", file=sys.stderr)
    if cases and not errors:
        report_junit_evidence(cases)
    print(f"{args.milestone}: {len(errors)} violation(s)")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
