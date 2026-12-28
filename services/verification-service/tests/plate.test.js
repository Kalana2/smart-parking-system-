const test = require('node:test');
const assert = require('node:assert/strict');
const { normalizePlate } = require('../src/utils/plate');

test('letters and digits only, uppercase, so ABC-1234 matches ABC1234', () => {
  for (const text of ['ABC-1234', 'abc 1234', ' Abc.1234 ', 'ABC1234', 'a-b-c-1-2-3-4']) {
    assert.equal(normalizePlate(text), 'ABC1234', text);
  }
});

test('too short, too long, empty or not text is not a plate', () => {
  for (const bad of ['', 'A', '---', 'A'.repeat(21), 12345, null, undefined, {}, ['ABC1234']]) {
    assert.equal(normalizePlate(bad), null, String(bad));
  }
  assert.equal(normalizePlate('A'.repeat(20)), 'A'.repeat(20));
  assert.equal(normalizePlate('AB'), 'AB');
});

test('only plain ASCII letters count: no case-mapping surprises from other alphabets', () => {
  assert.equal(normalizePlate('ß12'), '12'); // not SS12, which is what upper-casing first would give
  assert.equal(normalizePlate('ı12'), '12'); // not I12: a dotless i upper-cases to I
  assert.equal(normalizePlate('ＡＢ１２'), null); // full-width characters
  assert.equal(normalizePlate('සිංහල'), null);
});

test('a huge input is refused without being processed', () => {
  assert.equal(normalizePlate('A'.repeat(1_000_000)), null);
});
