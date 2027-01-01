// Private, one-shot adapter from V3's selected folder to a T3 app thread.
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import * as DateTime from "effect/DateTime";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Stream from "effect/Stream";
import * as SqlClient from "effect/sql/SqlClient";
import { CommandId, EventId, ProjectId, ThreadId } from "@t3tools/contracts/baseSchemas";
import { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import { applyOrchestrationV2ThreadVisit, type OrchestrationV2AppThread } from "@t3tools/contracts/orchestrationV2";
import * as NodeSqliteClient from "@t3tools/shared/nodeSqliteClient";
import { recordThreadOpen } from "@t3tools/shared/paletteSearch";
import * as EventStore from "./upstream/t3code/apps/server/src/orchestration-v2/EventStore.ts";
import createEvents from "./upstream/t3code/apps/server/src/persistence/Migrations/001_OrchestrationEvents.ts";
import createIndexes from "./upstream/t3code/apps/server/src/persistence/Migrations/OrchestrationV2/ApplicationEventSequenceIndexes.ts";
import eventSchema from "./upstream/event-schema.ts";
import { memoryRequest } from "./records.ts";

if (process.stdin.isTTY) {
  console.error("Waiting for a JSON request from Unigravity on stdin. Use Stop to cancel.");
  console.error("For a standalone check, run node --test tests/session-run.test.mjs from the V3 root.");
}
const request = JSON.parse(readFileSync(0, "utf8"));
const { database, project, title, legacy } = request;
const projectId = ProjectId.make(project);
// Stable lookup only for the default session. Neither the provider nor a browser tab owns it.
const creationId = CommandId.make(`unigravity:default:${projectId}`);

// Read the M1 source without attaching it to a writable connection. Import
// only the selected default thread. Keep original event ids and sequences.
const migrate = Effect.gen(function* () {
  const sql = yield* SqlClient.SqlClient;
  const source = new DatabaseSync(legacy, { readOnly: true });
  try {
    const creation = source.prepare("SELECT stream_id FROM orchestration_events WHERE command_id = ?").get(creationId);
    if (!creation) return;
    const rows = source.prepare("SELECT * FROM orchestration_events WHERE stream_id = ? ORDER BY sequence")
      .all(creation.stream_id);
    for (const [i, row] of rows.entries()) {
      const payload = JSON.parse(String(row.payload_json));
      if (row.aggregate_kind !== "thread" || row.application_event_version !== 2 ||
          (i === 0 ? row.event_type !== "thread.created" || row.command_id !== creationId ||
            payload.projectId !== projectId || payload.id !== creation.stream_id :
            row.event_type !== "thread.visit-recorded" || row.command_id !== null)) {
        throw new Error("Invalid M1 stream");
      }
      yield* sql`INSERT INTO orchestration_events ${sql.insert(row)}`;
    }
    const [check] = yield* sql`SELECT count(*) AS n FROM orchestration_events WHERE stream_id = ${creation.stream_id}`;
    if (rows.length < 2 || check.n !== rows.length) throw new Error("Incomplete M1 migration");
  } finally {
    source.close();
  }
});

const openSession = Effect.gen(function* () {
  const store = yield* EventStore.EventStoreV2;
  const sql = yield* SqlClient.SqlClient;
  if (legacy) {
    const [any] = yield* sql`SELECT 1 FROM orchestration_events LIMIT 1`;
    if (!any) yield* migrate;
  }
  const existing = yield* Stream.runHead(store.readByCommandId({ commandId: creationId }));
  const now = yield* DateTime.now;
  let thread: OrchestrationV2AppThread;
  if (Option.isNone(existing)) {
    const [any] = yield* sql`SELECT 1 FROM orchestration_events LIMIT 1`;
    if (any || request.action !== "open") throw new Error("Project mismatch");
    const id = ThreadId.make(randomUUID());
    const instanceId = ProviderInstanceId.make("gemini-web");
    // T3 Orchestrator.ts thread.created payload, with V3's local defaults.
    thread = {
      id, projectId, title, createdBy: "system", creationSource: "server",
      providerInstanceId: instanceId, modelSelection: { instanceId, model: "web" },
      runtimeMode: "approval-required", interactionMode: "default",
      branch: null, worktreePath: null, activeProviderThreadId: null,
      lineage: { parentThreadId: null, relationshipToParent: null, rootThreadId: id },
      forkedFrom: null, createdAt: now, updatedAt: now, archivedAt: null,
      settledOverride: null, settledAt: null, lastVisitedAt: null, deletedAt: null,
    };
    yield* store.append({
      commandId: creationId,
      events: [{ id: EventId.make(randomUUID()), type: "thread.created",
        threadId: id, providerInstanceId: instanceId, occurredAt: now, payload: thread }],
    });
  } else {
    const { event } = existing.value;
    if (event.type !== "thread.created" || event.payload.projectId !== projectId ||
        event.threadId !== event.payload.id) {
      return yield* Effect.fail(new Error("Invalid default thread"));
    }
    thread = event.payload;
    if (request.action !== "open") {
      if (request.session !== thread.id) throw new Error("Stale thread");
      return yield* memoryRequest(thread, request);
    }
    const [last] = yield* sql<{ sequence: number }>`SELECT sequence FROM orchestration_events
      WHERE stream_id = ${thread.id} AND event_type = 'thread.visit-recorded' ORDER BY sequence DESC LIMIT 1`;
    if (!last) throw new Error("Missing session visit");
    const tail = yield* Stream.runHead(store.read({ threadId: thread.id, afterSequence: last.sequence - 1, limit: 1 }));
    if (Option.isNone(tail) || tail.value.event.type !== "thread.visit-recorded") {
      return yield* Effect.fail(new Error("Unexpected session history"));
    }
    thread = applyOrchestrationV2ThreadVisit(thread, tail.value.event.payload);
  }

  const previous = thread.lastVisitedAt;
  const visit = {
    lastVisitedAt: previous && DateTime.toEpochMillis(previous) > DateTime.toEpochMillis(now) ? previous : now,
    opens: recordThreadOpen(thread.opens ?? null, DateTime.toEpochMillis(now), undefined),
  };
  const [stored] = yield* store.append({ events: [{
    id: EventId.make(randomUUID()), type: "thread.visit-recorded", threadId: thread.id,
    providerInstanceId: thread.providerInstanceId, occurredAt: now, payload: visit,
  }] });
  const recovery = yield* memoryRequest(thread, request);
  return {
    ...recovery,
    sessionId: thread.id, projectId, title: thread.title, resumed: Option.isSome(existing),
    createdAt: DateTime.formatIso(thread.createdAt),
    previousVisit: previous ? DateTime.formatIso(previous) : null,
    lastVisitedAt: DateTime.formatIso(visit.lastVisitedAt), sequence: stored.sequence,
  };
});

const program = Effect.gen(function* () {
  const sql = yield* SqlClient.SqlClient;
  yield* sql`PRAGMA busy_timeout = 5000`;
  const [mode] = yield* sql<{ journal_mode: string }>`PRAGMA journal_mode = WAL`;
  if (mode?.journal_mode !== "wal") return yield* Effect.fail(new Error("WAL unavailable"));
  yield* sql`PRAGMA synchronous = FULL`;
  yield* sql.withTransaction(Effect.gen(function* () {
    const [row] = yield* sql<{ user_version: number }>`PRAGMA user_version`;
    if (row.user_version === 2) return;
    if (request.action !== "open" || ![0, 1].includes(row.user_version)) throw new Error("Unsupported memory schema");
    if (row.user_version === 0) {
      yield* createEvents;
      yield* eventSchema;
      yield* createIndexes;
    }
    yield* sql`CREATE VIRTUAL TABLE memory_search USING fts5(body, tokenize='unicode61')`;
    yield* sql`CREATE INDEX memory_kinds ON orchestration_events(stream_id, event_type, json_extract(payload_json,'$.kind'), sequence)`;
    yield* sql`PRAGMA user_version = 2`;
  }));
  // T3 acquires BEGIN IMMEDIATE before lookup so simultaneous opens share one thread.
  return yield* sql.withTransaction(openSession).pipe(Effect.provide(EventStore.layer));
});

const session = await Effect.runPromise(program.pipe(
  Effect.provide(NodeSqliteClient.layer({ filename: database })),
));
process.stdout.write(JSON.stringify(session));
