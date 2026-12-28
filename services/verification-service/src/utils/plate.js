'use strict';

const MIN_LENGTH = 2;
const MAX_LENGTH = 20;
const MAX_INPUT = 100; // longer than any plate with its spaces and dashes: not worth processing

// "ABC-1234", "abc 1234" and "ABC1234" are the same plate. Returns null when the text cannot be a plate.
function normalizePlate(text) {
  if (typeof text !== 'string' || text.length > MAX_INPUT) return null;
  // Strip before upper-casing: other alphabets change shape (ß becomes SS, dotless i becomes I).
  const plate = text.replace(/[^A-Za-z0-9]/g, '').toUpperCase();
  return plate.length >= MIN_LENGTH && plate.length <= MAX_LENGTH ? plate : null;
}

module.exports = { normalizePlate };
