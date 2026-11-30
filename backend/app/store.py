"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3
import time

from app.seed import SEED_ROWS

# 写锁冲突时的有限重试：BEGIN IMMEDIATE 已带 10s 忙等待，
# 这里再兜一层退避重试，避免极端争用直接把 OperationalError 抛成 500。
LOCK_RETRY_ATTEMPTS = 5
LOCK_RETRY_BASE_SECONDS = 0.02


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        last_error: Exception | None = None
        for attempt in range(LOCK_RETRY_ATTEMPTS):
            try:
                with closing(self.connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    snapshots = {module: self.read(db, module)}
                    token = self.active.set((db, module, snapshots))
                    try:
                        yield
                        # INSERT OR REPLACE 兼容旧库：老数据库可能没有新增模块的行，
                        # 纯 UPDATE 会影响 0 行而静默丢数据。
                        db.execute(
                            "INSERT OR REPLACE INTO modules(records, name) VALUES(?,?)",
                            (json.dumps(snapshots[module], ensure_ascii=False), module),
                        )
                    finally:
                        self.active.reset(token)
                return
            except sqlite3.OperationalError as exc:
                last_error = exc
                if "locked" not in str(exc).lower() or attempt == LOCK_RETRY_ATTEMPTS - 1:
                    raise
                time.sleep(LOCK_RETRY_BASE_SECONDS * (2 ** attempt))
        if last_error is not None:  # pragma: no cover
            raise last_error

    @contextmanager
    def edit_many(self, modules):
        """跨模块写事务：一次性锁定多个模块，提交点统一，供停用移交等联动流程使用。

        模块名排序后加锁，保证并发事务的加锁顺序一致，避免交叉等待。
        并发的重新派遣与停用请求在此串行化，先提交者生效，后者读到最新快照后冲突失败。
        """
        names = sorted(set(modules))
        last_error: Exception | None = None
        for attempt in range(LOCK_RETRY_ATTEMPTS):
            try:
                with closing(self.connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    snapshots = {name: self.read(db, name) for name in names}
                    token = self.active.set((db, names[0], snapshots))
                    try:
                        yield snapshots
                        db.executemany(
                            "INSERT OR REPLACE INTO modules(records, name) VALUES(?,?)",
                            [
                                (json.dumps(snapshots[name], ensure_ascii=False), name)
                                for name in names
                            ],
                        )
                    finally:
                        self.active.reset(token)
                return
            except sqlite3.OperationalError as exc:
                last_error = exc
                if "locked" not in str(exc).lower() or attempt == LOCK_RETRY_ATTEMPTS - 1:
                    raise
                time.sleep(LOCK_RETRY_BASE_SECONDS * (2 ** attempt))
        if last_error is not None:  # pragma: no cover - 理论上 raise 已兜底
            raise last_error

    def transact(self, modules, operation):
        """在跨模块事务内执行领域操作；锁冲突时整体重放（读到的总是最新快照）。"""
        for attempt in range(LOCK_RETRY_ATTEMPTS):
            try:
                with self.edit_many(modules) as snapshots:  # noqa: F841
                    return operation()
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == LOCK_RETRY_ATTEMPTS - 1:
                    raise
                time.sleep(LOCK_RETRY_BASE_SECONDS * (2 ** attempt))

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, _current, snapshots = active
            if module in snapshots:
                return snapshots[module]
            # 事务未纳入的模块直接读库；写锁已持有，读到的是一致快照。
            return self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
