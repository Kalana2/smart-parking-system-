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
  assert.equal(normalizePlate('ß12'), null); // not SS12 (upper-casing first), and not a quiet "12" either
  assert.equal(normalizePlate('ı12'), null); // not I12: a dotless i upper-cases to I
  assert.equal(normalizePlate('ABÇ1234'), null); // dropping the Ç would make it match AB1234, a different car
  assert.equal(normalizePlate('ＡＢ１２'), null); // full-width characters
  assert.equal(normalizePlate('සිංහල'), null);
});

test('only ordinary separators are ignored; any other character means it is not a plate', () => {
  for (const ok of ['ABC 1234', 'ABC-1234', 'ABC.1234', 'ABC_1234', ' ABC1234 ']) assert.equal(normalizePlate(ok), 'ABC1234', ok);
  for (const bad of ['ABC/1234', 'ABC#1234', 'ABC\u00001234', 'ABC?1234', 'ABC\n1234']) assert.equal(normalizePlate(bad), null, JSON.stringify(bad));
});

test('a huge input is refused without being processed', () => {
  assert.equal(normalizePlate('A'.repeat(1_000_000)), null);
});
