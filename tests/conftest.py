from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

os.environ.setdefault("INSIGHTMESH_DENSE", "off")  # tests never download embedding models

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory) -> Path:
    """A fresh, seeded copy of the demo data, shared by the whole test session."""
    from insightmesh.seed import seed

    d = tmp_path_factory.mktemp("data")
    shutil.copytree(ROOT / "data" / "docs", d / "docs")
    seed(d, force=True)
    os.environ["INSIGHTMESH_DATA_DIR"] = str(d)
    return d
