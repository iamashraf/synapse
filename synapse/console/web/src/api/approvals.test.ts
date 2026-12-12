import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { request } from './client';
import { endpoints } from './endpoints';
import { fixtureApprovalRows, resetFixtureApprovals } from './fixtures/approvals';
import { setFixtureUser } from './fixtures/control';
import { parseApprovalList } from './schemas';
import { ShapeError } from './validate';

const row = {
  id: 'a1b2c3d4e5f60718', call_id: 'c1', caller_label: 'Call ref 7Q2K', line: 'Cards line', tool: 'order_replacement_card', state: 'open',
  card: { card: 'card-1', kind: 'debit', status: 'active' }, options: [{ card: 'card-2', kind: 'credit', status: 'active' }],
  approvers: ['agent', 'supervisor'], editable: ['card'], deadline_in: 88.5, claimed_by: null, lease_in: null, version: 1,
};

describe('approval parsers', () => {
  it('parses a row to camelCase and ignores unknown fields', () => {
    const { approvals } = parseApprovalList({ approvals: [{ ...row, last4: '1234' }], server_time: 1 });
    expect(approvals).toEqual([{
      id: row.id, callId: 'c1', callerLabel: 'Call ref 7Q2K', line: 'Cards line', tool: 'order_replacement_card', state: 'open',
      card: { card: 'card-1', kind: 'debit', status: 'active' }, options: [{ card: 'card-2', kind: 'credit', status: 'active' }],
      approvers: ['agent', 'supervisor'], editable: ['card'], deadlineIn: 88.5, claimedBy: null, leaseIn: null, version: 1,
    }]);
    expect(JSON.stringify(approvals)).not.toContain('1234');
  });

  it('drops a row with an unknown card kind or state and keeps the rest', () => {
    const { approvals, dropped } = parseApprovalList({ approvals: [
      { ...row, id: 'no-tool', tool: undefined },
      { ...row, id: 'bad-card', card: { card: 'card-1', kind: 'gold', status: 'active' } },
      { ...row, id: 'bad-state', state: 'approved' },
      { ...row, id: 'no-version', version: undefined },
      { ...row, id: 'good', card: null, claimed_by: 'sam', lease_in: 20, state: 'claimed' },
    ] });
    expect(approvals.map((a) => a.id)).toEqual(['good']);
    expect(dropped).toBe(4);
  });

  it('keeps a held runtime-built tool the screen has no label for', () => {
    const { approvals } = parseApprovalList({ approvals: [{ ...row, id: 'rt', tool: 'refund_fee', card: null }] });
    expect(approvals.map((a) => a.tool)).toEqual(['refund_fee']);
  });

  it('still rejects a list that is not an array', () => {
    expect(() => parseApprovalList({ approvals: 'x' })).toThrow(ShapeError);
  });
});

describe('approvals fixture', () => {
  beforeEach(() => { setFixtureUser('agent'); resetFixtureApprovals(); });
  afterEach(() => { resetFixtureApprovals(); });

  it('serves the list, a first claim wins and bumps the version, and a decision removes the row', async () => {
    const { approvals } = await request(endpoints.approvals);
    expect(approvals.map((a) => a.id)).toEqual([fixtureApprovalRows.replacement.id, fixtureApprovalRows.freezeHeld.id]);
    const rid = fixtureApprovalRows.replacement.id;
    const claimed = await request(endpoints.approvalClaim, { params: { rid }, body: { version: 1 } });
    expect(claimed).toMatchObject({ claimedBy: 'ava agent', state: 'claimed', version: 2 });
    await expect(request(endpoints.approvalDecide, { params: { rid }, body: { outcome: 'approve', version: 1 } })).rejects.toMatchObject({ status: 409 });
    expect(await request(endpoints.approvalDecide, { params: { rid }, body: { outcome: 'edit', version: 2, card: 'card-2' } })).toEqual({ id: rid, state: 'edited' });
    expect((await request(endpoints.approvals)).approvals.map((a) => a.id)).toEqual([fixtureApprovalRows.freezeHeld.id]);
  });

  it('refuses a claim on a review someone else holds', async () => {
    await expect(request(endpoints.approvalClaim, { params: { rid: fixtureApprovalRows.freezeHeld.id }, body: { version: 1 } })).rejects.toMatchObject({ status: 409 });
  });

  it('keeps coaching to supervisors', async () => {
    await expect(request(endpoints.coachCall, { params: { id: 'c1' }, body: { code: 'check_in' } })).rejects.toMatchObject({ status: 403 });
    setFixtureUser('supervisor');
    await request(endpoints.coachCall, { params: { id: 'c1' }, body: { code: 'check_in' } });
    await expect(request(endpoints.coachCall, { params: { id: 'c1' }, body: { code: 'check_in' } })).rejects.toMatchObject({ status: 409 });
  });
});
