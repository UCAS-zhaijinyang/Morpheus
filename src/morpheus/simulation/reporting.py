"""Run a tiny, side-effect-free billing contract against a specific repository revision."""

import ast
import hashlib
import re

from morpheus.world.arrivals import BILLING_ARCHIVE, BILLING_SAMPLES
from .storage import digest, require, state


def validate(spec, teams):
    require(
        isinstance(spec, dict)
        and set(spec) == {"team", "current", "history", "source"}
        and isinstance(spec["team"], str)
        and spec["team"] in teams
        and type(spec["current"]) is int
        and spec["current"] > 0
        and isinstance(spec["history"], list)
        and all(type(x) is int and x > 0 for x in spec["history"])
        and any(x != spec["current"] for x in spec["history"])
        and isinstance(spec["source"], str),
        "invalid reporting contract",
    )
    _program(spec["source"])


def contract(spec):
    return [
        "报表接口与回归样本 · service.py",
        "report_period() 返回当前默认账期。statement_period(original_period=None) "
        f"在未指定原账期时返回第 {spec['current']} 期。已入账样本的原账期为 "
        f"{spec['history']}，分别保留原值。仓库支持在指定提交上验证这两项接口，"
        "验证范围限于纯函数的整数返回、条件判断和默认账期引用。结果不代表已合并或部署。",
    ]


def _program(source):
    """Only two non-recursive integer functions. No imports, builtins, attributes or loops."""
    require(len(source.encode()) <= 8192, "unsupported source size")
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError, ValueError, OverflowError) as exc:
        raise ValueError("invalid Python source") from exc
    functions = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            continue
        require(
            isinstance(node, ast.FunctionDef)
            and not node.decorator_list
            and not getattr(node, "type_params", ())
            and node.name not in functions,
            "expected two plain functions",
        )
        functions[node.name] = node
    require(set(functions) == {"report_period", "statement_period"}, "missing or extra function")
    for name, fn in functions.items():
        args = fn.args
        expected = ["original_period"] if name == "statement_period" else []
        require(
            not (args.posonlyargs or args.vararg or args.kwarg or args.kwonlyargs)
            and [arg.arg for arg in args.args] == expected
            and len(args.defaults) == len(expected)
            and all(isinstance(x, ast.Constant) and x.value is None for x in args.defaults),
            "reporting signature changed",
        )
        for annotation in [fn.returns, *(a.annotation for a in args.args)]:
            require(
                annotation is None or isinstance(annotation, ast.Name) and annotation.id == "int",
                "unsupported type annotation",
            )
        fn.returns = None
        for arg in args.args:
            arg.annotation = None
        for child in ast.walk(fn):
            if child is fn:
                continue
            if isinstance(child, ast.Call):
                require(
                    name == "statement_period"
                    and isinstance(child.func, ast.Name)
                    and child.func.id == "report_period"
                    and not child.args
                    and not child.keywords,
                    "unsupported call",
                )
            elif isinstance(child, ast.Name):
                require(child.id in [*expected, "report_period"], "unsupported identifier")
            elif isinstance(child, ast.Constant):
                require(
                    child.value is None or type(child.value) in (int, str), "unsupported constant"
                )
            else:
                require(
                    isinstance(
                        child,
                        (
                            ast.arguments,
                            ast.arg,
                            ast.Return,
                            ast.If,
                            ast.IfExp,
                            ast.Compare,
                            ast.Is,
                            ast.IsNot,
                            ast.Eq,
                            ast.NotEq,
                            ast.Load,
                            ast.BoolOp,
                            ast.And,
                            ast.Or,
                            ast.Expr,
                            ast.Pass,
                        ),
                    ),
                    "unsupported Python operation",
                )
    # Compile only the checked definitions, never the raw module or top-level expressions.
    checked = ast.Module(body=list(functions.values()), type_ignores=[])
    namespace = {"__builtins__": {}}
    exec(compile(checked, "service.py", "exec", dont_inherit=True), namespace)
    return namespace


def _preview(statement_period):
    """Render just the period field from the actual statement function, outside UAT."""
    rows = []
    for name, original, expected in BILLING_SAMPLES:
        value = statement_period() if original is None else statement_period(original)
        actual = value if type(value) is int else None
        rows.append(
            dict(
                sample=name,
                original=original,
                expected=expected,
                actual=actual,
                display=f"第 {actual} 期" if actual is not None else None,
                passed=actual == expected,
            )
        )
    return rows


def run_checks(spec, code, *, archive=None):
    content = code["content"].encode("utf-8")
    commit, blob = code["commit"], code["blob"]
    require(
        re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit)
        and len(commit) == len(blob)
        and code["path"] == "service.py"
        and hashlib.new(
            "sha1" if len(blob) == 40 else "sha256",
            b"blob " + str(len(content)).encode() + b"\0" + content,
        ).hexdigest()
        == blob,
        "unverified report source",
    )
    cases = [("report_period", [], spec["current"]), ("statement_period", [], spec["current"])]
    cases += [("statement_period", [old], old) for old in spec["history"]]
    receipt = dict(commit=commit, blob=blob, contract=digest(cases), checks=[])
    if archive:
        receipt.update(
            function_contract=receipt["contract"],
            contract=digest([receipt["contract"], "billing-preview-v1", archive, BILLING_SAMPLES]),
            preview=dict(
                environment="isolated-period-preview-v1",
                archive=archive,
                batch="AC17-B02",
                dataset="billing-02",
                samples=[],
            ),
        )
    try:
        module = _program(code["content"])
    except (ValueError, SyntaxError, RecursionError, OverflowError) as exc:
        return dict(receipt, status="unsupported", reason=str(exc)[:160])
    for target, args, expected in cases:
        result = module[target](*args)
        valid = type(result) is int
        receipt["checks"].append(
            dict(
                function=target,
                args=args,
                expected=expected,
                actual=result if valid else None,
                passed=valid and result == expected,
            )
        )
    samples = []
    if archive:
        samples = receipt["preview"]["samples"] = _preview(module["statement_period"])
    passed = all(t["passed"] for t in receipt["checks"] + samples)
    return dict(receipt, status="passed" if passed else "failed")


class Reporting:
    name = "Gitea"

    def __init__(self, db, spec, repo):
        self.db, self.spec, self.repo = db, spec, repo
        self.sample_checks_from = None

    def _archive(self, uid):
        if self.sample_checks_from is None or state(self.db)["day"] < self.sample_checks_from:
            return None
        team, key, source, title, body = BILLING_ARCHIVE
        if self.spec["team"] != team or self.spec["current"] != 2 or self.spec["history"] != [1, 2]:
            return None
        # Check the latest published edition first. A missing grant must not revive an old one.
        row = self.db.execute(
            """SELECT p.ref,p.source,m.title,m.content,EXISTS(
                    SELECT 1 FROM accessible a WHERE a.employee=? AND a.ref=p.ref)
               FROM business_publication p JOIN material m USING(ref)
               WHERE p.team=? AND p.stream=? AND p.day<=?
               ORDER BY p.day DESC,p.turn DESC LIMIT 1""",
            (uid, team, "calendar/" + key, state(self.db)["day"]),
        ).fetchone()
        if row and row[1:] == (source, title, body, 1):
            return row[0]
        return None

    def tools(self, uid):
        def authorized():
            return self.db.execute(
                """SELECT 1 FROM account JOIN group_member USING(uid)
             WHERE uid=? AND team=? AND service='Gitea'""",
                (uid, self.spec["team"]),
            ).fetchone()

        if not authorized():
            return []
        fetch = next(f for f in self.repo.tools(uid) if f.__name__ == "read_code")

        def test_report(ref: str):
            """Run default and historical billing regression checks at main or a full Gitea commit ID. Checks do not merge or deploy code."""
            if not authorized():
                raise PermissionError
            code = fetch(ref=ref)
            if "error" in code:
                return code
            if ref != "main" and code["commit"] != ref:
                return {"error": "Wrong repository revision"}
            return run_checks(self.spec, code, archive=self._archive(uid))

        if self._archive(uid):
            test_report.__doc__ += (
                " Includes an isolated billing-02 period preview for N17, H09 and H10."
                " It does not run UAT-B or establish a link to its original image."
            )
        return [test_report]


def summary(events):
    """A successful tool invocation can still report a failed or unsupported change."""
    checks = []
    reviews = []
    for event in events:
        for row in event.get("job", {}).get("records", []):
            if not row["ok"]:
                continue
            result = row["result"]
            if row["tool"] == "test_report":
                checks.append(
                    dict(
                        delegation=row["delegation_id"],
                        employee=row["employee"],
                        ref=row["args"]["ref"],
                        **result,
                    )
                )
            elif row["tool"] == "review_pull":
                reviews.append(result)
    return dict(
        checks=checks,
        reviews=reviews,
        passed_commits=sorted({check["commit"] for check in checks if check["status"] == "passed"}),
    )
