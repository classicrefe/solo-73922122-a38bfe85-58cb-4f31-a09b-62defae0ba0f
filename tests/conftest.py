"""pytest 公共夹具：每个用例使用独立临时 SQLite 文件。"""
import os
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("LOST_AND_FOUND_DB", str(db_file))
    # 延迟导入，确保 db.DEFAULT_DB_PATH 读取到被改写后的环境变量
    import importlib

    from app import db as db_mod
    importlib.reload(db_mod)
    from app import main as main_mod
    importlib.reload(main_mod)
    main_mod.db = db_mod

    with TestClient(main_mod.app) as c:
        yield c, db_file
