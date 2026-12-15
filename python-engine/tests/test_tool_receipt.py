import asyncio
import os
from pathlib import Path
from uuid import uuid4

import psycopg2
import pytest

from agent_runtime.core.tool_receipt import DispatchConflict, dispatch_key, invoke_once


@pytest.mark.skipif(not os.getenv('WORKFLOW_TEST_DSN'), reason='Requires isolated PostgreSQL')
def test_receipt_concurrency_restart_and_scope():
    schema = 'receipt_' + uuid4().hex
    dsn = os.environ['WORKFLOW_TEST_DSN']
    db = psycopg2.connect(dsn)
    db.autocommit = True
    cursor = db.cursor()
    cursor.execute('CREATE SCHEMA ' + schema)
    try:
        cursor.execute('SET search_path TO ' + schema)
        migration = Path(__file__).resolve().parents[2] / 'java-console/src/main/resources/db/migration/V30__tool_receipt.sql'
        cursor.execute(migration.read_text())
        calls = []
        key = str(uuid4())

        async def action(name, args):
            calls.append(dispatch_key.get())
            await asyncio.sleep(0.04)
            return 'receipt'

        def call(tenant=1, value=2):
            return invoke_once(tenant, key, 'test', {'value': value}, action,
                               lambda: psycopg2.connect(dsn, options='-c search_path=' + schema))

        async def concurrent():
            return await asyncio.gather(call(), call(), call())

        assert asyncio.run(concurrent()) == ['receipt'] * 3
        assert asyncio.run(call()) == 'receipt'
        with pytest.raises(DispatchConflict):
            asyncio.run(call(value=3))
        assert asyncio.run(call(tenant=2)) == 'receipt'
        assert calls == ['1:' + key, '2:' + key]
    finally:
        cursor.execute('DROP SCHEMA ' + schema + ' CASCADE')
        db.close()
