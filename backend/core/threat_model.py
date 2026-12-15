"""Reads the threat model (docs/threat-model/threat-model.json), checks every link in it, and measures how many
threats each phase handles, with the method of Usman and Niaz (2018): % threats handled = handled / total x 100.

A threat is handled in
  requirements  when at least one of its SR ids is a row of the report's section 3.5,
  design        when its design row is a row of the report's section 4.5,
  testing       when at least one of its tests exists in the code.
"Before" counts the same thing without what this work added: threats marked gap_before (no requirement asked for
their protection), the new design rows, and the tests in files/test_paper_threats.py.
"""
import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # no Django needed: the report builder reads the model too
MODEL = ROOT / "docs" / "threat-model" / "threat-model.json"
REPORT = ROOT / "docs" / "02-doc2all-report.md"
STRIDE = {"S": "Spoofing", "T": "Tampering", "R": "Repudiation", "I": "Information disclosure", "D": "Denial of service",
          "E": "Elevation of privilege"}
NEW_ROWS = {"Screens · Text from names and files", "Server · Ids and choices", "Server · Keys and settings"}
NEW_TEST_MODULE = ("files.test_paper_threats", "accounts.")  # tests added after the "before" measure


def load():
    return json.loads(MODEL.read_text(encoding="utf-8"))


def _section(text, number):
    start = text.index(f"### {number} ")
    end = text.find("\n### ", start + 5)
    following = text.find("\n## ", start + 5)
    ends = [e for e in (end, following) if e != -1]
    return text[start:min(ends) if ends else len(text)]


def report_requirements(text=None):
    text = text or REPORT.read_text(encoding="utf-8")
    return set(re.findall(r"^\| (SR-\d\d) \|", _section(text, "3.5"), re.M))


def report_design_rows(text=None):
    text = text or REPORT.read_text(encoding="utf-8")
    rows = re.findall(r"^\| ([^|]+?)<br>", _section(text, "4.5"), re.M)
    return {row.strip() for row in rows}


def existing_tests():
    """module.Class.test_name for every test method in the backend."""
    found = set()
    for path in (ROOT / "backend").rglob("test*.py"):
        if ".venv" in path.parts:
            continue
        module = ".".join(path.relative_to(ROOT / "backend").with_suffix("").parts)
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name.startswith("test"):
                        found.add(f"{module}.{node.name}.{item.name}")
    return found


def dread(threat):
    score = sum(threat["dread"])
    return score, "High" if score >= 12 else "Medium" if score >= 8 else "Low"


def problems(model=None):
    """Every broken link, as plain sentences. Empty when the model is sound."""
    model = model or load()
    text = REPORT.read_text(encoding="utf-8")
    requirements, rows, tests = report_requirements(text), report_design_rows(text), existing_tests()
    ids = {kind: {item["id"] for item in model[kind]} for kind in ("objectives", "entry_points", "protected_resources")}
    found, seen = [], set()
    for threat in model["threats"]:
        name = threat["id"]
        if name in seen:
            found.append(f"{name} is listed twice")
        seen.add(name)
        if len(threat["dread"]) != 5 or not all(isinstance(n, int) and 1 <= n <= 3 for n in threat["dread"]):
            found.append(f"{name}: DREAD needs five scores from 1 to 3")
        if not threat["stride"] or not set(threat["stride"]) <= set(STRIDE):
            found.append(f"{name}: unknown STRIDE letter")
        found += [f"{name}: {r} is not a requirement in section 3.5" for r in threat["requirements"] if r not in requirements]
        if threat["design"] not in rows:
            found.append(f"{name}: '{threat['design']}' is not a row of section 4.5")
        found += [f"{name}: test {t} does not exist" for t in threat["tests"] if t not in tests]
        found += [f"{name}: unknown entry point {e}" for e in threat["entry"] if e not in ids["entry_points"]]
        found += [f"{name}: unknown resource {r}" for r in threat["resources"] if r not in ids["protected_resources"]]
        if threat["status"] in ("built", "partly") and not threat["tests"]:
            found.append(f"{name} is {threat['status']} but has no test")
        if threat["status"] != "built" and not threat.get("open"):
            found.append(f"{name} is {threat['status']}: say what is still open")
    used = {r for threat in model["threats"] for r in threat["requirements"]}
    # SR-24 (no known high or critical vulnerability at release) is met by scans over the whole build, not one threat
    found += [f"{r} protects against no threat in the model" for r in sorted(requirements - used - {"SR-24"})]
    return found


def coverage(model=None):
    """The paper's numbers, now and before this work."""
    model = model or load()
    text = REPORT.read_text(encoding="utf-8")
    requirements, rows, tests = report_requirements(text), report_design_rows(text), existing_tests()
    before_requirements = set(model["paper_requirements_before"])
    threats = model["threats"]

    def share(test):
        handled = [t["id"] for t in threats if test(t)]
        return {"handled": len(handled), "total": len(threats), "percent": round(100 * len(handled) / len(threats), 2), "ids": handled}

    return {
        "objectives": len(model["objectives"]),
        "threats": len(threats),
        "security_requirements": len(requirements),
        "security_requirements_before": len(before_requirements),
        "requirements": share(lambda t: any(r in requirements for r in t["requirements"])),
        "requirements_before": share(lambda t: not t.get("gap_before") and any(r in before_requirements for r in t["requirements"])),
        "design": share(lambda t: t["design"] in rows),
        "design_before": share(lambda t: t["design"] in rows - NEW_ROWS),
        "testing": share(lambda t: any(x in tests for x in t["tests"])),
        "testing_before": share(lambda t: any(x in tests and not x.startswith(NEW_TEST_MODULE) for x in t["tests"])),
        "fully_tested": share(lambda t: t["status"] == "built"),
        "by_status": {s: sum(1 for t in threats if t["status"] == s) for s in ("built", "partly", "planned")},
        "by_risk": {level: sum(1 for t in threats if dread(t)[1] == level) for level in ("High", "Medium", "Low")},
    }
