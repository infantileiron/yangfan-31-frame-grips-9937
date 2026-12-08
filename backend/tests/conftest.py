"""测试夹具：用文件型 SQLite 与假 Redis 替换生产依赖。

在任何 ``src.*`` 业务模块导入前就固定 ``DATABASE_URL``，使
``src.config.settings`` 模块级创建的 engine 直接指向测试库，
保证 FastAPI app 的 lifespan 迁移与所有服务共用同一个库。
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="workbench-test-"))
_TEST_DB_PATH = _TEST_DB_DIR / "workbench-test.db"

# 必须在导入 src.config.settings 之前设置。
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH}"
os.environ.setdefault("REDIS_URL", "redis://localhost:6399/0")
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-0123"
os.environ["JWT_ISSUER"] = "yangfan-31-frame-grips-test"
os.environ["ARTIFACTS_DIR"] = str(_TEST_DB_DIR / "artifacts")
Path(os.environ["ARTIFACTS_DIR"]).mkdir(parents=True, exist_ok=True)


class FakeRedis:
    def __init__(self, *args, **kwargs):
        self.items = {}

    def ping(self):
        return True

    def pipeline(self):
        outer = self

        class _Pipe:
            def lpush(self, key, value):
                outer.items.setdefault(key, []).insert(0, value)
                return self

            def ltrim(self, key, start, end):
                outer.items[key] = outer.items[key][: end + 1]
                return self

            def execute(self):
                return []

        return _Pipe()

    def brpop(self, key, timeout=0):
        return None


@pytest.fixture(scope="session", autouse=True)
def isolated_settings():
    import src.config.settings as settings

    settings.redis = FakeRedis()

    # 文件型 SQLite：每个线程拿到独立连接，配合库级写锁与 busy timeout，
    # 连接模型与生产 PostgreSQL 一致，并发分派测试反映真实锁竞争与重试。
    from migrations.bootstrap import migrate

    migrate(settings.engine)
    yield settings
    settings.engine.dispose()


@pytest.fixture(autouse=True)
def clean_business_tables(isolated_settings):
    """每个测试前后清空业务表，保证文件型 SQLite 下用例相互隔离。"""
    from src.config.settings import Session
    from src.models.account import Account
    from src.models.audit import Event
    from src.models.dataset import Dataset
    from src.models.dispatch import DispatchAssignment
    from src.models.run import Run

    def _wipe(db):
        db.query(DispatchAssignment).delete()
        db.query(Event).delete()
        db.query(Run).delete()
        # 数据集与账号按需重建，清掉避免唯一约束干扰。
        db.query(Dataset).delete()
        db.query(Account).delete()

    with Session.begin() as db:
        _wipe(db)
    yield
    with Session.begin() as db:
        _wipe(db)
