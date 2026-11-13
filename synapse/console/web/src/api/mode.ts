/**
 * Fixture mode: `VITE_FIXTURES=1` serves the whole API from typed fake data in the browser.
 * Vite replaces the value at build time, so a normal build contains no fixture code.
 * Guards that must disappear from production (role switcher, fixture transport) test this constant.
 */
export const fixtureMode: boolean = import.meta.env.VITE_FIXTURES === '1';
