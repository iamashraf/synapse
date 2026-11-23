// Offline check of the keypad persona reader: node --test e2e/tests/demo-persona.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { keypadPersona } from '../demo/persona.mjs';

const seed = ['customer-id\tAna Demo\tX1', 'pin\tAna Demo\tP1', 'card-last4\tAna Demo\tL1', 'customer-id\tCy Demo\tX3', 'pin\tCy Demo\tP3',
  'card-last4\tCy Demo\tL3a', 'card-last4\tCy Demo\tL3b', 'dob\tCy Demo\tD3'].join('\n');

test('keypadPersona picks the named persona and its first card', () => {
  assert.deepEqual(keypadPersona(seed, 'Cy Demo'), { id: 'X3', pin: 'P3', last4: 'L3a' });
  assert.deepEqual(keypadPersona(seed, 'Ana Demo'), { id: 'X1', pin: 'P1', last4: 'L1' });
});

test('keypadPersona names no value in its error', () => {
  assert.throws(() => keypadPersona(seed, 'Nobody'), (e) => /Nobody/.test(e.message) && !/X1|P1|L1/.test(e.message));
});
