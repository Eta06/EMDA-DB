"""Additive public API checks against the 0.8 surface and candidate additions.

The checked-in fixture needs no Git history, credentials or network. Node's
Function.length counts parameters before the first default, not all arguments.
"""
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sdk/python"))
import emda_db as sdk

FIXTURE = Path(__file__).with_name("fixtures") / "sdk_api_v08.json"
NODE = os.environ.get("NODE") or shutil.which("node")


def signature(function, *, method=False):
    params = list(inspect.signature(function).parameters.values())
    if method:
        params = params[1:]  # the receiver is bound by Python
    result = {}
    for param in params:
        group = param.kind.name.lower()
        result.setdefault(group, []).append(param.name)
        if param.default is not param.empty:
            result.setdefault("defaults", {})[param.name] = repr(param.default)
    return result


def python_api(module):
    constants, calls = {}, {}
    for name, obj in inspect.getmembers(module):
        if name.startswith("_"):
            continue
        if name.isupper() and isinstance(obj, int):
            constants[name] = obj
        if getattr(obj, "__module__", None) != module.__name__:
            continue
        if inspect.isfunction(obj):
            calls[name] = signature(obj)
        elif inspect.isclass(obj):
            calls[name] = signature(obj.__init__, method=True)
            for method, fn in inspect.getmembers(obj, inspect.isfunction):
                if not method.startswith("_") or method in ("__enter__", "__exit__"):
                    calls[f"{name}.{method}"] = signature(fn, method=True)
    return {"constants": constants, "calls": calls}


NODE_API = r"""
const sdk = await import(process.argv[1]);
const constants = {}, calls = {}, classes = [];
for (const [name, value] of Object.entries(sdk)) {
  if (typeof value !== 'function') {
    if (typeof value === 'number') constants[name] = value;
    continue;
  }
  calls[name] = value.length;
  if (!/^class\b/.test(Function.prototype.toString.call(value))) continue;
  classes.push(name);
  // Include the operation methods shared by Client and Session.
  for (let p = value.prototype; p && p !== Object.prototype && p !== Error.prototype;
       p = Object.getPrototypeOf(p)) {
    for (const key of Object.getOwnPropertyNames(p)) {
      if (key === 'constructor') continue;
      const method = Object.getOwnPropertyDescriptor(p, key).value;
      calls[name + '.' + key] ??= typeof method === 'function' ? method.length : -1;
    }
  }
}
console.log(JSON.stringify({constants, classes, calls}));
"""


def node_api(url):
    return json.loads(subprocess.check_output(
        [NODE, "--input-type=module", "-e", NODE_API, url], timeout=15))


def compatible(old, new):
    # Positional calls must keep their indexes. Keyword-only ordering is free.
    for kind in ("positional_only", "positional_or_keyword"):
        previous = old.get(kind, [])
        if new.get(kind, [])[:len(previous)] != previous:
            return False
    # Adding a positional-only default shifts all subsequent positional
    # arguments, even when each parameter group separately retains its prefix.
    if (old.get("positional_or_keyword") or old.get("var_positional")) and (
        old.get("positional_only", []) != new.get("positional_only", [])
    ):
        return False
    if old.get("var_positional") and (
        old.get("positional_or_keyword", []) != new.get("positional_or_keyword", [])
    ):
        return False
    for kind in ("var_positional", "var_keyword"):
        if old.get(kind) and not new.get(kind):
            return False
    for kind in ("positional_only", "positional_or_keyword", "keyword_only"):
        previous = set(old.get(kind, []))
        current = set(new.get(kind, []))
        if not previous <= current or not current - previous <= new.get("defaults", {}).keys():
            return False
        for name in previous:
            if old.get("defaults", {}).get(name) != new.get("defaults", {}).get(name):
                return False
    return True


class ApiContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.additions = json.loads(FIXTURE.with_name("sdk_api_rc.json").read_text(encoding="utf-8"))

    def test_python(self):
        old, new = self.baseline["python"], python_api(sdk)
        self.assertLessEqual(old["constants"].items(), new["constants"].items())
        self.assertLessEqual(old["calls"].keys(), new["calls"].keys())
        for name, previous in [*old["calls"].items(), *self.additions["python"].items()]:
            with self.subTest(call=name):
                current = new["calls"][name]
                self.assertTrue(compatible(previous, current), f"{previous} changed to {current}")

    @unittest.skipUnless(NODE, "set NODE or install Node.js to test the Node SDK")
    def test_node(self):
        old = self.baseline["node"]
        new = node_api((ROOT / "sdk/node/index.js").as_uri())
        self.assertLessEqual(set(old["classes"]), set(new["classes"]))
        for field in ("constants", "calls"):
            self.assertFalse(old[field].items() - new[field].items(),
                             f"missing or changed Node {field}")

        self.assertLessEqual(self.additions["node"].items(), new["calls"].items())

    def test_signature_rules(self):
        self.assertFalse(compatible(signature(lambda key=None: None),
                                    signature(lambda extra=None, /, key=None: None)))
        self.assertFalse(compatible(signature(lambda *args: None),
                                    signature(lambda first=None, *args: None)))
        old = signature(lambda key, value, *, limit=64: None)
        self.assertTrue(compatible(old, signature(lambda key, value, extra=None, *, opt=0, limit=64: None)))
        for changed in (lambda value, key, *, limit=64: None,
                        lambda key, value, *, limit=32: None,
                        lambda key, value, *, limit=64, required: None,
                        lambda key, *, value, limit=64: None,
                        lambda key, value: None):
            self.assertFalse(compatible(old, signature(changed)))
