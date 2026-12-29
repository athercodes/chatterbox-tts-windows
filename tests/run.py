"""Runs the fast tests in a few parallel processes. Each test uses its own temporary folder.

python tests/run.py
"""
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))


def names(suite):
    for item in suite:
        yield from names(item) if isinstance(item, unittest.TestSuite) else [item.id()]


def run(group):
    try:
        result = subprocess.run([sys.executable, "-m", "unittest", *group], cwd=APP, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120)
        return result.returncode, result.stderr
    except subprocess.TimeoutExpired as error:
        return 1, f"TOOK TOO LONG: {group}\n{error.stderr}"


if __name__ == "__main__":
    found = list(names(unittest.defaultTestLoader.discover(str(APP / "tests"), top_level_dir=str(APP))))
    groups = [found[n::4] for n in range(4)]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, groups))
    for code, text in results:
        if code:
            print(text)
            (APP / "data").mkdir(exist_ok=True)
            with open(APP / "data" / "test-failures.log", "a", encoding="utf-8") as log:
                log.write(text + "\n")
    print(f"{len(found)} tests:", "FAILED" if any(code for code, _ in results) else "all passed")
    sys.exit(any(code for code, _ in results))
