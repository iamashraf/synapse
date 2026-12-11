// The demo config plus Chromium trusting the local CA by its public key hash (DEMO_SPKI, see demos/the-call/GUIDE.md): a call to wss://127.0.0.1:9980 needs it.
import base from './playwright.config.mjs';

const spki = process.env.DEMO_SPKI;
export default {
  ...base,
  use: { ...base.use, launchOptions: { ...base.use.launchOptions, args: [...base.use.launchOptions.args, ...(spki ? [`--ignore-certificate-errors-spki-list=${spki}`] : [])] } },
};
