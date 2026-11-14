import { callerEndpoints } from './callerEndpoints';
import type { CallerTransport } from './callerTransport';

const notWired = (what: string): never => {
  throw new Error(`not wired: ${what} (endpoints: ${callerEndpoints.create('call').path}, ${callerEndpoints.token(':id').path}, ${callerEndpoints.verify(':id').path})`);
};

/** The live transport. It throws until the gateway endpoints exist and livekit-client is added. */
export function createRealCaller(): CallerTransport {
  return {
    create: () => Promise.resolve().then(() => notWired('create')),
    send: () => Promise.resolve().then(() => notWired('send')),
    switchToCall: () => Promise.resolve().then(() => notWired('switchToCall')),
    verify: () => Promise.resolve().then(() => notWired('verify')),
    mute: () => Promise.resolve().then(() => notWired('mute')),
    hangup: () => Promise.resolve().then(() => notWired('hangup')),
    subscribe: () => () => undefined,
  };
}
