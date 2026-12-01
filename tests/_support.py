from pathlib import Path
from shutil import rmtree
from uuid import uuid4


def temporary_workspace(test_case):
    # Use the workspace's inherited permissions for sandboxed Windows test runs.
    parent = Path(__file__).resolve().parent
    path = parent / f".member2-{uuid4().hex}"
    path.mkdir()
    test_case.addCleanup(rmtree, path)
    return path
