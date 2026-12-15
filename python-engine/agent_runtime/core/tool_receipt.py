import asyncio
import hashlib
import json
import os
from contextlib import closing
from contextvars import ContextVar
from uuid import UUID

import psycopg2


# External adapters forward this value to their own idempotency protocol.
dispatch_key = ContextVar('dispatch_key', default=None)


class DispatchConflict(Exception):
    pass


def connect():
    return psycopg2.connect(host=os.getenv('DB_HOST', 'localhost'), port=int(os.getenv('DB_PORT', '5432')),
                            dbname=os.getenv('DB_NAME', 'agenthub'), user=os.getenv('DB_USER', 'agenthub'),
                            password=os.getenv('DB_PASSWORD', 'agenthub123'), connect_timeout=5)


def claim(tenant, key, digest, factory):
    with closing(factory()) as db, db, db.cursor() as cursor:
        cursor.execute('INSERT INTO workflow_tool_receipt(tenant_id,dispatch_id,fingerprint) VALUES (%s,%s,%s) '
                       'ON CONFLICT DO NOTHING', (tenant, key, digest))


async def invoke_once(tenant, key, name, args, execute, factory=connect):
    key = str(UUID(key))
    encoded = json.dumps([name, args], sort_keys=True, allow_nan=False, separators=(',', ':'))
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    await asyncio.to_thread(claim, tenant, key, digest, factory)
    db = await asyncio.to_thread(factory)
    token = dispatch_key.set(f'{tenant}:{key}')
    try:
        with db.cursor() as cursor:
            await asyncio.to_thread(cursor.execute, "SET LOCAL lock_timeout = '3s'")
            # A transaction lock serializes duplicates across runtime processes, including after reconnect.
            await asyncio.to_thread(cursor.execute, 'SELECT fingerprint,result FROM workflow_tool_receipt '
                                    'WHERE tenant_id=%s AND dispatch_id=%s FOR UPDATE', (tenant, key))
            fingerprint, result = cursor.fetchone()
            if fingerprint != digest:
                raise DispatchConflict()
            if result is None:
                result = await execute(name, args)
                if not result.startswith('Error:'):
                    await asyncio.to_thread(cursor.execute, 'UPDATE workflow_tool_receipt SET result=%s '
                                            'WHERE tenant_id=%s AND dispatch_id=%s', (result, tenant, key))
            await asyncio.to_thread(db.commit)
            return result
    finally:
        dispatch_key.reset(token)
        db.close()
