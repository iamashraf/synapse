// One silent call against the running stack: the agent joins, speaks its fixed greeting, listens again, and the call is hung up.
// No microphone and no model request. Usage: node smoke-call.mjs      Exit 0 pass, 1 fail, 2 stack not up.
// Needs the call page's test hook, so start the stack with `scripts/stack.sh up --test`.
import { rmSync } from 'node:fs';
import { OUT, openCall, waitQuiet } from './lib/caller.mjs';
import { endUnended, hangUp, stackStatus } from './lib/flow.mjs';

const s = stackStatus();
if (!s.ok) { console.error(`the stack is not up (scripts/stack.sh up --test)\n${s.text}`); process.exit(2); }

let session, code = 1;
try {
  session = await openCall();
  await waitQuiet(session.page, 0, [], 60000);
  await hangUp(session.page);
  console.log('smoke call passed: the agent joined, spoke its greeting and listened again');
  code = 0;
} catch (e) {
  console.error(`smoke call failed: ${e.message}`);
} finally {
  if (session?.call) await endUnended([session.call]); // a failed call must not hold a line
  await session?.context.close();
  rmSync(`${OUT}/profile`, { recursive: true, force: true });
}
process.exit(code);
