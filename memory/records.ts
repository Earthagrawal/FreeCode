// V3's MCP-only projection over T3's append-only thread stream.
import { randomUUID } from "node:crypto";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as SqlClient from "effect/sql/SqlClient";
import { CommandId, EventId } from "@t3tools/contracts/baseSchemas";
import type { OrchestrationV2AppThread } from "@t3tools/contracts/orchestrationV2";
import { messageSearchTokens } from "@t3tools/shared/paletteSearch";
import { findThreadSearchOccurrences } from "@t3tools/shared/threadSearch";
import { truncate } from "@t3tools/shared/String";
import { EventStoreV2 } from "./upstream/t3code/apps/server/src/orchestration-v2/EventStore.ts";

type Row = { sequence: number; occurred_at: string; payload_json: string };
type Entry = {
  id: number; at: string; kind: string; status: string; text?: string; path?: string;
  operation?: string; tool?: string; revision?: string; supersedes?: number;
  source: string; evidence?: number; chunks?: string[]; fingerprint?: string; summary?: boolean;
};
function decode(row: Row): Entry {
  return { ...JSON.parse(row.payload_json), id: row.sequence, at: row.occurred_at };
}
function visible({ fingerprint, chunks, ...entry }: Entry) {
  return chunks ? { ...entry, outputChunks: chunks.length } : entry;
}
function reduce(active: Map<number, Entry>, item: Entry) {
  if (item.kind === "checkpoint") return;
  if (item.supersedes) active.delete(item.supersedes);
  if (item.kind === "operation") {
    for (const row of active.values()) {
      if (row.kind === "operation" && row.operation === item.operation) active.delete(row.id);
    }
    if (item.status === "ok") {
      if (!["create_file", "edit_file"].includes(item.tool!)) return;
      const changes = [...active.values()].filter(r => r.kind === "operation" && r.status === "ok");
      if (changes.length >= 8) active.delete(changes[0].id);
    }
    if (item.status === "acknowledged") return;
  } else if (["goal", "next_step"].includes(item.kind) && item.status === "active") {
    for (const row of active.values()) if (row.kind === item.kind) active.delete(row.id);
  }
  if (item.status !== "resolved") active.set(item.id, item);
}

export const memoryRequest = Effect.fn("Unigravity.memory")(function* (
  thread: OrchestrationV2AppThread, request: Record<string, any>,
) {
  const store = yield* EventStoreV2;
  const sql = yield* SqlClient.SqlClient;
  const { action, input = {}, record } = request;
  const scope = sql`stream_id = ${thread.id} AND event_type = 'memory.recorded'`;
  const [checkpoint] = yield* sql<Row>`SELECT sequence, occurred_at, payload_json FROM orchestration_events
    WHERE ${scope} AND json_extract(payload_json, '$.kind') = 'checkpoint' ORDER BY sequence DESC LIMIT 1`;
  const snapshot = checkpoint && JSON.parse(checkpoint.payload_json);
  // Checkpoints store references, never summaries of previous summaries.
  const active = new Map<number, Entry>();
  if (snapshot) {
    if (snapshot.through >= checkpoint.sequence) throw new Error("Invalid checkpoint");
    const baseline = yield* sql<Row>`SELECT sequence, occurred_at, payload_json FROM orchestration_events
      WHERE ${scope} AND sequence IN (SELECT value FROM json_each(${JSON.stringify(snapshot.active)}))
        AND sequence <= ${snapshot.through} ORDER BY sequence`;
    if (baseline.length !== snapshot.active.length) throw new Error("Missing checkpoint evidence");
    for (const row of baseline) active.set(row.sequence, decode(row));
  }
  const delta = yield* sql<Row>`SELECT sequence, occurred_at, payload_json FROM orchestration_events
    WHERE ${scope} AND sequence > ${checkpoint?.sequence ?? 0} ORDER BY sequence`;
  for (const row of delta) reduce(active, decode(row));

  const pending = () => [...active.values()].filter(r => r.kind === "operation" && ["pending", "uncertain"].includes(r.status));
  const reply = (data: object = {}) => ({
    sessionId: thread.id, projectId: thread.projectId,
    context: {}, // Older running hosts still unpack this field when loading a rebuilt bundle.
    reconcile: record?.path && pending().find(r => r.path?.toLowerCase() === record.path.toLowerCase())?.operation,
    ...data,
  });
  const append = Effect.fnUntraced(function* (payload: Record<string, any>) {
    const now = yield* DateTime.now;
    const [stored] = yield* store.append({
      ...(payload.operation ? { commandId: CommandId.make("mcp:" + payload.operation) } : {}),
      events: [{ id: EventId.make(randomUUID()), type: "memory.recorded", threadId: thread.id,
        occurredAt: now, payload }],
    });
    const item = { ...payload, id: stored.sequence, at: DateTime.formatIso(now) } as Entry;
    if (item.kind !== "checkpoint") {
      const body = [item.kind, item.status, item.path, item.tool, item.operation, item.revision,
        payload.query, item.text].filter(Boolean).join(" ");
      yield* sql`INSERT INTO memory_search(rowid, body) VALUES (${item.id}, ${body})`;
      reduce(active, item);
    }
    return item;
  });
  const saveCheckpoint = Effect.fnUntraced(function* () {
    const through = yield* store.latestSequence({ threadId: thread.id });
    return yield* append({ kind: "checkpoint", source: "harness", through, active: [...active.keys()] });
  });
  if (action === "open") {
    if (delta.length) yield* saveCheckpoint();
    return reply({ pending: pending() });
  }
  if (action === "begin" || action === "lookup" || ["remember", "summarize", "reconcile", "compact"].includes(action)) {
    const [previous] = yield* sql<Row>`SELECT sequence, occurred_at, payload_json FROM orchestration_events
      WHERE ${scope} AND command_id = ${"mcp:" + record.operation} ORDER BY sequence DESC LIMIT 1`;
    if (previous) {
      const prior = decode(previous);
      return prior.fingerprint === record.fingerprint
        ? reply({ previous: visible(prior) }) : reply({ error: "Request ID already used with different arguments." });
    }
    if (action === "lookup") return reply();
  }
  if (action === "begin") {
    if (pending().some(r => r.path?.toLowerCase() === record.path.toLowerCase())) return reply({ error: "Reconcile outstanding operation first." });
    return reply({ intent: (yield* append(record)).id });
  }
  if (action === "recover") {
    const prior = pending().find(r => r.operation === record.operation);
    if (!prior || prior.status !== "pending") return reply();
    yield* append({ ...record, fingerprint: prior.fingerprint, evidence: prior.id });
    return reply();
  }

  const find = Effect.fnUntraced(function* (id: number) {
    const [row] = yield* sql<Row>`SELECT sequence, occurred_at, payload_json FROM orchestration_events
      WHERE ${scope} AND sequence = ${id}`;
    return row && decode(row);
  });
  let result: unknown;
  let error: string | undefined;
  let chunk: string | undefined;
  let retained: string[] | undefined;
  if (action === "summarize") {
    const updated = [];
    for (const [kind, text] of Object.entries(input)) {
      const prior = [...active.values()].find(r => r.summary && r.kind === kind);
      const saved = yield* append({ kind, text, summary: true, status: "active", source: "model_reported",
        confirmation: "unconfirmed", ...(prior ? { supersedes: prior.id } : {}) });
      updated.push({ kind, id: saved.id, at: saved.at });
    }
    result = { updated };
  } else if (action === "remember") {
    const note = request.note;
    const previous = active.get(note.supersedes);
    if (note.supersedes && (!previous || ["pending", "uncertain"].includes(previous.status) ||
        (previous.kind === "operation" && note.kind !== "correction"))) {
      error = "Reference an active note or correct an outstanding error. Reconcile uncertain writes separately.";
    } else if (note.evidence && !(yield* find(note.evidence))) {
      error = "Evidence record not found.";
    } else {
      const saved = yield* append(note);
      result = { saved: saved.id, source: saved.source };
      record.evidence = saved.id;
    }
  } else if (action === "reconcile") {
    const prior = pending().find(r => r.operation === input.operation && r.path === record.path);
    if (!prior) error = "No such pending operation for this file.";
    else {
      const { id, at, ...intent } = prior;
      const ack = yield* append({ ...intent, status: "acknowledged",
        revision: record.revision, text: "Current revision acknowledged through MCP. No retry.", evidence: prior.id });
      result = { acknowledged: ack.id, revision: record.revision };
    }
  } else if (action === "resume") {
    if (request.kinds) {
      const rows = [...active.values()].reverse().filter(r => r.status === "active" &&
        request.kinds.includes(r.kind) && (!input.before || r.id < input.before));
      result = {
        records: rows.slice(0, 10).map(({ id, kind, text, source, path }) => ({ id, kind, text, source, path })),
        before: rows.length > 10 ? rows[9].id : null,
      };
    } else if (input.summary) {
      result = { records: [...active.values()].filter(r => r.summary).map(visible) };
    } else if (input.recordId) {
      const row = yield* find(input.recordId);
      if (!row) error = "Record not found.";
      else {
        result = visible(row);
        if (input.chunk !== undefined) {
          chunk = row.chunks?.[input.chunk];
          if (!chunk) error = "Output chunk not found.";
        }
      }
    } else {
      const before = input.before ?? Number.MAX_SAFE_INTEGER;
      const rows = input.history ? (yield* sql<Row>`SELECT sequence, occurred_at, payload_json FROM orchestration_events
        WHERE ${scope} AND sequence < ${before} AND json_extract(payload_json, '$.kind') <> 'checkpoint'
        ORDER BY sequence DESC LIMIT 11`).map(decode)
        : [...active.values()].reverse().filter(r => r.id < before);
      result = { records: rows.slice(0, 10).map(visible), before: rows.length > 10 ? rows[9].id : null,
        checkpoint: checkpoint?.sequence ?? null };
    }
  } else if (action === "search") {
    const query: string = input.query;
    const tokens = messageSearchTokens(query).words.filter(t => /[\p{L}\p{N}]/u.test(t));
    const exact = input.exact || !tokens.length;
    const match = tokens.map(t => '"' + t.replaceAll('"', '""') + '"').join(" AND ");
    const hits = input.kind === "conversation" ? [] : yield* sql<Row & { body: string }>`SELECT sequence, occurred_at, payload_json, body
      FROM orchestration_events JOIN memory_search ON memory_search.rowid = sequence
      WHERE ${scope} AND ${exact ? sql`instr(body, ${query}) > 0` : sql`memory_search MATCH ${match}`}
      ${input.kind ? sql`AND json_extract(payload_json,'$.kind') = ${input.kind}` : sql``}
      ${input.path ? sql`AND json_extract(payload_json,'$.path') = ${input.path}` : sql``}
      ORDER BY ${exact ? sql`sequence DESC` : sql`rank, sequence DESC`} LIMIT 12`;
    const records = hits.map(row => {
      const item = decode(row);
      const offset = findThreadSearchOccurrences(row.body, query)[0] ?? 0;
      return { id: item.id, kind: item.kind, source: item.source, status: item.status,
        active: active.has(item.id), excerpt: truncate(row.body.slice(Math.max(0, offset - 60)), 300) };
    });
    result = records;
    if (request.includeChats) {
      type ChatHit = { chat: string; turn: number; role: string; body: string; paired: string | null };
      const chats = yield* sql<ChatHit>`SELECT m.chat, m.turn, m.role, memory_search.body,
        (SELECT substr(f.body, 1, 300) FROM chat_messages p JOIN memory_search f ON f.rowid = -p.id
          WHERE p.chat = m.chat AND p.turn = m.turn AND p.role <> m.role) AS paired
        FROM memory_search JOIN chat_messages m ON m.id = -memory_search.rowid
        WHERE ${exact ? sql`instr(memory_search.body, ${query}) > 0` : sql`memory_search MATCH ${match}`}
        ORDER BY ${exact ? sql`m.id DESC` : sql`rank, m.id DESC`} LIMIT ${Math.max(6, 12 - records.length)}`;
      result = [...records.slice(0, 12 - chats.length), ...chats.map(row => {
        const split = row.chat.indexOf("-");
        const offset = exact ? row.body.indexOf(query) : findThreadSearchOccurrences(row.body, query)[0] ?? 0;
        return { kind: "conversation", provider: row.chat.slice(0, split), chatId: row.chat.slice(split + 1),
          turn: row.turn, role: row.role, excerpt: truncate(row.body.slice(Math.max(0, offset - 60)), 300),
          ...(row.paired ? { [row.role === "user" ? "assistant" : "user"]: row.paired } : {}) };
      })];
    }
  } else if (action === "compact") {
    const refs = yield* sql<{ digest: string }>`SELECT DISTINCT part.value AS digest
      FROM orchestration_events, json_each(payload_json, '$.chunks') AS part WHERE ${scope}`;
    retained = refs.map(row => row.digest);
    const saved = yield* saveCheckpoint();
    result = { checkpoint: saved.id, active: active.size };
    record.evidence = saved.id;
  }
  if (error) Object.assign(record, { status: "error", text: error });
  else if (result) record.text = action === "search" || action === "resume"
    ? "Retrieved project records." : JSON.stringify(result);
  const outcome = yield* append(record);
  return reply({ result, error, chunk, retained, outcome: outcome.id });
});
