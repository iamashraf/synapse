// One silent call against the running stack: the agent joins, speaks its fixed greeting, listens again, the call record shows
// a started line and flow, and the call is hung up. No microphone and no model request. Needs scripts/seed staff (the record read).
// Usage: node smoke-call.mjs      Exit 0 pass, 1 fail, 2 stack not up or no seeded operator.
// Needs the call page's test hook, so start the stack with `STACK_MTLS=1 scripts/stack.sh up --test`.
import { rmSync } from 'node:fs';
import { request } from 'playwright';
import { OUT, openCall, waitQuiet } from './lib/caller.mjs';
import { CONSOLE, flowFault, operatorApi } from './lib/console-auth.mjs';
import { endUnended, hangUp, stackStatus } from './lib/flow.mjs';

const s = stackStatus();
if (!s.ok) { console.error(`the stack is not up (STACK_MTLS=1 scripts/stack.sh up --test)\n${s.text}`); process.exit(2); }

const api = await operatorApi(request).catch((e) => { console.error(`the call record cannot be read (scripts/seed staff): ${e.message}`); process.exit(2); });

let session, code = 1;
try {
  session = await openCall();
  await waitQuiet(session.page, 0, [], 60000);
  const r = await api.get(`${CONSOLE}/api/calls/${session.call.call_id}`);
  if (!r.ok()) throw new Error(`the call record answered ${r.status()}`);
  const fault = flowFault(await r.json());
  if (fault) throw new Error(fault);
  await hangUp(session.page);
  console.log('smoke call passed: the agent joined, spoke its greeting, listened again and the call started its flow');
  code = 0;
} catch (e) {
  console.error(`smoke call failed: ${e.message}`);
} finally {
  if (session?.call) await endUnended([session.call]); // a failed call must not hold a line
  await session?.context.close();
  await api.dispose();
  rmSync(`${OUT}/profile`, { recursive: true, force: true });
}
process.exit(code);
