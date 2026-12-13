"""Authorised integrations with the (sandbox) production service.

Read paths: logs, read-only SQL, service API, config, source code, test runner.
Write paths: only throw-away workspace copies. The deployed copy (`prod_path`) is written solely by
`merge()`, which the platform calls after an engineer approves a pull request.
"""
import difflib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "data", "logs")
TEST_LINE = re.compile(r"^(test\w+) \(([\w\.]+)\)\s*\.\.\.\s*(ok|FAIL|ERROR|skipped.*)$")


class IntegrationError(Exception):
    pass


def _inside(root, rel):
    root = Path(root).resolve()
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        raise IntegrationError(f"path escapes the allowed root: {rel}")
    return target


class Sandbox:
    def __init__(self, settings):
        self.settings = settings
        self.src = Path(settings.sandbox_src)
        self.prod = Path(settings.prod_path)
        self.ws_root = Path(settings.workspaces)

    # ---- lifecycle -------------------------------------------------------------------------
    def ensure_prod(self, reset=False):
        if reset and self.prod.exists():
            shutil.rmtree(self.prod)
        if reset and self.ws_root.exists():
            shutil.rmtree(self.ws_root, ignore_errors=True)
        if not self.prod.exists():
            shutil.copytree(self.src, self.prod, ignore=IGNORE)
        if not (self.prod / "data" / "collections.db").exists():
            subprocess.run([sys.executable, "seed.py", "--db", str(self.prod / "data" / "collections.db"),
                            "--logs", str(self.prod / "logs" / "app.log")],
                           cwd=self.prod, check=True, capture_output=True, timeout=120)

    @property
    def db_path(self):
        return self.prod / "data" / "collections.db"

    # ---- read-only integrations --------------------------------------------------------------
    def read_logs(self, pattern, level=None, limit=40):
        regex = re.compile(pattern, re.I)
        lines = (self.prod / "logs" / "app.log").read_text(encoding="utf-8").splitlines()
        hits = [l for l in lines if regex.search(l) and (not level or f" {level.upper()} " in l)]
        return {"total_matches": len(hits), "lines": hits[-limit:]}

    def query(self, sql, params=None, max_rows=200):
        statement = sql.strip().rstrip(";")
        if ";" in statement:
            raise IntegrationError("only a single statement is allowed")
        if not re.match(r"^(select|with)\b", statement, re.I):
            raise IntegrationError("read-only access: only SELECT queries are permitted")
        uri = f"file:{self.db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(statement, params or {}).fetchmany(max_rows + 1)
        except sqlite3.Error as exc:
            raise IntegrationError(f"query failed: {exc}") from exc
        finally:
            conn.close()
        return {"rows": [dict(r) for r in rows[:max_rows]], "truncated": len(rows) > max_rows}

    def call_api(self, endpoint, params):
        proc = subprocess.run([sys.executable, "-m", "app.api", endpoint, json.dumps(params or {})],
                              cwd=self.prod, capture_output=True, text=True,
                              timeout=self.settings.tool_timeout_s,
                              env={**os.environ, "COLLECTIONS_DB": str(self.db_path)})
        if proc.returncode != 0:
            raise IntegrationError(proc.stderr[-800:])
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        if not payload["ok"]:
            raise IntegrationError(payload["error"])
        return payload["result"]

    def read_config(self, rel):
        path = _inside(self.prod / "config", Path(rel).name if rel.startswith("config/") else rel)
        if not path.exists():
            raise IntegrationError(f"no such config: {rel}")
        text = path.read_text(encoding="utf-8")
        try:
            return {"path": rel, "content": json.loads(text)}
        except ValueError:
            return {"path": rel, "content": text}

    def read_file(self, rel, workspace=None):
        root = Path(workspace) if workspace else self.prod
        path = _inside(root, rel)
        if not path.is_file() or path.suffix not in {".py", ".json", ".md", ".txt"}:
            raise IntegrationError(f"cannot read {rel}")
        return {"path": rel, "content": path.read_text(encoding="utf-8")}

    def search_code(self, pattern, limit=30):
        regex = re.compile(pattern, re.I)
        out = []
        for path in sorted(self.prod.rglob("*")):
            if path.suffix not in {".py", ".json"} or any(p in path.parts for p in ("data", "logs", "__pycache__")):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if regex.search(line):
                    out.append(f"{path.relative_to(self.prod).as_posix()}:{n}: {line.strip()}")
        return {"matches": out[:limit], "total": len(out)}

    def run_tests(self, workspace=None, pattern=None):
        root = Path(workspace) if workspace else self.prod
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"]
        if pattern:
            cmd += ["-p", f"{pattern}.py" if not pattern.endswith(".py") else pattern]
        try:
            proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                                  timeout=self.settings.tool_timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise IntegrationError("test run timed out") from exc
        output = proc.stderr + proc.stdout
        results = {}
        for line in output.splitlines():
            m = TEST_LINE.match(line.strip())
            if m:
                results[m[1]] = "ok" if m[3] == "ok" else ("skipped" if m[3].startswith("skipped") else m[3])
        failed = sorted(name for name, status in results.items() if status in ("FAIL", "ERROR"))
        details = []
        for block in re.split(r"\n=+\n", output):
            if block.startswith(("FAIL:", "ERROR:")):
                details.append(block.strip()[:600])
        return {"passed": proc.returncode == 0, "ran": len(results), "failed": failed,
                "failure_details": details[:5], "where": "workspace" if workspace else "production"}

    # ---- isolated write path ------------------------------------------------------------------
    def create_workspace(self, case_id, attempt):
        ws = self.ws_root / case_id / f"attempt-{attempt}"
        if ws.exists():
            shutil.rmtree(ws)
        shutil.copytree(self.prod, ws, ignore=IGNORE)
        return ws

    def apply_edit(self, workspace, rel, old, new):
        path = _inside(workspace, rel)
        if not path.is_file():
            raise IntegrationError(f"no such file in workspace: {rel}")
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count != 1:
            raise IntegrationError(f"edit must match exactly once; matched {count} times")
        path.write_text(text.replace(old, new), encoding="utf-8")
        return self.diff(workspace, rel)

    def diff(self, workspace, rel):
        before = (self.prod / rel).read_text(encoding="utf-8").splitlines(keepends=True)
        after = _inside(workspace, rel).read_text(encoding="utf-8").splitlines(keepends=True)
        return "".join(difflib.unified_diff(before, after, f"a/{rel}", f"b/{rel}"))

    def merge(self, workspace, files):
        """Copy reviewed files into the deployed copy. Called only for engineer-approved PRs."""
        for rel in files:
            target = _inside(self.prod, rel)
            shutil.copyfile(_inside(workspace, rel), target)
        return files
