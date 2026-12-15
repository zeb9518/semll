"""Bounded, atomic Redis stream cleanup; never acknowledge work on a worker's behalf."""

import asyncio
import json
import logging
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

# Each invocation inspects at most 200 records. Check all groups and delete in
# the same Redis script so a group reset/claim cannot race the eligibility check.
# XDELEX ACKED adds Redis's own protection; unsupported Redis fails closed.
BATCH_SCRIPT = """
local key = KEYS[1]
if redis.call('EXISTS', key) == 0 then return {'', 0, 0} end
local groups = redis.call('XINFO', 'GROUPS', key)
local required = false
local parsed = {}
for _, g in ipairs(groups) do
    local item = {}
    for i = 1, #g, 2 do item[g[i]] = g[i+1] end
    if item['name'] == ARGV[4] then required = true end
    table.insert(parsed, item)
end
if not required or #parsed > 32 then return {'', 0, 0} end
local function less(a, b)
    local am, as = string.match(a, '(%d+)%-(%d+)')
    local bm, bs = string.match(b, '(%d+)%-(%d+)')
    if #am ~= #bm then return #am < #bm end
    if am ~= bm then return am < bm end
    if #as ~= #bs then return #as < #bs end
    return as < bs
end
local entries = redis.call('XRANGE', key, ARGV[1], ARGV[2], 'COUNT', 200)
local eligible = {}
for _, entry in ipairs(entries) do
    local id = entry[1]
    local safe = true
    for _, g in ipairs(parsed) do
        if less(g['last-delivered-id'], id) then safe = false; break end
        if #redis.call('XPENDING', key, g['name'], id, id, 1) > 0 then
            safe = false; break
        end
    end
    if safe then table.insert(eligible, id) end
end
local count = #eligible
if ARGV[3] == 'delete' and count > 0 then
    local results = redis.call('XDELEX', key, 'ACKED', 'IDS', count, unpack(eligible))
    count = 0
    for _, result in ipairs(results) do if result == 1 then count = count + 1 end end
end
local cursor = ''
if #entries == 200 then cursor = '(' .. entries[#entries][1] end
return {cursor, count, #entries}
"""


class QueueRetention:
    def __init__(self, redis, stream, group):
        self.redis = redis
        self.stream = stream
        self.group = group
        self.result_key = f"{stream}:retention:last"

    @classmethod
    def from_settings(cls, settings):
        client = (
            Redis.from_url(
                settings.redis_url.get_secret_value(),
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=10,
            )
            if settings.redis_url
            else None
        )
        return cls(client, settings.stream_name, settings.stream_group)

    def client(self):
        if self.redis is None:
            raise RedisError("Redis not configured")
        return self.redis

    async def close(self):
        if self.redis:
            await self.redis.aclose()

    async def storage(self):
        redis = self.client()
        exists = await redis.exists(self.stream)
        groups = await redis.xinfo_groups(self.stream) if exists else []
        memory = await redis.info("memory")
        persistence = await redis.info("persistence")
        last = await redis.get(self.result_key)
        return {
            "stream_bytes": await redis.memory_usage(self.stream) or 0,
            "dead_letter_bytes": await redis.memory_usage(f"{self.stream}:dead") or 0,
            "redis_memory_bytes": memory.get("used_memory"),
            "aof_bytes": persistence.get("aof_current_size"),
            "entries": await redis.xlen(self.stream),
            "dead_letter_entries": await redis.xlen(f"{self.stream}:dead"),
            "groups": [
                {"name": g["name"], "pending": g["pending"], "lag": g.get("lag")} for g in groups
            ],
            "cleanup_available": any(g["name"] == self.group for g in groups) and len(groups) <= 32,
            "last_cleanup": json.loads(last) if last else None,
            "measured_at": datetime.now(UTC).isoformat(),
        }

    async def scan(self, filters, days, *, delete=False, now=None):
        if days not in (7, 15):
            raise ValueError("Invalid retention days")
        now = now or datetime.now(UTC)
        cutoff = now - timedelta(days=days)
        lower = 0
        upper = int(cutoff.timestamp() * 1000)
        if filters.start_date:
            zone = ZoneInfo("Asia/Shanghai")
            lower = max(
                0, int(datetime.combine(filters.start_date, time.min, zone).timestamp() * 1000)
            )
            upper = min(
                upper,
                int(
                    datetime.combine(
                        filters.end_date + timedelta(days=1), time.min, zone
                    ).timestamp()
                    * 1000
                ),
            )
        count, inspected = 0, 0
        cursor = f"{lower}-0"
        if upper > lower:
            while cursor:
                cursor, batch_count, batch_scanned = await self.client().eval(
                    BATCH_SCRIPT,
                    1,
                    self.stream,
                    cursor,
                    f"({upper}-0",
                    "delete" if delete else "preview",
                    self.group,
                )
                count += batch_count
                inspected += batch_scanned
                await asyncio.sleep(0)
        result = {
            "count": count,
            "inspected": inspected,
            "retention_days": days,
            "cutoff": cutoff.isoformat(),
            "generated_at": now.isoformat(),
        }
        if delete:
            await self.client().set(self.result_key, json.dumps(result))
        return result

    async def run(self, retention):
        from smell.retention import CleanupFilter

        while True:
            try:
                prefs = await retention.preferences()
                if prefs["auto_cleanup"]:
                    last = await self.client().get(self.result_key)
                    last_at = (
                        datetime.fromisoformat(json.loads(last)["generated_at"]) if last else None
                    )
                    if last_at is None or datetime.now(UTC) >= last_at + timedelta(days=1):
                        await self.scan(CleanupFilter(), prefs["retention_days"], delete=True)
            except Exception:
                logger.warning("Queue cleanup unavailable; will retry in one minute.")
            await asyncio.sleep(60)
