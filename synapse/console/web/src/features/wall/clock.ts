/** Local time of day, 24 hour, with seconds (design language 11). Accepts an ISO string or epoch ms. */
const format = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
export const formatClock = (at: string | number): string => format.format(typeof at === 'number' ? at : Date.parse(at));
